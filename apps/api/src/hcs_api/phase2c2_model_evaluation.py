"""Small, resumable model-evaluation contract for Phase 2C.2.

This module is deliberately backend-only and provider-neutral.  It records the
same request/artifact/provenance/Asset Manifest relationships as the teaching
image path, while the actual Diffusers executor lives in the ignored runtime
directory and never changes production model or workflow defaults.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import struct
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "hanclassstudio.phase2c2_model_evaluation.v1"
REVIEW_SCHEMA = "hanclassstudio.phase2c2_model_evaluation_review.v1"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_PNG_BYTES = 32 * 1024 * 1024


class ModelEvaluationError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical(value))


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModelEvaluationError(f"invalid JSON: {path}") from exc


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(canonical(value) + b"\n")
    os.replace(tmp, path)


def _safe_name(value: str) -> str:
    if not value or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in value):
        raise ModelEvaluationError(f"unsafe output name: {value!r}")
    return value


@dataclass(frozen=True)
class EvaluationTask:
    key: str
    candidate_id: str
    variant_id: str
    case_id: str
    seed: int
    request: dict[str, Any]
    plan: dict[str, Any]


def load_spec(path: Path) -> dict[str, Any]:
    spec = read_json(path)
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise ModelEvaluationError("model-evaluation spec schema mismatch")
    if not isinstance(spec.get("candidates"), list) or not spec["candidates"]:
        raise ModelEvaluationError("model-evaluation spec has no candidates")
    if not isinstance(spec.get("cases"), list) or not spec["cases"]:
        raise ModelEvaluationError("model-evaluation spec has no cases")
    if spec.get("dimensions", {}).get("width", 0) <= 0 or spec.get("dimensions", {}).get("height", 0) <= 0:
        raise ModelEvaluationError("model-evaluation dimensions are invalid")
    for case in spec["cases"]:
        if not isinstance(case, dict) or not case.get("id") or not case.get("prompt"):
            raise ModelEvaluationError("each case needs an id and prompt")
        if not case.get("seeds"):
            raise ModelEvaluationError(f"case {case.get('id')} has no fixed seeds")
    return spec


def _candidate(spec: dict[str, Any], candidate_id: str) -> dict[str, Any]:
    try:
        return next(item for item in spec["candidates"] if item["id"] == candidate_id)
    except StopIteration as exc:
        raise ModelEvaluationError(f"unknown candidate: {candidate_id}") from exc


def _case(spec: dict[str, Any], case_id: str) -> dict[str, Any]:
    try:
        return next(item for item in spec["cases"] if item["id"] == case_id)
    except StopIteration as exc:
        raise ModelEvaluationError(f"unknown case: {case_id}") from exc


def _variant(spec: dict[str, Any], variant_id: str) -> dict[str, Any]:
    try:
        return next(item for item in spec["variants"] if item["id"] == variant_id)
    except StopIteration as exc:
        raise ModelEvaluationError(f"unknown variant: {variant_id}") from exc


def _request_for(spec: dict[str, Any], candidate_id: str, variant_id: str, case: dict[str, Any], seed: int) -> tuple[dict[str, Any], dict[str, Any]]:
    candidate = _candidate(spec, candidate_id)
    variant = _variant(spec, variant_id)
    task_id = f"{candidate_id}:{variant_id}:{case['id']}:{seed}"
    asset_id = f"eval-{candidate_id}-{variant_id}-{case['id']}-{seed}"[:78]
    prompt_profile = variant["prompt_profile"]
    request = {
        "schema": "hanclassstudio.teaching_image_request.v1",
        "asset_id": asset_id,
        "purpose": "teaching_illustration",
        "subject": case["expected"],
        "action": case["prompt"],
        "environment": case["environment"],
        "aspect_ratio": "1:1",
        "seed": seed,
        "source_trace": [
            "benchmark:phase2c2-model-evaluation",
            f"candidate:{candidate_id}",
            f"variant:{variant_id}",
            f"case:{case['id']}",
            f"prompt-profile:{prompt_profile['id']}",
            f"seed:{seed}",
        ],
    }
    request_sha = sha256_json(request)
    positive = f"{prompt_profile['positive_prefix']}, {case['prompt']}"
    negative = prompt_profile["negative"]
    plan = {
        "schema": "hanclassstudio.phase2c2_execution_plan.v1",
        "task_id": task_id,
        "request_sha256": request_sha,
        "candidate_id": candidate_id,
        "model_revision": candidate["revision"],
        "variant_id": variant_id,
        "prompt_profile_id": prompt_profile["id"],
        "positive_prompt": positive,
        "negative_prompt": negative,
        "width": spec["dimensions"]["width"],
        "height": spec["dimensions"]["height"],
        "seed": seed,
        "steps": variant["steps"],
        "guidance_scale": variant["guidance_scale"],
        "scheduler": variant["scheduler"],
        "sampler": variant["sampler"],
        "source_trace": request["source_trace"],
    }
    plan["execution_plan_sha256"] = sha256_json(plan)
    return request, plan


def build_tasks(spec: dict[str, Any], candidate_ids: Iterable[str] | None = None) -> list[EvaluationTask]:
    allowed = set(candidate_ids) if candidate_ids is not None else None
    tasks: list[EvaluationTask] = []
    for candidate in spec["candidates"]:
        candidate_id = candidate["id"]
        if allowed is not None and candidate_id not in allowed:
            continue
        if not candidate.get("run_enabled", False):
            continue
        for variant in spec["variants"]:
            for case in spec["cases"]:
                for seed in case["seeds"]:
                    request, plan = _request_for(spec, candidate_id, variant["id"], case, int(seed))
                    tasks.append(EvaluationTask(
                        key=plan["task_id"], candidate_id=candidate_id, variant_id=variant["id"],
                        case_id=case["id"], seed=int(seed), request=request, plan=plan,
                    ))
    return tasks


def verify_png(payload: bytes, *, expected_width: int, expected_height: int) -> dict[str, Any]:
    if len(payload) <= 33 or len(payload) > _MAX_PNG_BYTES or not payload.startswith(_PNG_SIGNATURE):
        raise ModelEvaluationError("PNG signature or size is invalid")
    offset = len(_PNG_SIGNATURE)
    seen_ihdr = False
    seen_idat = False
    seen_iend = False
    chunks = 0
    while offset + 12 <= len(payload):
        length = struct.unpack(">I", payload[offset : offset + 4])[0]
        chunk_start = offset + 8
        chunk_end = chunk_start + length
        crc_end = chunk_end + 4
        if chunk_end > len(payload) or crc_end > len(payload):
            raise ModelEvaluationError("PNG chunk exceeds payload")
        name = payload[offset + 4 : offset + 8]
        data = payload[chunk_start:chunk_end]
        expected_crc = struct.unpack(">I", payload[chunk_end:crc_end])[0]
        if zlib.crc32(name + data) & 0xFFFFFFFF != expected_crc:
            raise ModelEvaluationError("PNG CRC mismatch")
        chunks += 1
        if name == b"IHDR":
            if seen_ihdr or len(data) != 13:
                raise ModelEvaluationError("PNG IHDR is invalid")
            seen_ihdr = True
            width, height = struct.unpack(">II", data[:8])
            if width != expected_width or height != expected_height:
                raise ModelEvaluationError("PNG dimensions differ from the fixed experiment")
        elif name == b"IDAT":
            seen_idat = True
        elif name == b"IEND":
            seen_iend = True
            if crc_end != len(payload):
                raise ModelEvaluationError("PNG has trailing bytes")
            break
        offset = crc_end
    if not (seen_ihdr and seen_idat and seen_iend):
        raise ModelEvaluationError("PNG is missing a required chunk")
    return {"width": expected_width, "height": expected_height, "size_bytes": len(payload), "sha256": sha256_bytes(payload), "chunk_count": chunks}


def _new_state(spec: dict[str, Any], tasks: list[EvaluationTask], identity: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "hanclassstudio.phase2c2_model_evaluation_state.v1",
        "experiment_id": spec["experiment_id"],
        "spec_sha256": sha256_json(spec),
        "identity": identity,
        "identity_sha256": sha256_json(identity),
        "status": "pending",
        "created_at": utc_now(),
        "updated_at": utc_now(),
        "tasks": {
            task.key: {
                "task": task.key,
                "candidate_id": task.candidate_id,
                "variant_id": task.variant_id,
                "case_id": task.case_id,
                "seed": task.seed,
                "request": task.request,
                "plan": task.plan,
                "status": "pending",
                "attempts": 0,
                "result": None,
                "failure": None,
            }
            for task in tasks
        },
    }


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class EvaluationRunner:
    """Stateful runner; one state write occurs after every task attempt."""

    def __init__(self, spec: dict[str, Any], output_dir: Path, state_path: Path, identity: dict[str, Any]) -> None:
        self.spec = spec
        self.output_dir = output_dir
        self.state_path = state_path
        self.identity = identity
        self.tasks = build_tasks(spec)
        self.state = self._load_or_create()

    def _load_or_create(self) -> dict[str, Any]:
        if not self.state_path.exists():
            state = _new_state(self.spec, self.tasks, self.identity)
            write_json(self.state_path, state)
            return state
        state = read_json(self.state_path)
        if state.get("spec_sha256") != sha256_json(self.spec):
            raise ModelEvaluationError("state belongs to a different experiment spec")
        current_identity = sha256_json(self.identity)
        if state.get("identity_sha256") != current_identity:
            invalidated = dict(state)
            invalidated["status"] = "invalidated"
            invalidated["invalidated_at"] = utc_now()
            invalidated["invalidated_reason"] = "runtime/model/pipeline identity changed"
            write_json(self.state_path.with_suffix(".invalidated.json"), invalidated)
            state = _new_state(self.spec, self.tasks, self.identity)
            state["invalidated_previous_state"] = True
            write_json(self.state_path, state)
        return state

    def _save(self) -> None:
        self.state["updated_at"] = utc_now()
        write_json(self.state_path, self.state)

    def _artifact_valid(self, record: dict[str, Any]) -> bool:
        result = record.get("result") or {}
        image = self.output_dir / result.get("image_path", "")
        provenance = self.output_dir / result.get("provenance_path", "")
        if not image.is_file() or not provenance.is_file():
            return False
        try:
            image_bytes = image.read_bytes()
            if sha256_bytes(image_bytes) != result.get("sha256"):
                return False
            if sha256_bytes(provenance.read_bytes()) != result.get("provenance_sha256"):
                return False
            return result.get("identity_sha256") == sha256_json(self.identity)
        except OSError:
            return False

    def _persist(self, task: EvaluationTask, rendered: dict[str, Any]) -> dict[str, Any]:
        png = rendered.get("png_bytes")
        if not isinstance(png, bytes):
            raise ModelEvaluationError("executor did not return PNG bytes")
        tech = verify_png(png, expected_width=self.spec["dimensions"]["width"], expected_height=self.spec["dimensions"]["height"])
        if (rendered.get("technical") or {}).get("near_solid_warning"):
            raise ModelEvaluationError("technical precheck rejected a near-solid generated image")
        task_dir = self.output_dir / "images" / _safe_name(task.candidate_id) / _safe_name(task.variant_id)
        provenance_dir = self.output_dir / "provenance"
        image_name = f"{_safe_name(task.case_id)}-{task.seed}.png"
        provenance_name = f"{_safe_name(task.candidate_id)}-{_safe_name(task.variant_id)}-{_safe_name(task.case_id)}-{task.seed}.json"
        image_path = task_dir / image_name
        provenance_path = provenance_dir / provenance_name
        provenance = {
            "schema": "hanclassstudio.phase2c2_model_evaluation_provenance.v1",
            "request": task.request,
            "plan": task.plan,
            "identity": self.identity,
            "technical": {**tech, **(rendered.get("technical") or {})},
            "source_trace": task.request["source_trace"],
            "generated_at": utc_now(),
        }
        provenance_bytes = canonical(provenance) + b"\n"
        _atomic_write(image_path, png)
        _atomic_write(provenance_path, provenance_bytes)
        artifact_seed = f"{task.key}:{tech['sha256']}".encode()
        artifact_id = f"img-{sha256_bytes(artifact_seed)[:24]}"
        relative_image = image_path.relative_to(self.output_dir).as_posix()
        relative_provenance = provenance_path.relative_to(self.output_dir).as_posix()
        result = {
            "task": task.key,
            "request_sha256": task.plan["request_sha256"],
            "execution_plan_sha256": task.plan["execution_plan_sha256"],
            "artifact_id": artifact_id,
            "asset_id": task.request["asset_id"],
            "image_path": relative_image,
            "provenance_path": relative_provenance,
            "sha256": tech["sha256"],
            "size_bytes": tech["size_bytes"],
            "width": tech["width"],
            "height": tech["height"],
            "provenance_sha256": sha256_bytes(provenance_bytes),
            "identity_sha256": sha256_json(self.identity),
            "technical": provenance["technical"],
            "review_status": "pending_review",
            "failure_tags": [],
        }
        self._write_asset_manifest(result, task, provenance)
        return result

    def _write_asset_manifest(self, result: dict[str, Any], task: EvaluationTask, provenance: dict[str, Any]) -> None:
        manifest_path = self.output_dir / "asset_manifest.json"
        manifest = read_json(manifest_path) if manifest_path.exists() else {
            "schema": "hanclassstudio.asset_manifest.v1",
            "images": [],
        }
        images = [item for item in manifest.get("images", []) if item.get("id") != result["asset_id"]]
        images.append({
            "id": result["asset_id"],
            "kind": "image",
            "path": result["image_path"],
            "placeholder": False,
            "mime_type": "image/png",
            "content_hash": result["sha256"],
            "review_state": "pending_review",
            "request_fingerprint": result["request_sha256"],
            "generation": {
                "provider": "hcs.phase2c2.diffusers-evaluation",
                "model": task.candidate_id,
                "local_path": result["image_path"],
                "mime_type": "image/png",
                "width": result["width"],
                "height": result["height"],
                "prompt": task.plan["positive_prompt"],
                "style_profile": task.plan["prompt_profile_id"],
                "seed": task.seed,
                "content_hash": result["sha256"],
                "source_trace": task.request["source_trace"],
            },
            "verified_image_artifact": {
                "schema": "hanclassstudio.phase2c2_verified_image_artifact.v1",
                "artifact_id": result["artifact_id"],
                "asset_id": result["asset_id"],
                "path": result["image_path"],
                "mime_type": "image/png",
                "width": result["width"],
                "height": result["height"],
                "size_bytes": result["size_bytes"],
                "sha256": result["sha256"],
                "provenance_ref": result["provenance_path"],
                "provenance_sha256": result["provenance_sha256"],
                "provenance": provenance,
            },
        })
        manifest["images"] = images
        write_json(manifest_path, manifest)

    def run(self, executor: Callable[[EvaluationTask], dict[str, Any]], *, max_attempts: int = 2, stop_after: int | None = None) -> dict[str, Any]:
        attempted = 0
        self.state["status"] = "running"
        self._save()
        try:
            for task in self.tasks:
                record = self.state["tasks"][task.key]
                if record["status"] == "succeeded" and self._artifact_valid(record):
                    continue
                if record["status"] == "succeeded":
                    record["status"] = "pending"
                    record["result"] = None
                while record["attempts"] < max_attempts:
                    record["attempts"] += 1
                    attempted += 1
                    try:
                        result = self._persist(task, executor(task))
                        record["status"] = "succeeded"
                        record["result"] = result
                        record["failure"] = None
                        self._save()
                        break
                    except Exception as exc:  # noqa: BLE001 - isolate each task failure and continue the batch
                        record["failure"] = {"type": type(exc).__name__, "message": str(exc), "at": utc_now()}
                        record["status"] = "failed"
                        self._save()
                if stop_after is not None and attempted >= stop_after:
                    self.state["status"] = "paused"
                    self._save()
                    return self.state
        except KeyboardInterrupt:
            self.state["status"] = "paused"
            self._save()
            return self.state
        self.state["status"] = "completed" if all(item["status"] == "succeeded" for item in self.state["tasks"].values()) else "completed_with_failures"
        self._save()
        return self.state


def write_review_package(spec: dict[str, Any], state: dict[str, Any], output_dir: Path) -> Path:
    package = output_dir / "review-package"
    images_dir = package / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    records = [record for record in state["tasks"].values() if record.get("status") == "succeeded" and record.get("result")]
    for record in records:
        source = output_dir / record["result"]["image_path"]
        review_name = f"{record['candidate_id']}-{record['variant_id']}-{source.name}"
        target = images_dir / review_name
        if source.is_file():
            shutil.copy2(source, target)
    fields = ["candidate_id", "variant_id", "case_id", "seed", "asset_id", "artifact_id", "review_status", "visual_quality", "prompt_adherence", "object_count_accuracy", "action_accuracy", "spatial_relation_accuracy", "teaching_usability", "anatomy_quality", "needs_regeneration", "failure_tags", "reviewer_notes"]
    pending = []
    for record in records:
        source_name = Path(record["result"]["image_path"]).name
        review_name = f"{record['candidate_id']}-{record['variant_id']}-{source_name}"
        task = record["task"]
        pending.append({
            "schema": REVIEW_SCHEMA,
            "task": task,
            "candidate_id": record["candidate_id"],
            "variant_id": record["variant_id"],
            "case_id": record["case_id"],
            "seed": record["seed"],
            "asset_id": record["result"]["asset_id"],
            "artifact_id": record["result"]["artifact_id"],
            "image_path": f"images/{review_name}",
            "review_status": "pending_review",
            "visual_quality": None,
            "prompt_adherence": None,
            "object_count_accuracy": None,
            "action_accuracy": None,
            "spatial_relation_accuracy": None,
            "teaching_usability": None,
            "anatomy_quality": None,
            "needs_regeneration": None,
            "failure_tags": [],
            "reviewer_notes": "",
        })
    write_json(package / "teacher-reviews.pending.json", {"schema": REVIEW_SCHEMA, "reviews": pending})
    with (package / "teacher-reviews.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for item in pending:
            writer.writerow({field: json.dumps(item[field], ensure_ascii=False) if isinstance(item[field], list) else item[field] for field in fields})
    write_json(package / "experiment-manifest.json", {"schema": SCHEMA, "spec": spec, "results": records})
    grouped: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault((record["case_id"], str(record["seed"]), record["candidate_id"]), []).append(record)
    cards: list[str] = []
    for record in records:
        result = record["result"]
        review_name = f"{record['candidate_id']}-{record['variant_id']}-{Path(result['image_path']).name}"
        cards.append(
            f'<article><h3>{record["candidate_id"]} / {record["variant_id"]} / {record["case_id"]} / seed {record["seed"]}</h3>'
            f'<img src="images/{review_name}" loading="lazy" alt="pending teacher review" />'
            f'<p>artifact {result["artifact_id"]} · technical {result["technical"].get("width")}×{result["technical"].get("height")}</p></article>'
        )
    html = "<!doctype html><meta charset='utf-8'><title>Phase 2C.2 model evaluation</title><style>body{font-family:system-ui;margin:2rem;background:#f7f4ec}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:1rem}article{background:white;padding:1rem;border-radius:12px}img{width:100%;height:auto;border-radius:8px}h3{font-size:1rem}</style><h1>Phase 2C.2 model evaluation</h1><p>Technical checks are separate from teacher review. All review fields are pending.</p><main>" + "".join(cards) + "</main>\n"
    (package / "comparison.html").write_text(html, encoding="utf-8")
    (package / "README.md").write_text("# Phase 2C.2 evaluation review package\n\nOpen `comparison.html`. Technical checks are automatic; teacher fields remain `pending_review`.\n", encoding="utf-8")
    return package


def aggregate_report(spec: dict[str, Any], state: dict[str, Any], output_dir: Path, *, blockers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    records = list(state["tasks"].values())
    report: dict[str, Any] = {
        "schema": "hanclassstudio.phase2c2_model_evaluation_report.v1",
        "experiment_id": spec["experiment_id"],
        "spec_sha256": state["spec_sha256"],
        "identity": state["identity"],
        "run_status": state["status"],
        "total": len(records),
        "succeeded": sum(item["status"] == "succeeded" for item in records),
        "failed": sum(item["status"] == "failed" for item in records),
        "pending": sum(item["status"] not in {"succeeded", "failed"} for item in records),
        "teacher_review": {"pending": sum(item["status"] == "succeeded" for item in records), "reviewed": 0, "automatic_scores": False, "conclusion": None},
        "blockers": blockers or [],
        "candidate_results": {},
        "limitations": ["No teacher scores are inferred from technical or visual checks."],
    }
    for candidate in spec["candidates"]:
        cid = candidate["id"]
        if candidate.get("run_enabled", False):
            subset = [item for item in records if item["candidate_id"] == cid]
            report["candidate_results"][cid] = {"total": len(subset), "succeeded": sum(item["status"] == "succeeded" for item in subset), "failed": sum(item["status"] == "failed" for item in subset), "variants": {}}
            for variant in spec["variants"]:
                v = [item for item in subset if item["variant_id"] == variant["id"]]
                successful = [item for item in v if item.get("status") == "succeeded" and item.get("result")]
                technical = [item["result"].get("technical", {}) for item in successful]
                durations = [item.get("duration_seconds") for item in technical if item.get("duration_seconds") is not None]
                driver_allocations = [item.get("mps_after", {}).get("driver_allocated_bytes") for item in technical if item.get("mps_after", {}).get("driver_allocated_bytes") is not None]
                rss_after = [item.get("rss_after_bytes") for item in technical if item.get("rss_after_bytes") is not None]
                report["candidate_results"][cid]["variants"][variant["id"]] = {
                    "total": len(v),
                    "succeeded": sum(item["status"] == "succeeded" for item in v),
                    "failed": sum(item["status"] == "failed" for item in v),
                    "mean_duration_seconds": (sum(durations) / len(durations) if durations else None),
                    "duration_min_seconds": min(durations) if durations else None,
                    "duration_max_seconds": max(durations) if durations else None,
                    "max_mps_driver_allocated_bytes": max(driver_allocations) if driver_allocations else None,
                    "max_rss_after_bytes": max(rss_after) if rss_after else None,
                    "near_solid_warnings": sum(bool(item.get("near_solid_warning")) for item in technical),
                    "technical_success_rate": (len(successful) / len(v) if v else None),
                }
    write_json(output_dir / "model-evaluation-report.json", report)
    return report
