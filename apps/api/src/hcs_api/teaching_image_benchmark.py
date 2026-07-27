"""Reproducible, teacher-reviewable benchmark for the fixed Phase 2C image path."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .comfyui_archive import load_runtime_manifest
from .comfyui_model import (
    WORKFLOW_PACK_SHA256,
    ComfyUIModelError,
    load_model_manifest,
    load_workflow_pack,
    model_installation_identity,
    validate_model_installation,
)
from .comfyui_runtime import (
    ComfyUIRuntimeError,
    runtime_installation_identity,
    runtime_snapshot,
)
from .comfyui_teaching_image import (
    TeachingImageError,
    TeachingImageRequest,
    generate_teaching_image,
    generation_capability_snapshot,
    verify_png,
)
from .models import AssetManifest, TeachingImageProvenance, VerifiedImageArtifact

BENCHMARK_SCHEMA = "hanclassstudio.teaching_image_benchmark.v1"
REVIEW_SCHEMA = "hanclassstudio.teacher_image_reviews.v1"
_MAX_JSON_BYTES = 32 * 1024 * 1024
_REQUIRED_CATEGORIES = frozenset(
    {
        "single_object",
        "person_action",
        "person_count",
        "spatial_relation",
        "classroom_activity",
        "daily_communication",
        "emotion_expression",
        "cultural_scene",
        "event_sequence",
        "hard_combination",
    }
)
_FAILURE_LABELS = frozenset(
    {
        "wrong_count",
        "wrong_action",
        "wrong_scene",
        "wrong_spatial_relation",
        "missing_object",
        "anatomy_defect",
        "text_artifact",
        "culturally_inappropriate",
        "visually_confusing",
        "not_teaching_usable",
    }
)
_RATING_FIELDS = (
    "goal_relevance",
    "instruction_following",
    "person_object_count",
    "action_accuracy",
    "spatial_relation_accuracy",
    "classroom_usability",
    "visual_integrity",
    "cultural_age_appropriateness",
)


class BenchmarkError(RuntimeError):
    """A benchmark definition, state, or execution error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BenchmarkBlockedError(BenchmarkError):
    """A fail-closed blocker that requires an external/runtime change."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class BenchmarkFixedIdentity(_StrictModel):
    model_package_id: str
    model_version: str
    model_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    workflow_pack_id: str
    workflow_version: str
    workflow_pack_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_id: Literal["comfyui"]
    runtime_version: str
    runtime_source_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    prompt_profile_id: str


class BenchmarkRequest(_StrictModel):
    purpose: Literal["classroom_scene", "vocabulary_image", "teaching_illustration"]
    subject: str = Field(min_length=1, max_length=240)
    action: str = Field(min_length=1, max_length=240)
    environment: str = Field(min_length=1, max_length=240)
    aspect_ratio: Literal["1:1", "4:3", "16:9"]


class BenchmarkExpected(_StrictModel):
    people: int = Field(ge=0, le=20)
    objects: list[str] = Field(max_length=20)
    actions: list[str] = Field(max_length=12)
    relations: list[str] = Field(max_length=12)
    scene: str = Field(min_length=1, max_length=240)


class BenchmarkCase(_StrictModel):
    case_id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    category: Literal[
        "single_object",
        "person_action",
        "person_count",
        "spatial_relation",
        "classroom_activity",
        "daily_communication",
        "emotion_expression",
        "cultural_scene",
        "event_sequence",
        "hard_combination",
    ]
    title: str = Field(min_length=1, max_length=120)
    teaching_goal: str = Field(min_length=1, max_length=500)
    prompt: str = Field(min_length=1, max_length=800)
    negative_prompt: str = Field(min_length=1, max_length=1200)
    request: BenchmarkRequest
    seeds: list[int] = Field(min_length=1, max_length=2)
    expected: BenchmarkExpected
    must_satisfy: list[str] = Field(min_length=1, max_length=12)
    severe_failures: list[str] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def _prompt_is_the_request_intent(self) -> BenchmarkCase:
        expected = (
            f"subject: {self.request.subject}; action: {self.request.action}; "
            f"environment: {self.request.environment}"
        )
        if self.prompt != expected:
            raise ValueError("case prompt must be the canonical controlled request intent")
        if len(set(self.seeds)) != len(self.seeds):
            raise ValueError("case seeds must be unique")
        return self


class BenchmarkSpec(_StrictModel):
    schema_: Literal["hanclassstudio.teaching_image_benchmark.v1"] = Field(
        default=BENCHMARK_SCHEMA, alias="schema"
    )
    benchmark_id: str = Field(pattern=r"^[a-z][a-z0-9-]{2,63}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    fixed_identity: BenchmarkFixedIdentity
    negative_prompt: str = Field(min_length=1, max_length=1200)
    cases: list[BenchmarkCase] = Field(min_length=20, max_length=30)

    @model_validator(mode="after")
    def _case_contract(self) -> BenchmarkSpec:
        case_ids = [case.case_id for case in self.cases]
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("benchmark case ids must be unique")
        if {case.category for case in self.cases} != _REQUIRED_CATEGORIES:
            raise ValueError("benchmark must cover every required teaching category")
        if any(case.negative_prompt != self.negative_prompt for case in self.cases):
            raise ValueError("every case must record the fixed negative prompt")
        return self


class BenchmarkObservedIdentity(BenchmarkFixedIdentity):
    runtime_installation_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_process_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_port: int = Field(ge=1024, le=65535)
    model_installation_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    checked_at: str


class BenchmarkErrorRecord(_StrictModel):
    code: str
    message: str
    attempt: int = Field(ge=1)
    recoverable: bool = True
    occurred_at: str


class BenchmarkTechnicalCheck(_StrictModel):
    status: Literal["passed"] = "passed"
    image_path: str
    provenance_path: str
    width: int
    height: int
    image_size_bytes: int
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    provenance_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_asset_id: str
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    checks: list[str] = Field(min_length=1)


class BenchmarkCaseResult(_StrictModel):
    case_id: str
    seed: int
    status: Literal["pending", "running", "succeeded", "failed", "invalidated"] = "pending"
    attempts: int = Field(default=0, ge=0)
    started_at: str | None = None
    completed_at: str | None = None
    artifact: VerifiedImageArtifact | None = None
    technical_checks: BenchmarkTechnicalCheck | None = None
    error: BenchmarkErrorRecord | None = None
    manual_review: None = None


class TeacherReviewRecord(_StrictModel):
    schema_: Literal["hanclassstudio.teacher_image_review.v1"] = Field(
        default="hanclassstudio.teacher_image_review.v1", alias="schema"
    )
    case_key: str
    case_id: str
    seed: int
    artifact_id: str
    review_state: Literal["pending_review", "reviewed"] = "pending_review"
    reviewer_id: str = ""
    goal_relevance: int | None = Field(default=None, ge=1, le=5)
    instruction_following: int | None = Field(default=None, ge=1, le=5)
    person_object_count: int | None = Field(default=None, ge=1, le=5)
    action_accuracy: int | None = Field(default=None, ge=1, le=5)
    spatial_relation_accuracy: int | None = Field(default=None, ge=1, le=5)
    classroom_usability: int | None = Field(default=None, ge=1, le=5)
    visual_integrity: int | None = Field(default=None, ge=1, le=5)
    cultural_age_appropriateness: int | None = Field(default=None, ge=1, le=5)
    failure_labels: list[str] = Field(default_factory=list)
    regeneration_required: bool | None = None
    direct_courseware_use: bool | None = None
    notes: str = Field(default="", max_length=3000)

    @model_validator(mode="after")
    def _review_contract(self) -> TeacherReviewRecord:
        if any(label not in _FAILURE_LABELS for label in self.failure_labels):
            raise ValueError("unknown teacher failure label")
        if len(set(self.failure_labels)) != len(self.failure_labels):
            raise ValueError("teacher failure labels must be unique")
        if self.review_state == "reviewed":
            if any(getattr(self, field) is None for field in _RATING_FIELDS):
                raise ValueError("reviewed records require all teacher ratings")
            if self.regeneration_required is None or self.direct_courseware_use is None:
                raise ValueError("reviewed records require use decisions")
        return self


class BenchmarkRunState(_StrictModel):
    schema_: Literal["hanclassstudio.teaching_image_benchmark_run.v1"] = Field(
        default="hanclassstudio.teaching_image_benchmark_run.v1", alias="schema"
    )
    run_id: str = Field(pattern=r"^[a-z0-9-]{8,80}$")
    benchmark_id: str
    benchmark_version: str
    spec_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_dir: str
    project_dir: str
    selected_case_ids: list[str]
    selected_case_seeds: dict[str, list[int]]
    execution_identity: BenchmarkObservedIdentity | None = None
    status: Literal["running", "paused", "completed", "blocked"] = "running"
    results: dict[str, BenchmarkCaseResult] = Field(default_factory=dict)
    started_at: str
    updated_at: str
    block: BenchmarkErrorRecord | None = None


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    try:
        if path.stat().st_size > _MAX_JSON_BYTES:
            raise BenchmarkError("json_too_large", f"JSON exceeds {_MAX_JSON_BYTES} bytes")
        return json.loads(path.read_text(encoding="utf-8"))
    except BenchmarkError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise BenchmarkError("json_invalid", f"Could not read JSON: {path}") from exc


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _expected_fixed_identity() -> BenchmarkFixedIdentity:
    runtime = load_runtime_manifest()
    model = load_model_manifest()
    workflow = load_workflow_pack()
    return BenchmarkFixedIdentity(
        model_package_id=model.package_id,
        model_version=model.version,
        model_sha256=model.source.sha256,
        workflow_pack_id=workflow.pack_id,
        workflow_version=workflow.version,
        workflow_pack_sha256=WORKFLOW_PACK_SHA256,
        runtime_id=runtime.runtime_id,
        runtime_version=runtime.version,
        runtime_source_commit=runtime.source_commit,
        prompt_profile_id=workflow.prompt_profile.id,
    )


def load_benchmark_spec(path: Path) -> BenchmarkSpec:
    try:
        spec = BenchmarkSpec.model_validate(_read_json(path))
    except (ValueError, TypeError) as exc:
        raise BenchmarkError("benchmark_schema_invalid", str(exc)) from exc
    fixed = _expected_fixed_identity()
    if spec.fixed_identity != fixed:
        raise BenchmarkError(
            "benchmark_identity_invalid",
            "Benchmark fixed identity does not match the repository Model/Workflow/Runtime contracts",
        )
    workflow = load_workflow_pack()
    if spec.negative_prompt != workflow.prompt_profile.negative:
        raise BenchmarkError(
            "benchmark_prompt_invalid", "Benchmark negative prompt differs from the fixed Workflow Pack"
        )
    return spec


def _asset_id(case_id: str, seed: int) -> str:
    return f"bmk-{case_id}-{seed}"


def _case_key(case_id: str, seed: int) -> str:
    return f"{case_id}@{seed}"


def _request_for(case: BenchmarkCase, seed: int) -> TeachingImageRequest:
    return TeachingImageRequest(
        asset_id=_asset_id(case.case_id, seed),
        purpose=case.request.purpose,
        subject=case.request.subject,
        action=case.request.action,
        environment=case.request.environment,
        aspect_ratio=case.request.aspect_ratio,
        seed=seed,
        source_trace=[
            "benchmark:phase2c1-teaching-image-quality",
            f"case:{case.case_id}",
            f"seed:{seed}",
        ],
    )


def _capture_identity() -> BenchmarkObservedIdentity:
    try:
        capability = generation_capability_snapshot(deep=True)
        if not capability.generation_ready:
            error = capability.technical_error or {
                "code": "generation_not_ready",
                "message": "Runtime, model, and Workflow are not jointly ready",
            }
            raise BenchmarkBlockedError(error["code"], error["message"])
        runtime = runtime_snapshot(recover=False)
        model = validate_model_installation(deep=False)
        workflow = load_workflow_pack()
        fixed = _expected_fixed_identity()
        if (
            runtime.actual_port is None
            or runtime.process_identity is None
            or runtime.version != fixed.runtime_version
            or runtime.source_commit != fixed.runtime_source_commit
            or model.package_id != fixed.model_package_id
            or model.version != fixed.model_version
            or model.model_sha256 != fixed.model_sha256
            or workflow.pack_id != fixed.workflow_pack_id
            or workflow.version != fixed.workflow_version
        ):
            raise BenchmarkBlockedError(
                "benchmark_identity_invalid",
                "Live Runtime, model, or Workflow identity does not match the fixed benchmark",
            )
        return BenchmarkObservedIdentity(
            **fixed.model_dump(),
            runtime_installation_identity=runtime_installation_identity(),
            runtime_process_identity=runtime.process_identity,
            runtime_port=runtime.actual_port,
            model_installation_identity=model_installation_identity(model),
            checked_at=_iso(),
        )
    except BenchmarkError:
        raise
    except (ComfyUIModelError, ComfyUIRuntimeError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "generation_not_ready")
        message = getattr(exc, "message", str(exc))
        raise BenchmarkBlockedError(code, message) from exc


def _same_execution_identity(
    expected: BenchmarkObservedIdentity, observed: BenchmarkObservedIdentity
) -> bool:
    return expected.model_dump(exclude={"checked_at"}) == observed.model_dump(
        exclude={"checked_at"}
    )


def _technical_check(
    project_dir: Path,
    case: BenchmarkCase,
    seed: int,
    artifact: VerifiedImageArtifact,
) -> BenchmarkTechnicalCheck:
    workflow = load_workflow_pack()
    image_path = project_dir / artifact.path
    provenance_path = project_dir / artifact.provenance_ref
    if not image_path.is_file() or not provenance_path.is_file():
        raise BenchmarkError("artifact_missing", "Generated image or provenance file is missing")
    payload = image_path.read_bytes()
    verified = verify_png(
        payload,
        expected_width=workflow.dimensions[case.request.aspect_ratio][0],
        expected_height=workflow.dimensions[case.request.aspect_ratio][1],
        maximum_bytes=workflow.output.maximum_bytes,
    )
    if verified.sha256 != artifact.sha256 or verified.size_bytes != artifact.size_bytes:
        raise BenchmarkError("artifact_hash_mismatch", "Image hash or size differs from artifact")
    provenance_bytes = provenance_path.read_bytes()
    provenance = TeachingImageProvenance.model_validate_json(provenance_bytes)
    provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
    if provenance_sha != artifact.provenance_sha256:
        raise BenchmarkError("provenance_hash_mismatch", "Provenance hash differs from artifact")
    request = _request_for(case, seed)
    request_sha = _sha256(request.model_dump(mode="json", by_alias=True))
    if provenance.request_sha256 != request_sha:
        raise BenchmarkError("request_provenance_mismatch", "Provenance does not identify this case request")
    if provenance.negative_prompt != case.negative_prompt:
        raise BenchmarkError("negative_prompt_mismatch", "Provenance negative prompt differs from benchmark")
    manifest_path = project_dir / "assets/data/asset_manifest.json"
    manifest = AssetManifest.model_validate_json(manifest_path.read_bytes())
    matches = [asset for asset in manifest.images if asset.id == request.asset_id]
    if len(matches) != 1 or matches[0].review_state != "pending_review":
        raise BenchmarkError("manifest_registration_invalid", "Asset Manifest entry is missing or not pending_review")
    registered = matches[0].verified_image_artifact
    if registered is None or registered.artifact_id != artifact.artifact_id:
        raise BenchmarkError("manifest_registration_invalid", "Manifest artifact does not match execution artifact")
    return BenchmarkTechnicalCheck(
        image_path=artifact.path,
        provenance_path=artifact.provenance_ref,
        width=verified.width,
        height=verified.height,
        image_size_bytes=verified.size_bytes,
        image_sha256=verified.sha256,
        provenance_sha256=provenance_sha,
        manifest_asset_id=request.asset_id,
        request_sha256=provenance.request_sha256,
        execution_plan_sha256=provenance.execution_plan_sha256,
        checks=[
            "png_signature_crc_dimensions",
            "image_sha256",
            "provenance_sha256_and_identity",
            "asset_manifest_single_pending_review_entry",
            "fixed_negative_prompt",
        ],
    )


def _result_is_reusable(
    state: BenchmarkRunState,
    result: BenchmarkCaseResult,
    case: BenchmarkCase,
    project_dir: Path,
) -> bool:
    if result.status != "succeeded" or result.artifact is None:
        return False
    try:
        _technical_check(project_dir, case, result.seed, result.artifact)
    except (BenchmarkError, OSError, ValueError):
        return False
    return True


def _record_error(code: str, message: str, attempt: int, recoverable: bool = True) -> BenchmarkErrorRecord:
    return BenchmarkErrorRecord(
        code=code,
        message=message,
        attempt=attempt,
        recoverable=recoverable,
        occurred_at=_iso(),
    )


def run_benchmark(
    spec_path: Path,
    output_dir: Path,
    *,
    case_ids: list[str] | None = None,
    case_limit: int | None = None,
    max_attempts: int = 2,
) -> BenchmarkRunState:
    """Run or resume a benchmark, saving state after every attempt."""
    if max_attempts < 1 or max_attempts > 3:
        raise BenchmarkError("invalid_attempts", "max_attempts must be between 1 and 3")
    spec = load_benchmark_spec(spec_path)
    spec_sha = _sha256(spec.model_dump(mode="json", by_alias=True))
    output_dir = output_dir.resolve()
    project_dir = output_dir / "project"
    state_path = output_dir / "run-state.json"
    case_by_id = {case.case_id: case for case in spec.cases}
    selected = case_ids or [case.case_id for case in spec.cases]
    if case_limit is not None:
        selected = selected[:case_limit]
    unknown = sorted(set(selected) - set(case_by_id))
    if unknown:
        raise BenchmarkError("unknown_case", f"Unknown benchmark cases: {', '.join(unknown)}")
    selected = list(dict.fromkeys(selected))
    selected_seeds = {case_id: case_by_id[case_id].seeds for case_id in selected}

    if state_path.exists():
        try:
            state = BenchmarkRunState.model_validate(_read_json(state_path))
        except (ValueError, TypeError) as exc:
            raise BenchmarkError("run_state_invalid", str(exc)) from exc
        if state.spec_sha256 != spec_sha or state.selected_case_ids != selected:
            raise BenchmarkError("run_state_mismatch", "Existing run state belongs to a different benchmark selection")
        if state.selected_case_seeds != selected_seeds:
            raise BenchmarkError("run_state_mismatch", "Existing run state has different case seeds")
        if state.status == "blocked":
            raise BenchmarkBlockedError(
                state.block.code if state.block else "benchmark_blocked",
                state.block.message if state.block else "Benchmark is blocked; start a new run after restoring identity",
            )
        if state.execution_identity is None:
            state.execution_identity = _capture_identity()
        else:
            observed = _capture_identity()
            if not _same_execution_identity(state.execution_identity, observed):
                state.status = "blocked"
                state.block = _record_error(
                    "benchmark_identity_changed",
                    "Runtime process, installation, model installation, or fixed package identity changed; start a new run",
                    max((result.attempts for result in state.results.values()), default=0) + 1,
                    recoverable=False,
                )
                state.updated_at = _iso()
                _write_json(state_path, state.model_dump(mode="json", by_alias=True))
                raise BenchmarkBlockedError(state.block.code, state.block.message)
        was_completed = state.status == "completed"
        state.status = "running"
    else:
        was_completed = False
        observed = _capture_identity()
        now = _iso()
        state = BenchmarkRunState(
            run_id=f"phase2c1-{int(time.time())}-{uuid.uuid4().hex[:8]}",
            benchmark_id=spec.benchmark_id,
            benchmark_version=spec.version,
            spec_sha256=spec_sha,
            output_dir=str(output_dir),
            project_dir=str(project_dir),
            selected_case_ids=selected,
            selected_case_seeds=selected_seeds,
            execution_identity=observed,
            started_at=now,
            updated_at=now,
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)
    _write_json(state_path, state.model_dump(mode="json", by_alias=True))

    try:
        for case_id in selected:
            case = case_by_id[case_id]
            for seed in case.seeds:
                key = _case_key(case_id, seed)
                result = state.results.get(key) or BenchmarkCaseResult(case_id=case_id, seed=seed)
                state.results[key] = result
                if _result_is_reusable(state, result, case, project_dir):
                    continue
                if was_completed and result.status in {"failed", "invalidated"}:
                    # A completed run is a terminal snapshot.  A later invocation
                    # is an explicit retry of its failed/invalidated cases, while
                    # a paused run keeps its cumulative attempt count for resume.
                    result.attempts = 0
                if result.status == "succeeded":
                    result.status = "invalidated"
                    result.artifact = None
                    result.technical_checks = None
                result.status = "running"
                result.started_at = result.started_at or _iso()
                result.error = None
                _write_json(state_path, state.model_dump(mode="json", by_alias=True))
                for attempt in range(result.attempts + 1, max_attempts + 1):
                    result.attempts = attempt
                    try:
                        observed = _capture_identity()
                        if state.execution_identity is None or not _same_execution_identity(
                            state.execution_identity, observed
                        ):
                            raise BenchmarkBlockedError(
                                "benchmark_identity_changed",
                                "Runtime or installation identity changed during the benchmark",
                            )
                        artifact = generate_teaching_image(project_dir, _request_for(case, seed))
                        checks = _technical_check(project_dir, case, seed, artifact)
                        result.status = "succeeded"
                        result.completed_at = _iso()
                        result.artifact = artifact
                        result.technical_checks = checks
                        result.error = None
                        break
                    except BenchmarkBlockedError as exc:
                        result.status = "invalidated"
                        result.error = _record_error(exc.code, exc.message, attempt, recoverable=False)
                        state.status = "blocked"
                        state.block = result.error
                        raise
                    except (BenchmarkError, TeachingImageError, ComfyUIModelError, ComfyUIRuntimeError, OSError, ValueError) as exc:
                        code = getattr(exc, "code", "benchmark_execution_failed")
                        message = getattr(exc, "message", str(exc))
                        result.error = _record_error(code, message, attempt)
                        result.status = "failed"
                        result.artifact = None
                        result.technical_checks = None
                        if attempt < max_attempts:
                            continue
                    finally:
                        state.updated_at = _iso()
                        _write_json(state_path, state.model_dump(mode="json", by_alias=True))
    except KeyboardInterrupt:
        state.status = "paused"
        state.updated_at = _iso()
        _write_json(state_path, state.model_dump(mode="json", by_alias=True))
        return state
    except BenchmarkBlockedError:
        state.status = "blocked"
        state.updated_at = _iso()
        _write_json(state_path, state.model_dump(mode="json", by_alias=True))
        raise
    state.status = "completed"
    state.updated_at = _iso()
    _write_json(state_path, state.model_dump(mode="json", by_alias=True))
    return state


def _load_state(output_dir: Path) -> BenchmarkRunState:
    path = output_dir / "run-state.json"
    try:
        return BenchmarkRunState.model_validate(_read_json(path))
    except (ValueError, TypeError) as exc:
        raise BenchmarkError("run_state_invalid", str(exc)) from exc


def _review_record_for(key: str, result: BenchmarkCaseResult) -> TeacherReviewRecord:
    if result.artifact is None:
        raise BenchmarkError("review_artifact_missing", f"No successful artifact for {key}")
    return TeacherReviewRecord(
        case_key=key,
        case_id=result.case_id,
        seed=result.seed,
        artifact_id=result.artifact.artifact_id,
    )


def write_review_package(spec_path: Path, output_dir: Path) -> Path:
    spec = load_benchmark_spec(spec_path)
    state = _load_state(output_dir)
    package_dir = output_dir / "review-package"
    images_dir = package_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    case_by_id = {case.case_id: case for case in spec.cases}
    records: list[TeacherReviewRecord] = []
    cards: list[dict[str, Any]] = []
    project_dir = Path(state.project_dir)
    for key, result in state.results.items():
        if result.status != "succeeded" or result.artifact is None:
            continue
        record = _review_record_for(key, result)
        records.append(record)
        case = case_by_id[result.case_id]
        source = project_dir / result.artifact.path
        target = images_dir / f"{key.replace('@', '-')}.png"
        if not source.is_file():
            raise BenchmarkError("review_image_missing", f"Review image is missing: {source}")
        shutil.copyfile(source, target)
        cards.append(
            {
                "key": key,
                "case": case.model_dump(mode="json", by_alias=True),
                "seed": result.seed,
                "artifact_id": result.artifact.artifact_id,
                "image": f"images/{target.name}",
            }
        )
    _write_json(
        package_dir / "teacher-reviews.pending.json",
        {
            "schema": REVIEW_SCHEMA,
            "benchmark_id": spec.benchmark_id,
            "benchmark_version": spec.version,
            "run_id": state.run_id,
            "records": [record.model_dump(mode="json", by_alias=True) for record in records],
        },
    )
    readme = (
        "# Phase 2C.1 教师图片评审包\n\n"
        "本包只包含真实生成图片、案例合同和空白评审记录。所有评分字段初始为空，"
        "`pending_review` 不是通过结论。教师完成评分后，在界面点击 Download reviews.json，"
        "再使用 `benchmark_phase2c1.py report --review-file <file>` 导入。\n\n"
        "评审维度：教学目标相关性、指令遵循、人物/物体数量、动作、空间关系、课堂可用性、"
        "视觉完整性、文化与年龄适切性、是否需要重新生成、是否可直接用于课件。\n"
    )
    (package_dir / "README.md").write_text(readme, encoding="utf-8")
    (package_dir / "index.html").write_text(_review_html(cards), encoding="utf-8")
    return package_dir


def _review_html(cards: list[dict[str, Any]]) -> str:
    encoded = json.dumps(cards, ensure_ascii=False).replace("<", "\\u003c")
    labels = sorted(_FAILURE_LABELS)
    score_fields = [
        ("goal_relevance", "教学目标相关性"),
        ("instruction_following", "指令遵循"),
        ("person_object_count", "人物和物体数量"),
        ("action_accuracy", "动作准确性"),
        ("spatial_relation_accuracy", "空间关系准确性"),
        ("classroom_usability", "课堂可用性"),
        ("visual_integrity", "视觉完整性"),
        ("cultural_age_appropriateness", "文化与年龄适切性"),
    ]
    score_markup = "".join(
        f'<label>{html.escape(label)}<select data-score="{field}"><option value="">未评审</option>'
        + "".join(f'<option value="{score}">{score}</option>' for score in range(1, 6))
        + "</select></label>"
        for field, label in score_fields
    )
    failure_markup = "".join(
        f'<label class="failure"><input type="checkbox" value="{html.escape(label)}">{html.escape(label)}</label>'
        for label in labels
    )
    return f"""<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Phase 2C.1 Teacher Image Review</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222}}
