"""Controlled SD 1.5 parameter/prompt ablation benchmark.

This module is evaluation-only. It reuses the fixed TeachingImageRequest entry
point and temporarily changes only the compiled plan for three named variants;
the production Workflow Pack and its defaults remain unchanged.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import shutil
import threading
import time
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import comfyui_teaching_image as image_runtime
from .comfyui_model import load_workflow_pack
from .comfyui_teaching_image import (
    TeachingImageError,
    TeachingImageRequest,
    generate_teaching_image,
    verify_png,
)
from .models import AssetManifest, TeachingImageProvenance, VerifiedImageArtifact
from .teaching_image_benchmark import (
    BenchmarkBlockedError,
    BenchmarkError,
    BenchmarkExpected,
    BenchmarkFixedIdentity,
    BenchmarkObservedIdentity,
    BenchmarkRequest,
    _capture_identity,
    _expected_fixed_identity,
    _read_json,
    _same_execution_identity,
    _sha256,
    _write_json,
)

ABLATION_SCHEMA = "hanclassstudio.teaching_image_ablation.v1"
REVIEW_SCHEMA = "hanclassstudio.teaching_image_ablation_review.v1"
_CONFIG_IDS = ("A", "B", "C")
_CASE_CATEGORIES = frozenset(
    {
        "single_object",
        "spatial_relation",
        "two_person_communication",
        "person_action",
        "person_count",
        "classroom_activity",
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
        "merged_people",
        "visually_confusing",
        "not_teaching_usable",
    }
)
_RATING_FIELDS = (
    "visual_quality",
    "prompt_adherence",
    "object_count_accuracy",
    "action_accuracy",
    "spatial_relation_accuracy",
    "teaching_usability",
    "anatomy_quality",
)
_STATE_LOCK = threading.RLock()


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class AblationConfig(_StrictModel):
    config_id: Literal["A", "B", "C"]
    name: str = Field(min_length=1, max_length=100)
    sampler_name: Literal["euler", "dpmpp_2m"]
    scheduler: Literal["normal", "karras"]
    steps: int = Field(ge=1, le=100)
    cfg: float = Field(gt=0, le=30)
    prompt_profile_id: str = Field(min_length=1, max_length=100)
    positive_prefix: str | None = Field(default=None, max_length=800)
    positive_suffix: str | None = Field(default=None, max_length=400)
    negative_prompt: str | None = Field(default=None, max_length=1600)

    @model_validator(mode="after")
    def _fixed_variant_contract(self) -> AblationConfig:
        expected = {
            "A": ("euler", "normal", 20, 7.0, "soft-flat-educational-v1"),
            "B": ("dpmpp_2m", "karras", 30, 6.0, "soft-flat-educational-v1"),
            "C": ("dpmpp_2m", "karras", 30, 6.0, "ablation-clean-modern-v1"),
        }[self.config_id]
        if (self.sampler_name, self.scheduler, self.steps, self.cfg, self.prompt_profile_id) != expected:
            raise ValueError(f"configuration {self.config_id} has mutable parameters")
        if self.config_id == "C":
            if not self.positive_prefix or not self.positive_suffix or not self.negative_prompt:
                raise ValueError("configuration C requires its fixed prompt profile")
        elif any(value is not None for value in (self.positive_prefix, self.positive_suffix, self.negative_prompt)):
            raise ValueError("configurations A and B inherit the fixed Workflow Pack prompt profile")
        return self


class AblationCase(_StrictModel):
    case_id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    category: Literal[
        "single_object",
        "spatial_relation",
        "two_person_communication",
        "person_action",
        "person_count",
        "classroom_activity",
    ]
    teaching_goal: str = Field(min_length=1, max_length=500)
    prompt: str = Field(min_length=1, max_length=800)
    request: BenchmarkRequest
    expected: BenchmarkExpected
    must_satisfy: list[str] = Field(min_length=1, max_length=12)
    severe_failures: list[str] = Field(min_length=1, max_length=12)
    seeds: list[int] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def _case_contract(self) -> AblationCase:
        expected_prompt = (
            f"subject: {self.request.subject}; action: {self.request.action}; "
            f"environment: {self.request.environment}"
        )
        if self.prompt != expected_prompt:
            raise ValueError("case prompt must be the canonical controlled request intent")
        if len(set(self.seeds)) != 3:
            raise ValueError("each ablation case must have exactly three unique seeds")
        if self.request.aspect_ratio != "4:3":
            raise ValueError("the ablation uses the fixed 4:3 dimensions for every case")
        return self


class AblationSpec(_StrictModel):
    schema_: Literal["hanclassstudio.teaching_image_ablation.v1"] = Field(
        default=ABLATION_SCHEMA, alias="schema"
    )
    experiment_id: Literal["phase2c1-sd15-ablation"]
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    fixed_identity: BenchmarkFixedIdentity
    configurations: list[AblationConfig] = Field(min_length=3, max_length=3)
    cases: list[AblationCase] = Field(min_length=6, max_length=6)

    @model_validator(mode="after")
    def _experiment_contract(self) -> AblationSpec:
        if [config.config_id for config in self.configurations] != list(_CONFIG_IDS):
            raise ValueError("ablation configurations must be ordered A, B, C")
        if len({case.case_id for case in self.cases}) != 6:
            raise ValueError("ablation case ids must be unique")
        if {case.category for case in self.cases} != _CASE_CATEGORIES:
            raise ValueError("ablation must cover the six required representative categories")
        return self


class AblationErrorRecord(_StrictModel):
    code: str
    message: str
    attempt: int = Field(ge=1)
    recoverable: bool = True
    occurred_at: str


class AblationVisualPrecheck(_StrictModel):
    status: Literal["passed", "warning"]
    blank_like: bool
    near_solid: bool
    distinct_colors: int = Field(ge=0)
    sampled_pixels: int = Field(ge=0)


class AblationTechnicalCheck(_StrictModel):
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
    duration_seconds: float = Field(ge=0)
    visual_precheck: AblationVisualPrecheck
    checks: list[str] = Field(min_length=1)


class AblationCaseResult(_StrictModel):
    case_id: str
    config_id: Literal["A", "B", "C"]
    seed: int
    status: Literal["pending", "running", "succeeded", "failed", "invalidated"] = "pending"
    attempts: int = Field(default=0, ge=0)
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: float = Field(default=0, ge=0)
    artifact: VerifiedImageArtifact | None = None
    technical_checks: AblationTechnicalCheck | None = None
    error: AblationErrorRecord | None = None
    manual_review: None = None


class AblationReviewRecord(_StrictModel):
    schema_: Literal["hanclassstudio.teaching_image_ablation_review.v1"] = Field(
        default=REVIEW_SCHEMA, alias="schema"
    )
    review_key: str
    case_id: str
    config_id: Literal["A", "B", "C"]
    seed: int
    artifact_id: str
    review_state: Literal["pending_review", "reviewed"] = "pending_review"
    reviewer_id: str = ""
    visual_quality: int | None = Field(default=None, ge=1, le=5)
    prompt_adherence: int | None = Field(default=None, ge=1, le=5)
    object_count_accuracy: int | None = Field(default=None, ge=1, le=5)
    action_accuracy: int | None = Field(default=None, ge=1, le=5)
    spatial_relation_accuracy: int | None = Field(default=None, ge=1, le=5)
    teaching_usability: int | None = Field(default=None, ge=1, le=5)
    anatomy_quality: int | None = Field(default=None, ge=1, le=5)
    needs_regeneration: bool | None = None
    failure_tags: list[str] = Field(default_factory=list)
    reviewer_notes: str = Field(default="", max_length=3000)

    @model_validator(mode="after")
    def _review_contract(self) -> AblationReviewRecord:
        if any(tag not in _FAILURE_LABELS for tag in self.failure_tags):
            raise ValueError("unknown ablation failure tag")
        if len(set(self.failure_tags)) != len(self.failure_tags):
            raise ValueError("ablation failure tags must be unique")
        if self.review_state == "reviewed":
            if any(getattr(self, field) is None for field in _RATING_FIELDS):
                raise ValueError("reviewed ablation records require every rating")
            if self.needs_regeneration is None:
                raise ValueError("reviewed ablation records require needs_regeneration")
        return self


class AblationRunState(_StrictModel):
    schema_: Literal["hanclassstudio.teaching_image_ablation_run.v1"] = Field(
        default="hanclassstudio.teaching_image_ablation_run.v1", alias="schema"
    )
    run_id: str = Field(pattern=r"^[a-z0-9-]{8,100}$")
    experiment_id: str
    experiment_version: str
    spec_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_dir: str
    project_dir: str
    selected_case_ids: list[str]
    selected_config_ids: list[str]
    selected_case_seeds: dict[str, list[int]]
    execution_identity: BenchmarkObservedIdentity | None = None
    status: Literal["running", "paused", "completed", "blocked"] = "running"
    results: dict[str, AblationCaseResult] = Field(default_factory=dict)
    started_at: str
    updated_at: str
    block: AblationErrorRecord | None = None


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _error(code: str, message: str, attempt: int, recoverable: bool = True) -> AblationErrorRecord:
    return AblationErrorRecord(
        code=code,
        message=message,
        attempt=attempt,
        recoverable=recoverable,
        occurred_at=_iso(),
    )


def load_ablation_spec(path: Path) -> AblationSpec:
    try:
        spec = AblationSpec.model_validate(_read_json(path))
    except (ValueError, TypeError) as exc:
        raise BenchmarkError("ablation_schema_invalid", str(exc)) from exc
    fixed = _expected_fixed_identity()
    if spec.fixed_identity != fixed:
        raise BenchmarkError(
            "ablation_identity_invalid",
            "Ablation fixed identity does not match the repository Model/Workflow/Runtime contracts",
        )
    workflow = load_workflow_pack()
    baseline = spec.configurations[0]
    if (
        workflow.sampling.sampler_name != baseline.sampler_name
        or workflow.sampling.scheduler != baseline.scheduler
        or workflow.sampling.steps != baseline.steps
        or workflow.sampling.cfg != baseline.cfg
        or workflow.prompt_profile.id != baseline.prompt_profile_id
    ):
        raise BenchmarkError("ablation_baseline_invalid", "Configuration A no longer matches the fixed Workflow Pack")
    return spec


def _case_key(case_id: str, config_id: str, seed: int) -> str:
    return f"{case_id}@{config_id}@{seed}"


def _request_for(case: AblationCase, config: AblationConfig, seed: int) -> TeachingImageRequest:
    return TeachingImageRequest(
        asset_id=f"abl-{case.case_id}-{config.config_id}-{seed}",
        purpose=case.request.purpose,
        subject=case.request.subject,
        action=case.request.action,
        environment=case.request.environment,
        aspect_ratio=case.request.aspect_ratio,
        seed=seed,
        source_trace=[
            "ablation:phase2c1-sd15-ablation",
            f"case:{case.case_id}",
            f"config:{config.config_id}",
            f"prompt-profile:{config.prompt_profile_id}",
            f"seed:{seed}",
        ],
    )


def _purpose_label(request: TeachingImageRequest) -> str:
    return {
        "classroom_scene": "classroom situation scene",
        "vocabulary_image": "clear vocabulary concept image",
        "teaching_illustration": "teaching courseware illustration",
    }[request.purpose]


def _fixed_positive(request: TeachingImageRequest, workflow: Any) -> str:
    return (
        f"{workflow.prompt_profile.positive_prefix}, {_purpose_label(request)}, "
        f"subject: {request.subject}, action: {request.action}, environment: {request.environment}, "
        f"{workflow.prompt_profile.positive_suffix}"
    )


def _variant_prompts(
    request: TeachingImageRequest,
    config: AblationConfig,
    workflow: Any,
    original_positive: str,
    original_negative: str,
) -> tuple[str, str]:
    if config.config_id != "C":
        return original_positive, original_negative
    assert config.positive_prefix and config.positive_suffix and config.negative_prompt
    return (
        (
            f"{config.positive_prefix}, {_purpose_label(request)}, subject: {request.subject}, "
            f"action: {request.action}, environment: {request.environment}, {config.positive_suffix}"
        ),
        config.negative_prompt,
    )


@contextmanager
def _compiled_variant(config: AblationConfig):
    """Temporarily bind one named experiment variant to the fixed compiler.

    The graph still comes exclusively from ``_fixed_graph``.  A process-local
    lock prevents two variants from changing the compiler concurrently.
    """

    original = image_runtime.compile_teaching_image_request

    def compile_variant(request: TeachingImageRequest, *, model_record: Any, workflow: Any):
        plan = original(request, model_record=model_record, workflow=workflow)
        if config.config_id == "A":
            return plan
        positive, negative = _variant_prompts(
            request, config, workflow, plan.positive_prompt, plan.negative_prompt
        )
        unsigned = plan.model_dump(mode="json")
        unsigned.pop("execution_plan_sha256", None)
        unsigned.update(
            positive_prompt=positive,
            negative_prompt=negative,
            steps=config.steps,
            cfg=config.cfg,
            sampler_name=config.sampler_name,
            scheduler=config.scheduler,
        )
        return image_runtime.CompiledTeachingImagePlan(
            **unsigned,
            execution_plan_sha256=_sha256(unsigned),
        )

    with _STATE_LOCK:
        image_runtime.compile_teaching_image_request = compile_variant
        try:
            yield
        finally:
            image_runtime.compile_teaching_image_request = original


def _visual_precheck(payload: bytes) -> AblationVisualPrecheck:
    try:
        with Image.open(io.BytesIO(payload)) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((64, 48))
            pixels = list(rgb.getdata())
    except Exception as exc:
        raise BenchmarkError("image_visual_precheck_failed", "Generated PNG could not be sampled safely") from exc
    if not pixels:
        raise BenchmarkError("blank_image", "Generated PNG has no pixels")
    colors = set(pixels)
    channel_ranges = [max(pixel[index] for pixel in pixels) - min(pixel[index] for pixel in pixels) for index in range(3)]
    near_solid = len(colors) <= 8 or max(channel_ranges) <= 5
    blank_like = len(colors) <= 2
    return AblationVisualPrecheck(
        status="warning" if near_solid else "passed",
        blank_like=blank_like,
        near_solid=near_solid,
        distinct_colors=len(colors),
        sampled_pixels=len(pixels),
    )


def _technical_check(
    project_dir: Path,
    case: AblationCase,
    config: AblationConfig,
    seed: int,
    artifact: VerifiedImageArtifact,
    identity: BenchmarkObservedIdentity,
    duration_seconds: float,
) -> AblationTechnicalCheck:
    image_path = project_dir / artifact.path
    provenance_path = project_dir / artifact.provenance_ref
    if not image_path.is_file() or not provenance_path.is_file():
        raise BenchmarkError("artifact_missing", "Ablation image or provenance file is missing")
    payload = image_path.read_bytes()
    verified = verify_png(payload, expected_width=512, expected_height=384, maximum_bytes=32 * 1024**2)
    if verified.sha256 != artifact.sha256 or verified.size_bytes != artifact.size_bytes:
        raise BenchmarkError("artifact_hash_mismatch", "Ablation image hash or size differs from artifact")
    precheck = _visual_precheck(payload)
    if precheck.blank_like:
        raise BenchmarkError("blank_image", "Ablation image is blank-like")
    provenance_bytes = provenance_path.read_bytes()
    provenance = TeachingImageProvenance.model_validate_json(provenance_bytes)
    provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
    if provenance_sha != artifact.provenance_sha256:
        raise BenchmarkError("provenance_hash_mismatch", "Ablation provenance hash differs from artifact")
    request = _request_for(case, config, seed)
    request_sha = _sha256(request.model_dump(mode="json", by_alias=True))
    workflow = load_workflow_pack()
    expected_positive = _fixed_positive(request, workflow)
    if config.config_id == "C":
        expected_positive, expected_negative = _variant_prompts(
            request, config, workflow, expected_positive, workflow.prompt_profile.negative
        )
    else:
        expected_negative = workflow.prompt_profile.negative
    if provenance.request_sha256 != request_sha:
        raise BenchmarkError("request_provenance_mismatch", "Provenance does not identify this ablation request")
    if provenance.seed != seed or provenance.source_trace != request.source_trace:
        raise BenchmarkError("provenance_case_mismatch", "Provenance case/config/seed trace differs")
    if (
        provenance.runtime_version != identity.runtime_version
        or provenance.runtime_source_commit != identity.runtime_source_commit
        or provenance.runtime_installation_identity != identity.runtime_installation_identity
        or provenance.runtime_process_identity != identity.runtime_process_identity
        or provenance.runtime_port != identity.runtime_port
        or provenance.model_package_id != identity.model_package_id
        or provenance.model_version != identity.model_version
        or provenance.model_sha256 != identity.model_sha256
        or provenance.model_installation_identity != identity.model_installation_identity
        or provenance.workflow_pack_id != identity.workflow_pack_id
        or provenance.workflow_version != identity.workflow_version
        or provenance.workflow_pack_sha256 != identity.workflow_pack_sha256
    ):
        raise BenchmarkError("provenance_identity_mismatch", "Provenance identity differs from the run identity")
    if (
        provenance.steps != config.steps
        or provenance.cfg != config.cfg
        or provenance.sampler_name != config.sampler_name
        or provenance.scheduler != config.scheduler
        or provenance.positive_prompt != expected_positive
        or provenance.negative_prompt != expected_negative
    ):
        raise BenchmarkError("provenance_config_mismatch", "Provenance sampling or prompt does not match config")
    manifest_path = project_dir / "assets/data/asset_manifest.json"
    manifest = AssetManifest.model_validate_json(manifest_path.read_bytes())
    matches = [asset for asset in manifest.images if asset.id == request.asset_id]
    if len(matches) != 1 or matches[0].review_state != "pending_review":
        raise BenchmarkError("manifest_registration_invalid", "Ablation Asset Manifest entry is missing or not pending")
    registered = matches[0].verified_image_artifact
    if registered is None or registered.artifact_id != artifact.artifact_id:
        raise BenchmarkError("manifest_registration_invalid", "Manifest artifact does not match ablation output")
    return AblationTechnicalCheck(
        image_path=artifact.path,
        provenance_path=artifact.provenance_ref,
        width=verified.width,
        height=verified.height,
        image_size_bytes=verified.size_bytes,
        image_sha256=verified.sha256,
        provenance_sha256=provenance_sha,
        manifest_asset_id=request.asset_id,
        request_sha256=request_sha,
        execution_plan_sha256=provenance.execution_plan_sha256,
        duration_seconds=duration_seconds,
        visual_precheck=precheck,
        checks=[
            "png_signature_crc_dimensions",
            "image_sha256",
            "visual_nonblank_precheck",
            "provenance_sha256_and_identity",
            "sampling_and_prompt_config",
            "asset_manifest_single_pending_review_entry",
        ],
    )


def _result_is_reusable(
    project_dir: Path,
    case: AblationCase,
    config: AblationConfig,
    result: AblationCaseResult,
    identity: BenchmarkObservedIdentity,
) -> bool:
    if result.status != "succeeded" or result.artifact is None or result.technical_checks is None:
        return False
    try:
        _technical_check(project_dir, case, config, result.seed, result.artifact, identity, result.duration_seconds)
    except (BenchmarkError, TeachingImageError, OSError, ValueError):
        return False
    return True


def run_ablation(
    spec_path: Path,
    output_dir: Path,
    *,
    case_ids: list[str] | None = None,
    config_ids: list[str] | None = None,
    max_attempts: int = 2,
) -> AblationRunState:
    if max_attempts < 1 or max_attempts > 3:
        raise BenchmarkError("invalid_attempts", "max_attempts must be between 1 and 3")
    spec = load_ablation_spec(spec_path)
    spec_sha = _sha256(spec.model_dump(mode="json", by_alias=True))
    output_dir = output_dir.resolve()
    project_dir = output_dir / "project"
    state_path = output_dir / "run-state.json"
    cases = {case.case_id: case for case in spec.cases}
    configs = {config.config_id: config for config in spec.configurations}
    selected_cases = list(dict.fromkeys(case_ids or [case.case_id for case in spec.cases]))
    selected_configs = list(dict.fromkeys(config_ids or list(_CONFIG_IDS)))
    if set(selected_cases) - set(cases):
        raise BenchmarkError("unknown_case", "Ablation selection contains an unknown case")
    if set(selected_configs) - set(configs) or not selected_configs:
        raise BenchmarkError("unknown_config", "Ablation selection contains an unknown configuration")
    selected_seeds = {case_id: cases[case_id].seeds for case_id in selected_cases}
    if state_path.exists():
        try:
            state = AblationRunState.model_validate(_read_json(state_path))
        except (ValueError, TypeError) as exc:
            raise BenchmarkError("ablation_state_invalid", str(exc)) from exc
        if (
            state.spec_sha256 != spec_sha
            or state.selected_case_ids != selected_cases
            or state.selected_config_ids != selected_configs
            or state.selected_case_seeds != selected_seeds
        ):
            raise BenchmarkError("ablation_state_mismatch", "Existing state belongs to a different ablation selection")
        if state.status == "blocked":
            raise BenchmarkBlockedError(
                state.block.code if state.block else "ablation_blocked",
                state.block.message if state.block else "Ablation run is blocked; restore identity and start a new run",
            )
        observed = _capture_identity()
        if state.execution_identity is None:
            state.execution_identity = observed
        elif not _same_execution_identity(state.execution_identity, observed):
            state.status = "blocked"
            state.block = _error(
                "ablation_identity_changed",
                "Runtime process, installation, model, or fixed package identity changed",
                max((result.attempts for result in state.results.values()), default=0) + 1,
                recoverable=False,
            )
            state.updated_at = _iso()
            _write_json(state_path, state.model_dump(mode="json", by_alias=True))
            raise BenchmarkBlockedError(state.block.code, state.block.message)
        was_completed = state.status == "completed"
        state.status = "running"
    else:
        observed = _capture_identity()
        now = _iso()
        was_completed = False
        state = AblationRunState(
            run_id=f"phase2c1-ablation-{int(time.time())}-{uuid.uuid4().hex[:8]}",
            experiment_id=spec.experiment_id,
            experiment_version=spec.version,
            spec_sha256=spec_sha,
            output_dir=str(output_dir),
            project_dir=str(project_dir),
            selected_case_ids=selected_cases,
            selected_config_ids=selected_configs,
            selected_case_seeds=selected_seeds,
            execution_identity=observed,
            started_at=now,
            updated_at=now,
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)
    _write_json(state_path, state.model_dump(mode="json", by_alias=True))
    try:
        for case_id in selected_cases:
            case = cases[case_id]
            for config_id in selected_configs:
                config = configs[config_id]
                for seed in case.seeds:
                    key = _case_key(case_id, config_id, seed)
                    result = state.results.get(key) or AblationCaseResult(
                        case_id=case_id, config_id=config_id, seed=seed
                    )
                    state.results[key] = result
                    if _result_is_reusable(project_dir, case, config, result, state.execution_identity):
                        continue
                    if was_completed and result.status in {"failed", "invalidated"}:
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
                        started = time.monotonic()
                        try:
                            observed = _capture_identity()
                            if state.execution_identity is None or not _same_execution_identity(
                                state.execution_identity, observed
                            ):
                                raise BenchmarkBlockedError(
                                    "ablation_identity_changed",
                                    "Runtime identity changed during the ablation",
                                )
                            request = _request_for(case, config, seed)
                            with _compiled_variant(config):
                                artifact = generate_teaching_image(project_dir, request)
                            duration = time.monotonic() - started
                            checks = _technical_check(
                                project_dir,
                                case,
                                config,
                                seed,
                                artifact,
                                state.execution_identity,
                                duration,
                            )
                            result.status = "succeeded"
                            result.completed_at = _iso()
                            result.duration_seconds += duration
                            result.artifact = artifact
                            result.technical_checks = checks
                            result.error = None
                            break
                        except BenchmarkBlockedError as exc:
                            result.status = "invalidated"
                            result.error = _error(exc.code, exc.message, attempt, recoverable=False)
                            state.status = "blocked"
                            state.block = result.error
                            raise
                        except (BenchmarkError, TeachingImageError, OSError, ValueError) as exc:
                            duration = time.monotonic() - started
                            result.duration_seconds += duration
                            code = getattr(exc, "code", "ablation_execution_failed")
                            message = getattr(exc, "message", str(exc))
                            result.error = _error(code, message, attempt)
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


def _review_record_for(key: str, result: AblationCaseResult) -> AblationReviewRecord:
    if result.artifact is None:
        raise BenchmarkError("review_artifact_missing", f"No successful artifact for {key}")
    return AblationReviewRecord(
        review_key=key,
        case_id=result.case_id,
        config_id=result.config_id,
        seed=result.seed,
        artifact_id=result.artifact.artifact_id,
    )


def write_review_package(spec_path: Path, output_dir: Path) -> Path:
    spec = load_ablation_spec(spec_path)
    state = AblationRunState.model_validate(_read_json(output_dir / "run-state.json"))
    package_dir = output_dir / "review-package"
    images_dir = package_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    case_by_id = {case.case_id: case for case in spec.cases}
    config_by_id = {config.config_id: config for config in spec.configurations}
    records: list[AblationReviewRecord] = []
    cards: list[dict[str, Any]] = []
    for key, result in state.results.items():
        if result.status != "succeeded" or result.artifact is None:
            continue
        source = Path(state.project_dir) / result.artifact.path
        if not source.is_file():
            raise BenchmarkError("review_image_missing", f"Review image is missing: {source}")
        target = images_dir / f"{key.replace('@', '-')}.png"
        shutil.copyfile(source, target)
        records.append(_review_record_for(key, result))
        cards.append(
            {
                "key": key,
                "case": case_by_id[result.case_id].model_dump(mode="json", by_alias=True),
                "config": config_by_id[result.config_id].model_dump(mode="json", by_alias=True),
                "seed": result.seed,
                "artifact_id": result.artifact.artifact_id,
                "image": f"images/{target.name}",
            }
        )
    cards.sort(key=lambda card: (card["case"]["case_id"], card["seed"], card["config"]["config_id"]))
    _write_json(
        package_dir / "teacher-reviews.pending.json",
        {
            "schema": REVIEW_SCHEMA,
            "experiment_id": spec.experiment_id,
            "experiment_version": spec.version,
            "run_id": state.run_id,
            "records": [record.model_dump(mode="json", by_alias=True) for record in records],
        },
    )
    with (package_dir / "teacher-reviews.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "review_key", "case_id", "config_id", "seed", "artifact_id", "review_state", "reviewer_id",
                *_RATING_FIELDS, "needs_regeneration", "failure_tags", "reviewer_notes",
            ],
        )
        writer.writeheader()
        for record in records:
            values = record.model_dump(mode="json", by_alias=True)
            writer.writerow(
                {
                    field: "|".join(values[field]) if field == "failure_tags" else values.get(field)
                    for field in writer.fieldnames
                }
            )
    _write_json(
        package_dir / "experiment-manifest.json",
        {
            "schema": ABLATION_SCHEMA,
            "experiment_id": spec.experiment_id,
            "experiment_version": spec.version,
            "run_id": state.run_id,
            "fixed_identity": spec.fixed_identity.model_dump(mode="json"),
            "configurations": [config.model_dump(mode="json") for config in spec.configurations],
            "cases": [case.model_dump(mode="json") for case in spec.cases],
            "results": [result.model_dump(mode="json", by_alias=True) for result in state.results.values()],
        },
    )
    (package_dir / "README.md").write_text(
        "# Phase 2C.1 SD 1.5 参数消融评审包\n\n"
        "本包只报告固定 A/B/C 配置的真实图片和空白人工评审表。自动技术检查不等于教师评价。\n\n"
        "评分字段：visual_quality、prompt_adherence、object_count_accuracy、action_accuracy、"
        "spatial_relation_accuracy、teaching_usability、anatomy_quality、needs_regeneration、"
        "failure_tags、reviewer_notes。请在真实教师评审后提交 JSON 或 CSV，不要由模型代填。\n",
        encoding="utf-8",
    )
    (package_dir / "comparison.html").write_text(_comparison_html(cards), encoding="utf-8")
    return package_dir


def _comparison_html(cards: list[dict[str, Any]]) -> str:
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for card in cards:
        groups[(card["case"]["case_id"], card["seed"])].append(card)
    parts = [
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>Phase 2C.1 SD 1.5 Ablation Comparison</title>",
        (
            "<style>body{font:15px system-ui,sans-serif;max-width:1400px;margin:2rem auto;padding:0 1rem}"
            ".group{border:1px solid #ccc;border-radius:10px;padding:1rem;margin:1rem 0}"
            ".grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1rem}"
            ".card{border:1px solid #ddd;padding:.5rem;border-radius:8px}img{width:100%;background:#eee}"
            "small{color:#555}</style>"
        ),
        "<h1>Phase 2C.1 SD 1.5 参数消融对比</h1>",
        "<p>A/B/C 配置使用相同案例、尺寸、模型、Runtime 和 seed。技术通过不等于教师教学结论。</p>",
        "<p><a href='teacher-reviews.pending.json'>JSON 评审表</a> · <a href='teacher-reviews.csv'>CSV 评审表</a></p>",
    ]
    for (case_id, seed), group in sorted(groups.items()):
        case = group[0]["case"]
        parts.append(
            f"<section class='group'><h2>{html.escape(case_id)} · seed {seed}</h2>"
            f"<p>{html.escape(case['teaching_goal'])}</p>"
            f"<p><b>必须满足：</b>{html.escape('；'.join(case['must_satisfy']))}</p><div class='grid'>"
        )
        for card in sorted(group, key=lambda item: item["config"]["config_id"]):
            config = card["config"]
            parts.append(
                f"<article class='card'><h3>配置 {html.escape(config['config_id'])} · {html.escape(config['name'])}</h3>"
                f"<p><small>{html.escape(config['sampler_name'])} / {html.escape(config['scheduler'])} / "
                f"{config['steps']} steps / CFG {config['cfg']}</small></p>"
                f"<img src='{html.escape(card['image'])}' alt='{html.escape(case_id)} {html.escape(config['config_id'])}'>"
                f"<p><small>artifact {html.escape(card['artifact_id'])}</small></p></article>"
            )
        parts.append("</div></section>")
    return "\n".join(parts) + "\n"


def _load_reviews(path: Path) -> list[AblationReviewRecord]:
    raw = _read_json(path)
    if not isinstance(raw, dict) or raw.get("schema") != REVIEW_SCHEMA or not isinstance(raw.get("records"), list):
        raise BenchmarkError("review_file_invalid", "Ablation review file has an unknown schema")
    try:
        return [AblationReviewRecord.model_validate(item) for item in raw["records"]]
    except (ValueError, TypeError) as exc:
        raise BenchmarkError("review_file_invalid", str(exc)) from exc


def aggregate_ablation(
    spec_path: Path,
    output_dir: Path,
    *,
    review_path: Path | None = None,
) -> dict[str, Any]:
    spec = load_ablation_spec(spec_path)
    state = AblationRunState.model_validate(_read_json(output_dir / "run-state.json"))
    case_by_id = {case.case_id: case for case in spec.cases}
    config_by_id = {config.config_id: config for config in spec.configurations}
    config_results: dict[str, dict[str, Any]] = {}
    case_results: dict[str, dict[str, Any]] = {}
    technical_failures: Counter[str] = Counter()
    warnings: Counter[str] = Counter()
    for config_id in _CONFIG_IDS:
        config_results[config_id] = {
            "name": config_by_id[config_id].name,
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "pending": 0,
            "technical_success_rate": None,
            "mean_duration_seconds": None,
            "near_solid_warnings": 0,
        }
    durations: dict[str, list[float]] = defaultdict(list)
    for result in state.results.values():
        config_counts = config_results[result.config_id]
        config_counts["total"] += 1
        case_counts = case_results.setdefault(
            result.case_id,
            {"category": case_by_id[result.case_id].category, "total": 0, "succeeded": 0, "failed": 0, "pending": 0},
        )
        case_counts["total"] += 1
        if result.status == "succeeded":
            config_counts["succeeded"] += 1
            case_counts["succeeded"] += 1
            if result.technical_checks:
                durations[result.config_id].append(result.duration_seconds)
                if result.technical_checks.visual_precheck.near_solid:
                    config_counts["near_solid_warnings"] += 1
                    warnings["near_solid"] += 1
        elif result.status == "failed":
            config_counts["failed"] += 1
            case_counts["failed"] += 1
            if result.error:
                technical_failures[result.error.code] += 1
        else:
            config_counts["pending"] += 1
            case_counts["pending"] += 1
    for config_id, counts in config_results.items():
        if counts["total"]:
            counts["technical_success_rate"] = round(counts["succeeded"] / counts["total"], 4)
        if durations[config_id]:
            counts["mean_duration_seconds"] = round(sum(durations[config_id]) / len(durations[config_id]), 3)
    reviews: list[AblationReviewRecord] = []
    if review_path is not None:
        reviews = _load_reviews(review_path)
        expected = {
            key: result for key, result in state.results.items() if result.status == "succeeded" and result.artifact
        }
        for review in reviews:
            if review.review_key not in expected:
                raise BenchmarkError("review_target_invalid", f"Review targets unknown result: {review.review_key}")
            if expected[review.review_key].artifact.artifact_id != review.artifact_id:
                raise BenchmarkError("review_artifact_mismatch", f"Review artifact changed: {review.review_key}")
    succeeded = sum(result.status == "succeeded" for result in state.results.values())
    report = {
        "schema": "hanclassstudio.teaching_image_ablation_report.v1",
        "experiment_id": spec.experiment_id,
        "experiment_version": spec.version,
        "spec_sha256": _sha256(spec.model_dump(mode="json", by_alias=True)),
        "run_id": state.run_id,
        "run_status": state.status,
        "generated_at": _iso(),
        "total": len(state.results),
        "succeeded": succeeded,
        "failed": sum(result.status == "failed" for result in state.results.values()),
        "pending_or_invalidated": sum(result.status not in {"succeeded", "failed"} for result in state.results.values()),
        "technical_success_rate": round(succeeded / len(state.results), 4) if state.results else None,
        "config_results": config_results,
        "case_results": dict(sorted(case_results.items())),
        "technical_failure_frequency": dict(sorted(technical_failures.items())),
        "automatic_visual_precheck_warnings": dict(sorted(warnings.items())),
        "teacher_review": {
            "conclusion": None if not reviews else "teacher_data_imported",
            "records_imported": len(reviews),
            "records_pending_without_teacher": max(0, succeeded - sum(review.review_state == "reviewed" for review in reviews)),
            "automatic_teacher_scores": False,
            "failure_tag_frequency": dict(sorted(Counter(tag for review in reviews for tag in review.failure_tags).items())),
        },
        "decision": {
            "status": "pending_teacher_review",
            "message": "Technical output is complete, but parameter/prompt/model quality ranking requires real teacher scores.",
            "production_configuration_changed": False,
        },
        "review_package": str((output_dir / "review-package").resolve()),
        "limitations": [
            "Technical success and automatic visual prechecks are not teacher quality judgments.",
            "The fixed production Workflow Pack and default prompt profile were not changed.",
            "No conclusion about SD 1.5 capability ceiling is made before teacher review.",
        ],
    }
    _write_json(output_dir / "ablation-report.json", report)
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 2C.1 SD 1.5 controlled ablation benchmark")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run or resume the ablation")
    run.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/sd15-ablation.v1.json"))
    run.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-sd15-ablation"))
    run.add_argument("--case-id", action="append", dest="case_ids")
    run.add_argument("--config-id", action="append", dest="config_ids")
    run.add_argument("--max-attempts", type=int, default=2)
    package = sub.add_parser("review-package", help="write comparison and blank teacher review package")
    package.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/sd15-ablation.v1.json"))
    package.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-sd15-ablation"))
    report = sub.add_parser("report", help="aggregate technical results and optional reviews")
    report.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c1/sd15-ablation.v1.json"))
    report.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c1-sd15-ablation"))
    report.add_argument("--review-file", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            state = run_ablation(
                args.spec,
                args.output_dir,
                case_ids=args.case_ids,
                config_ids=args.config_ids,
                max_attempts=args.max_attempts,
            )
            print(json.dumps(state.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        elif args.command == "review-package":
            print(write_review_package(args.spec, args.output_dir))
        else:
            print(json.dumps(aggregate_ablation(args.spec, args.output_dir, review_path=args.review_file), ensure_ascii=False, indent=2))
        return 0
    except BenchmarkBlockedError as exc:
        print(json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False))
        return 2
    except (BenchmarkError, TeachingImageError) as exc:
        print(json.dumps({"error": getattr(exc, "code", "ablation_failed"), "message": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
