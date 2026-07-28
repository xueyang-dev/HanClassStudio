"""Controlled teaching-image generation over the one fixed ComfyUI package."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import secrets
import stat
import threading
import time
import urllib.parse
import uuid
import zlib
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .comfyui_compatibility import (
    LocalImageCompatibilityError,
    machine_compatibility_snapshot,
    require_machine_compatibility,
)
from .comfyui_model import (
    MODEL_MANIFEST_SHA256,
    WORKFLOW_PACK_SHA256,
    ComfyUIModelError,
    ComfyUIWorkflowPack,
    ModelInstallationRecord,
    load_workflow_pack,
    model_generation_guard,
    model_installation_identity,
    model_snapshot,
    validate_model_installation,
)
from .comfyui_runtime import (
    ComfyUIRuntimeError,
    check_runtime_health,
    runtime_installation_identity,
    runtime_snapshot,
)
from .models import (
    AssetCandidate,
    AssetFile,
    AssetManifest,
    GeneratedImage,
    TeachingImageProvenance,
    VerifiedImageArtifact,
)

_CHECKPOINT_NAME = "hcs-sd-v1-5-pruned-emaonly-fp16.safetensors"
_REQUIRED_CORE_NODES = frozenset(
    {
        "CheckpointLoaderSimple",
        "CLIPTextEncode",
        "EmptyLatentImage",
        "KSampler",
        "VAEDecode",
        "SaveImage",
    }
)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_GENERATION_TIMEOUT_SECONDS = 15 * 60
_HISTORY_RESPONSE_LIMIT = 8 * 1024 * 1024
_OBJECT_INFO_LIMIT = 24 * 1024 * 1024
_ASSET_MANIFEST_LIMIT = 16 * 1024 * 1024
_CAPABILITY_CACHE_LOCK = threading.RLock()
_CAPABILITY_CACHE: dict[str, GenerationCapabilitySnapshot] = {}
MACHINE_COMPATIBILITY_SNAPSHOT = machine_compatibility_snapshot
COMPATIBILITY_GUARD = require_machine_compatibility


class TeachingImageError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class TeachingImageRequest(_StrictModel):
    """Teacher intent accepted by the controlled image endpoint."""

    schema_: Literal["hanclassstudio.teaching_image_request.v1"] = Field(
        default="hanclassstudio.teaching_image_request.v1", alias="schema"
    )
    asset_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    purpose: Literal["classroom_scene", "vocabulary_image", "teaching_illustration"]
    subject: str = Field(min_length=1, max_length=240)
    action: str = Field(min_length=1, max_length=240)
    environment: str = Field(min_length=1, max_length=240)
    aspect_ratio: Literal["1:1", "4:3", "16:9"] = "4:3"
    seed: int = Field(default=1, ge=0, le=2**63 - 1)
    source_trace: list[str] = Field(min_length=1, max_length=20)

    @field_validator("subject", "action", "environment")
    @classmethod
    def _bounded_single_line_intent(cls, value: str) -> str:
        if any(ord(character) < 32 for character in value):
            raise ValueError("teaching image intent must be plain single-line text")
        normalized = " ".join(value.strip().split())
        if (
            not normalized
            or "<lora:" in normalized.lower()
            or "<embedding:" in normalized.lower()
        ):
            raise ValueError("teaching image intent must be plain single-line text")
        return normalized

    @field_validator("source_trace")
    @classmethod
    def _bounded_source_trace(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            clean = item.strip()
            if (
                not clean
                or len(clean) > 300
                or "\n" in clean
                or "\r" in clean
                or any(ord(character) < 32 for character in clean)
            ):
                raise ValueError("source_trace entries must be bounded single-line references")
            normalized.append(clean)
        return normalized


class CompiledTeachingImagePlan(_StrictModel):
    """Internal fixed plan. It deliberately contains no caller-supplied graph."""

    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_version: str
    runtime_source_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    runtime_installation_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_process_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_port: int = Field(ge=1024, le=65535)
    model_package_id: str
    model_version: str
    model_installation_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    workflow_pack_id: str
    workflow_version: str
    width: int
    height: int
    seed: int
    positive_prompt: str
    negative_prompt: str
    steps: int
    cfg: float
    sampler_name: str
    scheduler: str
    denoise: float
    output_prefix: str
    source_trace: list[str]


class GenerationCapabilitySnapshot(_StrictModel):
    schema_: Literal["hanclassstudio.local_image_generation_capability.v2"] = Field(
        default="hanclassstudio.local_image_generation_capability.v2", alias="schema"
    )
    runtime_installed: bool
    runtime_ready: bool
    model_compatible: bool
    model_installed: bool
    model_ready: bool
    workflow_ready: bool
    generation_ready: bool
    compatibility_contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    checked_at: str
    technical_error: dict[str, str] | None = None


class VerifiedPng(_StrictModel):
    width: int
    height: int
    size_bytes: int
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256_payload(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _http_json(
    port: int,
    method: Literal["GET", "POST"],
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    maximum_bytes: int,
    timeout: float,
) -> Any:
    if not 1024 <= port <= 65535 or not path.startswith("/"):
        raise TeachingImageError("runtime_identity_mismatch", "Managed Runtime endpoint is invalid")
    body = _canonical(payload) if payload is not None else None
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise TeachingImageError(
                "generation_failed", "The managed ComfyUI API rejected the fixed image request"
            )
        declared = response.headers.get("Content-Length")
        if declared and int(declared) > maximum_bytes:
            raise TeachingImageError("generation_failed", "ComfyUI response exceeded its fixed limit")
        encoded = response.read(maximum_bytes + 1)
        if len(encoded) > maximum_bytes:
            raise TeachingImageError("generation_failed", "ComfyUI response exceeded its fixed limit")
        decoded = json.loads(encoded)
        return decoded
    except TeachingImageError:
        raise
    except (OSError, TimeoutError, http.client.HTTPException, ValueError, json.JSONDecodeError) as exc:
        raise TeachingImageError(
            "generation_failed", "The managed ComfyUI API could not be read safely"
        ) from exc
    finally:
        connection.close()


def _http_image(port: int, query: str, maximum_bytes: int) -> bytes:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        connection.request("GET", f"/view?{query}", headers={"Accept": "image/png"})
        response = connection.getresponse()
        if response.status != 200:
            raise TeachingImageError("generation_failed", "Generated image could not be retrieved")
        content_type = response.headers.get_content_type()
        if content_type != "image/png":
            raise TeachingImageError("image_format_invalid", "Generated output is not PNG")
        declared = response.headers.get("Content-Length")
        if declared and int(declared) > maximum_bytes:
            raise TeachingImageError("image_too_large", "Generated PNG exceeds its fixed limit")
        payload = response.read(maximum_bytes + 1)
        if len(payload) > maximum_bytes:
            raise TeachingImageError("image_too_large", "Generated PNG exceeds its fixed limit")
        return payload
    except TeachingImageError:
        raise
    except (OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
        raise TeachingImageError("generation_failed", "Generated image could not be retrieved") from exc
    finally:
        connection.close()


def _checkpoint_is_available(object_info: Any) -> bool:
    if not isinstance(object_info, dict) or not _REQUIRED_CORE_NODES.issubset(object_info):
        return False
    try:
        choices = object_info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    except (KeyError, IndexError, TypeError):
        return False
    return (
        isinstance(choices, list)
        and choices.count(_CHECKPOINT_NAME) == 1
        and all(isinstance(value, str) for value in choices)
    )


def _capability_fingerprint(runtime: Any, model: Any, compatibility: Any) -> str:
    return _sha256_payload(
        {
            "runtime_version": runtime.version,
            "runtime_source_commit": runtime.source_commit,
            "runtime_port": runtime.actual_port,
            "runtime_process_identity": runtime.process_identity,
            "runtime_ready": runtime.runtime_ready,
            "model_package_id": model.package_id,
            "model_version": model.version,
            "model_sha256": model.model_sha256,
            "model_checked_at": model.checked_at,
            "model_ready": model.model_ready,
            "workflow_pack_id": model.workflow_pack_id,
            "workflow_version": model.workflow_version,
            "workflow_sha256": WORKFLOW_PACK_SHA256,
            "model_compatible": compatibility.model_compatible,
            "compatibility_status": compatibility.status,
            "compatibility_contract_sha256": compatibility.contract_sha256,
        }
    )


def generation_capability_snapshot(*, deep: bool = False) -> GenerationCapabilitySnapshot:
    compatibility = MACHINE_COMPATIBILITY_SNAPSHOT(force_refresh=deep)
    runtime = runtime_snapshot()
    model = model_snapshot(deep=deep)
    workflow_ready = model.workflow_ready
    error = model.technical_error
    runtime_ready = runtime.runtime_ready
    if not compatibility.model_compatible:
        blocking = next(
            (reason for reason in compatibility.reasons if reason.blocking),
            None,
        )
        error = {
            "code": (
                "machine_compatibility_unknown"
                if compatibility.status == "unknown"
                else "machine_incompatible"
            ),
            "message": (
                blocking.message
                if blocking is not None
                else "The machine is not compatible with local image generation"
            ),
        }
    fingerprint = (
        _capability_fingerprint(runtime, model, compatibility)
        if compatibility.model_compatible
        and (deep or (runtime_ready and model.model_ready and workflow_ready))
        else ""
    )
    if (
        not deep
        and compatibility.model_compatible
        and runtime_ready
        and model.model_ready
        and workflow_ready
        and error is None
    ):
        with _CAPABILITY_CACHE_LOCK:
            cached = _CAPABILITY_CACHE.get(fingerprint)
        if cached is not None:
            return cached
    if deep and compatibility.model_compatible:
        try:
            health = check_runtime_health()
            runtime_ready = health.healthy and health.identity_verified and health.custom_nodes_pristine
            if not runtime_ready or health.port is None:
                raise TeachingImageError(
                    health.error["code"] if health.error else "runtime_not_ready",
                    health.error["message"] if health.error else "The fixed Runtime is not ready",
                )
            validate_model_installation(deep=True)
            workflow = load_workflow_pack()
            object_info = _http_json(
                health.port,
                "GET",
                "/object_info",
                maximum_bytes=_OBJECT_INFO_LIMIT,
                timeout=10,
            )
            if not _checkpoint_is_available(object_info):
                raise TeachingImageError(
                    "workflow_not_ready",
                    "The fixed core nodes or managed checkpoint are unavailable",
                )
            workflow_ready = workflow.pack_id == model.workflow_pack_id
            error = None
        except (TeachingImageError, ComfyUIModelError, ComfyUIRuntimeError) as exc:
            runtime_ready = runtime_ready and getattr(exc, "code", "") not in {
                "runtime_identity_mismatch",
                "runtime_modified",
                "runtime_not_ready",
                "runtime_not_running",
            }
            workflow_ready = False
            error = {"code": exc.code, "message": exc.message}
    ready = (
        deep
        and compatibility.model_compatible
        and runtime_ready
        and model.model_ready
        and workflow_ready
        and error is None
    )
    snapshot = GenerationCapabilitySnapshot(
        runtime_installed=runtime.installed,
        runtime_ready=runtime_ready,
        model_compatible=compatibility.model_compatible,
        model_installed=model.installed,
        model_ready=model.model_ready,
        workflow_ready=workflow_ready,
        generation_ready=ready,
        compatibility_contract_sha256=compatibility.contract_sha256,
        checked_at=_iso(),
        technical_error=error,
    )
    if deep:
        with _CAPABILITY_CACHE_LOCK:
            _CAPABILITY_CACHE.clear()
            _CAPABILITY_CACHE[fingerprint] = snapshot
    return snapshot


def _require_generation_context() -> tuple[int, ModelInstallationRecord, ComfyUIWorkflowPack]:
    capability = generation_capability_snapshot(deep=True)
    if not capability.generation_ready:
        error = capability.technical_error or {
            "code": "generation_not_ready",
            "message": "Runtime, model, and workflow are not jointly ready",
        }
        raise TeachingImageError(error["code"], error["message"])
    current_runtime = runtime_snapshot(recover=False)
    if not current_runtime.runtime_ready or current_runtime.actual_port is None:
        raise TeachingImageError("runtime_not_ready", "The managed Runtime is not ready")
    return (
        current_runtime.actual_port,
        validate_model_installation(deep=False),
        load_workflow_pack(),
    )


def compile_teaching_image_request(
    request: TeachingImageRequest,
    *,
    model_record: ModelInstallationRecord,
    workflow: ComfyUIWorkflowPack,
) -> CompiledTeachingImagePlan:
    runtime = runtime_snapshot(recover=False)
    if (
        not runtime.runtime_ready
        or runtime.actual_port is None
        or runtime.process_identity is None
        or runtime.version != workflow.runtime.version
        or runtime.source_commit != workflow.runtime.source_commit
        or model_record.package_id != workflow.model_package_id
        or model_record.workflow_pack_sha256 != WORKFLOW_PACK_SHA256
    ):
        raise TeachingImageError(
            "generation_identity_mismatch",
            "Runtime, model, and workflow identities do not match the fixed package",
        )
    purpose = {
        "classroom_scene": "classroom situation scene",
        "vocabulary_image": "clear vocabulary concept image",
        "teaching_illustration": "teaching courseware illustration",
    }[request.purpose]
    profile = workflow.prompt_profile
    positive = (
        f"{profile.positive_prefix}, {purpose}, subject: {request.subject}, "
        f"action: {request.action}, environment: {request.environment}, "
        f"{profile.positive_suffix}"
    )
    request_payload = request.model_dump(mode="json", by_alias=True)
    request_sha = _sha256_payload(request_payload)
    width, height = workflow.dimensions[request.aspect_ratio]
    unsigned = {
        "request_sha256": request_sha,
        "runtime_version": runtime.version,
        "runtime_source_commit": runtime.source_commit,
        "runtime_installation_identity": runtime_installation_identity(),
        "runtime_process_identity": runtime.process_identity,
        "runtime_port": runtime.actual_port,
        "model_package_id": model_record.package_id,
        "model_version": model_record.version,
        "model_installation_identity": model_installation_identity(model_record),
        "model_sha256": model_record.model_sha256,
        "workflow_pack_id": workflow.pack_id,
        "workflow_version": workflow.version,
        "width": width,
        "height": height,
        "seed": request.seed,
        "positive_prompt": positive,
        "negative_prompt": profile.negative,
        "steps": workflow.sampling.steps,
        "cfg": workflow.sampling.cfg,
        "sampler_name": workflow.sampling.sampler_name,
        "scheduler": workflow.sampling.scheduler,
        "denoise": workflow.sampling.denoise,
        # SaveImage participates in ComfyUI's cross-prompt cache. A controlled
        # per-execution prefix forces this output node to publish a fresh file.
        "output_prefix": f"hcs_{request_sha[:20]}_{uuid.uuid4().hex[:12]}",
        "source_trace": request.source_trace,
    }
    return CompiledTeachingImagePlan(
        **unsigned,
        execution_plan_sha256=_sha256_payload(unsigned),
    )


def _fixed_graph(plan: CompiledTeachingImagePlan) -> dict[str, Any]:
    """Build the sole allowed graph. Never accept a graph from the caller."""
    return {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": _CHECKPOINT_NAME},
        },
        "2": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": plan.positive_prompt, "clip": ["1", 1]},
        },
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": plan.negative_prompt, "clip": ["1", 1]},
        },
        "4": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": plan.width, "height": plan.height, "batch_size": 1},
        },
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "seed": plan.seed,
                "steps": plan.steps,
                "cfg": plan.cfg,
                "sampler_name": plan.sampler_name,
                "scheduler": plan.scheduler,
                "denoise": plan.denoise,
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
            },
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": plan.output_prefix, "images": ["6", 0]},
        },
    }


def _execute_fixed_plan(
    plan: CompiledTeachingImagePlan,
    port: int,
    maximum_bytes: int,
) -> tuple[bytes, str]:
    if port != plan.runtime_port:
        raise TeachingImageError(
            "runtime_identity_mismatch", "Managed Runtime endpoint changed before execution"
        )
    prompt_id = str(uuid.uuid4())
    client_id = uuid.uuid4().hex
    graph = _fixed_graph(plan)
    queued = _http_json(
        port,
        "POST",
        "/prompt",
        payload={
            "prompt": graph,
            "client_id": client_id,
            "prompt_id": prompt_id,
        },
        maximum_bytes=2 * 1024 * 1024,
        timeout=15,
    )
    if (
        not isinstance(queued, dict)
        or queued.get("prompt_id") != prompt_id
        or queued.get("node_errors") not in ({}, None)
    ):
        raise TeachingImageError("generation_failed", "ComfyUI returned an invalid queue receipt")
    try:
        deadline = time.monotonic() + _GENERATION_TIMEOUT_SECONDS
        result: Any = None
        while time.monotonic() < deadline:
            history = _http_json(
                port,
                "GET",
                f"/history/{urllib.parse.quote(prompt_id, safe='')}",
                maximum_bytes=_HISTORY_RESPONSE_LIMIT,
                timeout=15,
            )
            if isinstance(history, dict) and prompt_id in history:
                result = history[prompt_id]
                break
            time.sleep(0.25)
        if not isinstance(result, dict):
            raise TeachingImageError(
                "generation_timeout", "Fixed teaching image generation timed out"
            )
        status = result.get("status")
        history_prompt = result.get("prompt")
        if (
            not isinstance(status, dict)
            or status.get("status_str") != "success"
            or status.get("completed") is not True
            or not isinstance(history_prompt, list)
            or len(history_prompt) != 5
            or history_prompt[1] != prompt_id
            or history_prompt[2] != graph
            or not isinstance(history_prompt[3], dict)
            or history_prompt[3].get("client_id") != client_id
            or not isinstance(history_prompt[4], list)
            or history_prompt[4] != ["7"]
        ):
            raise TeachingImageError(
                "generation_failed", "ComfyUI history did not match the submitted fixed job"
            )
        outputs = result.get("outputs")
        if not isinstance(outputs, dict) or set(outputs) != {"7"}:
            raise TeachingImageError(
                "generation_failed", "ComfyUI returned unexpected workflow outputs"
            )
        images = outputs["7"].get("images") if isinstance(outputs["7"], dict) else None
        if (
            not isinstance(images, list)
            or len(images) != 1
            or not isinstance(images[0], dict)
        ):
            raise TeachingImageError(
                "generation_failed", "ComfyUI did not return exactly one image"
            )
        image = images[0]
        filename = image.get("filename")
        subfolder = image.get("subfolder")
        output_type = image.get("type")
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or not filename.startswith(f"{plan.output_prefix}_")
            or not filename.endswith(".png")
            or subfolder not in {"", None}
            or output_type != "output"
        ):
            raise TeachingImageError(
                "generation_failed", "ComfyUI output identity escaped the fixed workflow"
            )
        query = urllib.parse.urlencode(
            {"filename": filename, "subfolder": "", "type": "output"}
        )
        return _http_image(port, query, maximum_bytes), prompt_id
    except TeachingImageError:
        _cancel_job_if_still_owned(plan, prompt_id)
        raise


def _cancel_job_if_still_owned(
    plan: CompiledTeachingImagePlan,
    prompt_id: str,
) -> None:
    """Best-effort targeted cancellation without touching a replacement Runtime."""
    try:
        runtime = runtime_snapshot(recover=False)
        if (
            not runtime.runtime_ready
            or runtime.actual_port != plan.runtime_port
            or runtime.process_identity != plan.runtime_process_identity
        ):
            return
        _http_json(
            plan.runtime_port,
            "POST",
            f"/api/jobs/{urllib.parse.quote(prompt_id, safe='')}/cancel",
            maximum_bytes=64 * 1024,
            timeout=5,
        )
    except (TeachingImageError, ComfyUIRuntimeError):
        return


IMAGE_EXECUTOR: Callable[
    [CompiledTeachingImagePlan, int, int], tuple[bytes, str]
] = _execute_fixed_plan


def verify_png(
    payload: bytes,
    *,
    expected_width: int,
    expected_height: int,
    maximum_bytes: int,
) -> VerifiedPng:
    if not 0 < len(payload) <= maximum_bytes or not payload.startswith(_PNG_SIGNATURE):
        raise TeachingImageError("image_format_invalid", "Generated output is not a bounded PNG")
    offset = len(_PNG_SIGNATURE)
    width = height = 0
    seen_ihdr = seen_idat = seen_iend = False
    while offset < len(payload):
        if len(payload) - offset < 12:
            raise TeachingImageError("image_format_invalid", "PNG chunk is truncated")
        length = int.from_bytes(payload[offset : offset + 4], "big")
        chunk_type = payload[offset + 4 : offset + 8]
        offset += 8
        if length > maximum_bytes or offset + length + 4 > len(payload):
            raise TeachingImageError("image_format_invalid", "PNG chunk length is invalid")
        data = payload[offset : offset + length]
        expected_crc = int.from_bytes(payload[offset + length : offset + length + 4], "big")
        if zlib.crc32(chunk_type + data) & 0xFFFFFFFF != expected_crc:
            raise TeachingImageError("image_format_invalid", "PNG chunk checksum is invalid")
        offset += length + 4
        if not seen_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise TeachingImageError("image_format_invalid", "PNG IHDR is invalid")
            width = int.from_bytes(data[0:4], "big")
            height = int.from_bytes(data[4:8], "big")
            bit_depth = data[8]
            color_type = data[9]
            valid_depths = {
                0: {1, 2, 4, 8, 16},
                2: {8, 16},
                3: {1, 2, 4, 8},
                4: {8, 16},
                6: {8, 16},
            }
            if (
                bit_depth not in valid_depths.get(color_type, set())
                or data[10] not in {0}
                or data[11] != 0
                or data[12] not in {0, 1}
            ):
                raise TeachingImageError("image_format_invalid", "PNG coding method is unsupported")
            seen_ihdr = True
        elif chunk_type == b"IHDR":
            raise TeachingImageError("image_format_invalid", "PNG contains duplicate IHDR")
        if chunk_type in {b"tEXt", b"zTXt", b"iTXt"}:
            raise TeachingImageError("image_metadata_rejected", "PNG text metadata is not allowed")
        if chunk_type == b"IDAT":
            seen_idat = True
        if chunk_type == b"IEND":
            if length != 0 or offset != len(payload):
                raise TeachingImageError("image_format_invalid", "PNG IEND is invalid")
            seen_iend = True
            break
    if (
        not seen_ihdr
        or not seen_idat
        or not seen_iend
        or width != expected_width
        or height != expected_height
    ):
        raise TeachingImageError(
            "image_dimensions_invalid", "Generated PNG dimensions or structure changed"
        )
    return VerifiedPng(
        width=width,
        height=height,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def _real_directory(root: Path, relative: tuple[str, ...]) -> Path:
    try:
        info = root.lstat()
    except OSError as exc:
        raise TeachingImageError("project_identity_mismatch", "Project root is unavailable") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise TeachingImageError("project_identity_mismatch", "Project root is not a real directory")
    current = root
    for name in relative:
        current = current / name
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass
        try:
            child = current.lstat()
        except OSError as exc:
            raise TeachingImageError(
                "project_identity_mismatch", "Project asset directory is unavailable"
            ) from exc
        if not stat.S_ISDIR(child.st_mode) or stat.S_ISLNK(child.st_mode):
            raise TeachingImageError(
                "project_identity_mismatch", "Project asset directory is not owned safely"
            )
    return current


def _write_new_file(path: Path, payload: bytes) -> None:
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise TeachingImageError("asset_id_conflict", "A generated asset path already exists")
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path, follow_symlinks=False)
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except OSError as exc:
        raise TeachingImageError("asset_persist_failed", "Verified image could not be persisted") from exc
    finally:
        os.close(fd)
        temporary.unlink(missing_ok=True)


def _write_manifest(path: Path, manifest: AssetManifest) -> None:
    try:
        existing = path.lstat()
        if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
            raise TeachingImageError(
                "project_identity_mismatch", "Asset Manifest identity is unsafe"
            )
    except FileNotFoundError:
        pass
    encoded = json.dumps(
        manifest.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except OSError as exc:
        raise TeachingImageError(
            "manifest_registration_failed", "Verified image could not enter the Asset Manifest"
        ) from exc
    finally:
        os.close(fd)
        temporary.unlink(missing_ok=True)


def _read_project_manifest(project_root: Path) -> AssetManifest:
    manifest_path = (
        _real_directory(project_root, ("assets", "data")) / "asset_manifest.json"
    )
    try:
        fd = os.open(manifest_path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return AssetManifest()
    except OSError as exc:
        raise TeachingImageError(
            "project_identity_mismatch", "Asset Manifest identity is unsafe"
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _ASSET_MANIFEST_LIMIT:
            raise TeachingImageError(
                "manifest_invalid", "Asset Manifest is not a bounded regular file"
            )
        with os.fdopen(fd, "rb", closefd=False) as handle:
            encoded = handle.read(_ASSET_MANIFEST_LIMIT + 1)
        if len(encoded) > _ASSET_MANIFEST_LIMIT:
            raise TeachingImageError(
                "manifest_invalid", "Asset Manifest exceeded its fixed limit"
            )
        return AssetManifest.model_validate_json(encoded)
    except TeachingImageError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise TeachingImageError(
            "manifest_invalid", "Asset Manifest could not be validated"
        ) from exc
    finally:
        os.close(fd)


def _assert_asset_id_available(manifest: AssetManifest, asset_id: str) -> None:
    if any(
        asset.id == asset_id
        for assets in (
            manifest.images,
            manifest.audio,
            manifest.video,
            manifest.fonts,
        )
        for asset in assets
    ):
        raise TeachingImageError(
            "asset_id_conflict", "Asset Manifest already contains this asset id"
        )


def _revalidate_generation_context(plan: CompiledTeachingImagePlan) -> None:
    """Reject output if any approved execution identity changed while it ran."""
    try:
        COMPATIBILITY_GUARD("generate")
        runtime = runtime_snapshot(recover=False)
        current_runtime_identity = runtime_installation_identity()
        model_record = validate_model_installation(deep=False)
        current_model_identity = model_installation_identity(model_record)
        workflow = load_workflow_pack()
    except LocalImageCompatibilityError as exc:
        raise TeachingImageError(exc.code, exc.message) from exc
    except (ComfyUIRuntimeError, ComfyUIModelError) as exc:
        raise TeachingImageError(
            "generation_identity_mismatch",
            "Runtime, model, or workflow identity changed during generation",
        ) from exc
    if (
        not runtime.runtime_ready
        or runtime.actual_port != plan.runtime_port
        or runtime.process_identity != plan.runtime_process_identity
        or runtime.version != plan.runtime_version
        or runtime.source_commit != plan.runtime_source_commit
        or current_runtime_identity != plan.runtime_installation_identity
        or model_record.package_id != plan.model_package_id
        or model_record.version != plan.model_version
        or model_record.model_sha256 != plan.model_sha256
        or current_model_identity != plan.model_installation_identity
        or workflow.pack_id != plan.workflow_pack_id
        or workflow.version != plan.workflow_version
        or workflow.model_package_id != plan.model_package_id
        or workflow.runtime.version != plan.runtime_version
        or workflow.runtime.source_commit != plan.runtime_source_commit
    ):
        raise TeachingImageError(
            "generation_identity_mismatch",
            "Runtime, model, or workflow identity changed during generation",
        )


def generate_teaching_image(
    project_root: Path,
    request: TeachingImageRequest,
    *,
    before_publication: Callable[[], None] | None = None,
) -> VerifiedImageArtifact:
    """Execute, verify, persist, and register exactly one teaching image."""
    with model_generation_guard():
        _assert_asset_id_available(
            _read_project_manifest(project_root), request.asset_id
        )
        port, model_record, workflow = _require_generation_context()
        plan = compile_teaching_image_request(
            request,
            model_record=model_record,
            workflow=workflow,
        )
        payload, prompt_id = IMAGE_EXECUTOR(plan, port, workflow.output.maximum_bytes)
        verified = verify_png(
            payload,
            expected_width=plan.width,
            expected_height=plan.height,
            maximum_bytes=workflow.output.maximum_bytes,
        )
        _revalidate_generation_context(plan)
        if before_publication is not None:
            before_publication()
        manifest = _read_project_manifest(project_root)
        _assert_asset_id_available(manifest, request.asset_id)
        provenance = TeachingImageProvenance(
            runtime_version=plan.runtime_version,
            runtime_source_commit=plan.runtime_source_commit,
            runtime_installation_identity=plan.runtime_installation_identity,
            runtime_process_identity=plan.runtime_process_identity,
            runtime_port=plan.runtime_port,
            model_package_id=plan.model_package_id,
            model_version=plan.model_version,
            model_manifest_sha256=MODEL_MANIFEST_SHA256,
            model_sha256=plan.model_sha256,
            model_installation_identity=plan.model_installation_identity,
            workflow_pack_id=plan.workflow_pack_id,
            workflow_version=plan.workflow_version,
            workflow_pack_sha256=WORKFLOW_PACK_SHA256,
            request_sha256=plan.request_sha256,
            execution_plan_sha256=plan.execution_plan_sha256,
            prompt_profile_id=workflow.prompt_profile.id,
            positive_prompt=plan.positive_prompt,
            negative_prompt=plan.negative_prompt,
            seed=plan.seed,
            steps=plan.steps,
            cfg=plan.cfg,
            sampler_name=plan.sampler_name,
            scheduler=plan.scheduler,
            denoise=plan.denoise,
            output_prefix=plan.output_prefix,
            prompt_id=prompt_id,
            source_trace=plan.source_trace,
        )
        provenance_bytes = _canonical(
            provenance.model_dump(mode="json", by_alias=True)
        )
        provenance_sha = hashlib.sha256(provenance_bytes).hexdigest()
        suffix = verified.sha256[:12]
        image_name = f"{request.asset_id}-{suffix}.png"
        provenance_name = f"{request.asset_id}-{suffix}.provenance.json"
        image_relative = f"assets/images/{image_name}"
        provenance_relative = f"assets/data/image-provenance/{provenance_name}"
        artifact = VerifiedImageArtifact(
            artifact_id=f"img-{hashlib.sha256((verified.sha256 + plan.request_sha256).encode()).hexdigest()[:24]}",
            asset_id=request.asset_id,
            path=image_relative,
            width=verified.width,
            height=verified.height,
            size_bytes=verified.size_bytes,
            sha256=verified.sha256,
            provenance_ref=provenance_relative,
            provenance_sha256=provenance_sha,
            provenance=provenance,
        )
        image_dir = _real_directory(project_root, ("assets", "images"))
        provenance_dir = _real_directory(
            project_root, ("assets", "data", "image-provenance")
        )
        image_path = image_dir / image_name
        provenance_path = provenance_dir / provenance_name
        generated = GeneratedImage(
            provider="hcs.local.comfyui",
            model=plan.model_package_id,
            local_path=image_relative,
            mime_type="image/png",
            width=plan.width,
            height=plan.height,
            prompt=plan.positive_prompt,
            brief_version="teaching_image_request.v1",
            style_profile=workflow.prompt_profile.id,
            style_profile_version=workflow.version,
            seed=plan.seed,
            content_hash=verified.sha256,
            provider_request_id=prompt_id,
            source_trace=plan.source_trace,
        )
        candidate = AssetCandidate(
            id=f"generated-{verified.sha256[:12]}",
            path=image_relative,
            mime_type="image/png",
            content_hash=verified.sha256,
            source="generated",
            generation=generated,
        )
        asset = AssetFile(
            id=request.asset_id,
            kind="image",
            path=image_relative,
            placeholder=False,
            prompt=plan.positive_prompt,
            mime_type="image/png",
            content_hash=verified.sha256,
            generation=generated,
            review_state="pending_review",
            selected_candidate_id=candidate.id,
            candidates=[candidate],
            request_fingerprint=plan.request_sha256,
            verified_image_artifact=artifact,
        )
        wrote: list[Path] = []
        manifest.images.append(asset)
        try:
            if before_publication is not None:
                before_publication()
            _revalidate_generation_context(plan)
            _write_new_file(image_path, payload)
            wrote.append(image_path)
            _write_new_file(provenance_path, provenance_bytes)
            wrote.append(provenance_path)
            if before_publication is not None:
                before_publication()
            _revalidate_generation_context(plan)
            manifest_path = _real_directory(project_root, ("assets", "data")) / "asset_manifest.json"
            _write_manifest(manifest_path, manifest)
        except Exception:
            manifest.images.pop()
            for path in reversed(wrote):
                path.unlink(missing_ok=True)
            raise
        return artifact