article{{border:1px solid #ccc;border-radius:10px;padding:1rem;margin:1rem 0}}
img{{max-width:512px;width:100%;background:#eee;border-radius:6px}}
.scores{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:.5rem}}
label{{display:flex;flex-direction:column;gap:.2rem}} select,textarea,button{{font:inherit;padding:.35rem}}
.failure{{display:inline-flex;flex-direction:row;margin:.25rem .5rem 0 0}}
textarea{{width:100%;min-height:5rem;box-sizing:border-box}} button{{margin:.75rem .5rem .75rem 0;cursor:pointer}}
.pending{{color:#8a4b00}} .reviewed{{color:#136f3a}}
</style>
<body><h1>Phase 2C.1 教师图片质量评审</h1>
<p>所有评分初始为空。自动技术检查不等于教师结论；只有教师明确点击“标记已评审”后才会产生 reviewed 记录。</p>
<button id="download">Download reviews.json</button><span id="count"></span><main id="cards"></main>
<script>
const cards={encoded}; const records={{}};
const scoreFields={json.dumps([field for field, _ in score_fields], ensure_ascii=False)};
const labels={json.dumps(labels, ensure_ascii=False)};
for(const card of cards){{ records[card.key]={{schema:"hanclassstudio.teacher_image_review.v1",case_key:card.key,case_id:card.case.case_id,seed:card.seed,artifact_id:card.artifact_id,review_state:"pending_review",reviewer_id:"",failure_labels:[],regeneration_required:null,direct_courseware_use:null,notes:""}}; }}
function render(){{
 const root=document.querySelector('#cards'); root.innerHTML='';
 for(const card of cards){{const r=records[card.key]; const article=document.createElement('article'); article.dataset.key=card.key;
 article.innerHTML=`<h2>${{card.case.title}} <small>${{card.key}}</small></h2><p><b>教学目标：</b>${{card.case.teaching_goal}}</p><p><b>预期：</b>${{card.case.must_satisfy.join('；')}}</p><img src="${{card.image}}" alt="${{card.case.title}}"><div class="scores">{score_markup}</div><p><b>失败标签</b></p><div class="failures">{failure_markup}</div><label>是否需要重新生成<select data-decision="regeneration_required"><option value="">未评审</option><option value="true">是</option><option value="false">否</option></select></label><label>是否可直接用于课件<select data-decision="direct_courseware_use"><option value="">未评审</option><option value="true">是</option><option value="false">否</option></select></label><label>教师备注<textarea data-notes></textarea></label><button data-review>标记已评审</button><span class="pending" data-status> pending_review</span>`;
 for(const select of article.querySelectorAll('[data-score]')) select.addEventListener('change',e=>r[e.target.dataset.score]=e.target.value?Number(e.target.value):null);
 for(const checkbox of article.querySelectorAll('.failure input')) checkbox.addEventListener('change',e=>{{r.failure_labels=[...article.querySelectorAll('.failure input:checked')].map(x=>x.value);}});
 for(const select of article.querySelectorAll('[data-decision]')) select.addEventListener('change',e=>r[e.target.dataset.decision]=e.target.value===''?null:e.target.value==='true');
 article.querySelector('[data-notes]').addEventListener('input',e=>r.notes=e.target.value);
 article.querySelector('[data-review]').addEventListener('click',()=>{{
  const complete=scoreFields.every(field=>Number.isInteger(r[field])&&r[field]>=1&&r[field]<=5)
    &&typeof r.regeneration_required==='boolean'&&typeof r.direct_courseware_use==='boolean';
  if(!complete){{window.alert('请先完成全部评分和两个使用决策，再标记已评审。');return;}}
  r.review_state='reviewed'; article.querySelector('[data-status]').textContent=' reviewed'; article.querySelector('[data-status]').className='reviewed';
 }});
 root.appendChild(article); }}
 document.querySelector('#count').textContent=` ${{cards.length}} 张待评审图片`;
}}
document.querySelector('#download').onclick=()=>{{const blob=new Blob([JSON.stringify({{schema:"{REVIEW_SCHEMA}",records:Object.values(records)}},null,2)],{{type:'application/json'}}); const a=document.createElement('a'); a.href=URL.createObjectURL(blob); a.download='teacher-reviews.json'; a.click(); URL.revokeObjectURL(a.href);}};
render();
</script></body>"""


def _load_reviews(path: Path) -> list[TeacherReviewRecord]:
    raw = _read_json(path)
    if not isinstance(raw, dict) or raw.get("schema") != REVIEW_SCHEMA or not isinstance(raw.get("records"), list):
        raise BenchmarkError("review_file_invalid", "Teacher review file has an unknown schema")
    try:
        return [TeacherReviewRecord.model_validate(item) for item in raw["records"]]
    except (ValueError, TypeError) as exc:
        raise BenchmarkError("review_file_invalid", str(exc)) from exc


def aggregate_benchmark(
    spec_path: Path,
    output_dir: Path,
    *,
    review_path: Path | None = None,
) -> dict[str, Any]:
    spec = load_benchmark_spec(spec_path)
    state = _load_state(output_dir)
    case_by_id = {case.case_id: case for case in spec.cases}
    category_counts: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "succeeded": 0, "failed": 0, "pending": 0, "technical_success_rate": None}
    )
    technical_failures: Counter[str] = Counter()
    for result in state.results.values():
        category = case_by_id[result.case_id].category
        counts = category_counts[category]
        counts["total"] += 1
        if result.status == "succeeded":
            counts["succeeded"] += 1
        elif result.status == "failed":
            counts["failed"] += 1
            if result.error:
                technical_failures[result.error.code] += 1
        else:
            counts["pending"] += 1
    for counts in category_counts.values():
        if counts["total"]:
            counts["technical_success_rate"] = round(counts["succeeded"] / counts["total"], 4)
    reviews: list[TeacherReviewRecord] = []
    if review_path is not None:
        reviews = _load_reviews(review_path)
        expected = {
            key: result
            for key, result in state.results.items()
            if result.status == "succeeded" and result.artifact is not None
        }
        for review in reviews:
            if review.case_key not in expected:
                raise BenchmarkError("review_target_invalid", f"Review targets unknown or failed case: {review.case_key}")
            if expected[review.case_key].artifact.artifact_id != review.artifact_id:
                raise BenchmarkError("review_artifact_mismatch", f"Review artifact changed for {review.case_key}")
    report = {
        "schema": "hanclassstudio.teaching_image_benchmark_report.v1",
        "benchmark_id": spec.benchmark_id,
        "benchmark_version": spec.version,
        "spec_sha256": _sha256(spec.model_dump(mode="json", by_alias=True)),
        "run_id": state.run_id,
        "run_status": state.status,
        "generated_at": _iso(),
        "selected_cases": len(state.results),
        "succeeded": sum(result.status == "succeeded" for result in state.results.values()),
        "failed": sum(result.status == "failed" for result in state.results.values()),
        "pending_or_invalidated": sum(result.status not in {"succeeded", "failed"} for result in state.results.values()),
        "technical_success_rate": round(
            sum(result.status == "succeeded" for result in state.results.values()) / len(state.results), 4
        )
        if state.results
        else None,
        "category_results": dict(sorted(category_counts.items())),
        "technical_failure_frequency": dict(sorted(technical_failures.items())),
        "teacher_review": {
            "conclusion": None if not reviews else "teacher_data_imported",
            "records_imported": len(reviews),
            "records_pending_without_teacher": max(
                0,
                sum(result.status == "succeeded" for result in state.results.values())
                - sum(review.review_state == "reviewed" for review in reviews),
            ),
            "automatic_teacher_scores": False,
            "failure_label_frequency": dict(
                sorted(Counter(label for review in reviews for label in review.failure_labels).items())
            ),
        },
        "review_package": str((output_dir / "review-package").resolve()),
        "limitations": [
            "Technical success is not teaching quality success.",
            "Teacher ratings and failure labels remain empty until a teacher submits the review package.",
            "This benchmark does not change the fixed model, Workflow Pack, or production prompt profile.",
        ],
    }
    _write_json(output_dir / "benchmark-report.json", report)
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 2C.1 controlled teaching-image benchmark")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run or resume a benchmark")
    run.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/cases.v1.json"))
    run.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-benchmark"))
    run.add_argument("--case-id", action="append", dest="case_ids")
    run.add_argument("--case-limit", type=int)
    run.add_argument("--max-attempts", type=int, default=2)
    package = sub.add_parser("review-package", help="build portable teacher review package")
    package.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/cases.v1.json"))
    package.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-benchmark"))
    report = sub.add_parser("report", help="aggregate technical results and optional teacher reviews")
    report.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/cases.v1.json"))
    report.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-benchmark"))
    report.add_argument("--review-file", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            state = run_benchmark(
                args.spec,
                args.output_dir,
                case_ids=args.case_ids,
                case_limit=args.case_limit,
                max_attempts=args.max_attempts,
            )
            print(json.dumps(state.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        elif args.command == "review-package":
            print(write_review_package(args.spec, args.output_dir))
        elif args.command == "report":
            print(json.dumps(aggregate_benchmark(args.spec, args.output_dir, review_path=args.review_file), ensure_ascii=False, indent=2))
        return 0
    except BenchmarkBlockedError as exc:
        print(f"BLOCKED [{exc.code}]: {exc.message}", file=sys.stderr)
        return 2
    except BenchmarkError as exc:
        print(f"ERROR [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("PAUSED: interrupt received; run state was preserved", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
