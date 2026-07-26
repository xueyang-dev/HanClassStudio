"""Fixed Stable Diffusion model package and fixed ComfyUI workflow lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import storage
from .comfyui_runtime import (
    ComfyUIRuntimeError,
    RuntimeDirectoryIdentity,
    _atomic_json,
    _download_exact_artifact,
    runtime_snapshot,
)


MODEL_MANIFEST_SHA256 = "b86be7b3fc04afc839913e1d7a20aba19d4a0de401beeb08e970c829ef40c658"
WORKFLOW_PACK_SHA256 = "e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e"
MODEL_PACKAGE_ID = "hcs.sd15-teaching-illustration-fp16"
WORKFLOW_PACK_ID = "hcs.teaching-illustration-sd15-core"
MODEL_STATE_FILE = "comfyui_model_state.json"
MODEL_INSTALLATION_FILE = "comfyui_model_installation.json"
MODEL_JOURNAL_FILE = "comfyui_model_journal.json"
MODEL_DOWNLOAD_TIMEOUT_SECONDS = 30 * 60
MODEL_CONFIRMATION_TTL_SECONDS = 5 * 60

ModelStatus = Literal["not_installed", "installing", "model_ready", "repair_required", "failed"]
ModelOperation = Literal["install", "repair", "uninstall"]
ModelJournalPhase = Literal[
    "prepared",
    "downloading",
    "verified",
    "publish_prepared",
    "model_published",
    "state_committed",
    "uninstalling",
    "completed",
    "rolling_back",
    "rolled_back",
    "failed",
]
ProgressCallback = Callable[[str, int, str, int | None, int | None], None]
CancellationCheck = Callable[[], None]


class ComfyUIModelError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ModelSource(_StrictModel):
    repository_url: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    file_url: str
    file_name: Literal["v1-5-pruned-emaonly-fp16.safetensors"]
    installed_file_name: Literal["hcs-sd-v1-5-pruned-emaonly-fp16.safetensors"]
    size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    xet_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    uploaded_at: str
    allowed_redirect_hosts: list[str] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _fixed_hugging_face_source(self) -> "ModelSource":
        repository = urlparse(self.repository_url)
        artifact = urlparse(self.file_url)
        expected_path = (
            f"/Comfy-Org/stable-diffusion-v1-5-archive/resolve/{self.revision}/{self.file_name}"
        )
        if (
            repository.scheme != "https"
            or repository.netloc != "huggingface.co"
            or repository.path != "/Comfy-Org/stable-diffusion-v1-5-archive"
            or repository.query
            or repository.fragment
            or artifact.scheme != "https"
            or artifact.netloc != "huggingface.co"
            or artifact.path != expected_path
            or artifact.query
            or artifact.fragment
        ):
            raise ValueError("model source must remain the exact commit-pinned Comfy Org artifact")
        approved = {
            "us.aws.cdn.hf.co",
            "cdn-lfs.huggingface.co",
            "cdn-lfs-us-1.huggingface.co",
            "cas-bridge.xethub.hf.co",
        }
        if set(self.allowed_redirect_hosts) - approved:
            raise ValueError("model redirects must remain in the reviewed Hugging Face origins")
        return self


class ModelLicense(_StrictModel):
    spdx: Literal["LicenseRef-CreativeML-OpenRAIL-M"]
    name: Literal["CreativeML Open RAIL-M"]
    source_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    url: str
    text_url: str
    installed_file_name: Literal["CreativeML-OpenRAIL-M.txt"]
    size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    redistribution_review: Literal["approved_with_attribution_notice_and_use_restrictions"]

    @model_validator(mode="after")
    def _fixed_license_source(self) -> "ModelLicense":
        expected_base = (
            "https://huggingface.co/spaces/CompVis/stable-diffusion-license/"
        )
        if self.url != f"{expected_base}blob/{self.source_revision}/license.txt":
            raise ValueError("model license page must remain commit-pinned")
        if self.text_url != f"{expected_base}raw/{self.source_revision}/license.txt":
            raise ValueError("model license text must remain commit-pinned")
        return self


class SafetensorsPolicy(_StrictModel):
    header_size: int = Field(gt=0, le=1024 * 1024)
    tensor_count: int = Field(gt=0, le=10_000)
    allowed_dtypes: list[Literal["F16"]]
    architecture: Literal["stable-diffusion-v1"]
    resolution: Literal["512x512"]
    format: Literal["pt"]


class ModelRuntimeContract(_StrictModel):
    runtime_id: Literal["comfyui"]
    version: Literal["0.28.0"]
    source_commit: Literal["700821e1364eaab0e8f21c538a2131719fec57bf"]
    checkpoint_directory: Literal["checkpoints"]


class ModelPlatform(_StrictModel):
    operating_system: Literal["macos"]
    architecture: Literal["arm64"]
    minimum_os_version: Literal["14.0"]
    support: Literal["experimental"]
    install_enabled: Literal[True]
    minimum_memory_mb: int = Field(ge=16_384)
    minimum_free_disk_bytes: int = Field(ge=5 * 1024**3)


class ComfyUIModelManifest(_StrictModel):
    schema_: Literal["hanclassstudio.comfyui_model_package.v1"] = Field(alias="schema")
    package_id: Literal["hcs.sd15-teaching-illustration-fp16"]
    model_id: Literal["stable-diffusion-v1-5"]
    name: str
    version: Literal["1.5-fp16-emaonly"]
    publisher: str
    source: ModelSource
    license: ModelLicense
    safetensors: SafetensorsPolicy
    runtime: ModelRuntimeContract
    platforms: list[ModelPlatform] = Field(min_length=1, max_length=1)
    capabilities: list[
        Literal["teaching_illustration", "vocabulary_image", "classroom_scene"]
    ] = Field(min_length=3, max_length=3)


class WorkflowRuntimeContract(_StrictModel):
    runtime_id: Literal["comfyui"]
    version: Literal["0.28.0"]
    source_commit: Literal["700821e1364eaab0e8f21c538a2131719fec57bf"]


class WorkflowNode(_StrictModel):
    id: Literal["checkpoint", "positive", "negative", "latent", "sampler", "decode", "save"]
    class_type: Literal[
        "CheckpointLoaderSimple",
        "CLIPTextEncode",
        "EmptyLatentImage",
        "KSampler",
        "VAEDecode",
        "SaveImage",
    ]


class WorkflowSampling(_StrictModel):
    steps: Literal[20]
    cfg: Literal[7.0]
    sampler_name: Literal["euler"]
    scheduler: Literal["normal"]
    denoise: Literal[1.0]
    batch_size: Literal[1]


class WorkflowPromptProfile(_StrictModel):
    id: Literal["soft-flat-educational-v1"]
    positive_prefix: str
    positive_suffix: str
    negative: str


class WorkflowOutput(_StrictModel):
    mime_type: Literal["image/png"]
    maximum_bytes: int = Field(gt=0, le=32 * 1024**2)
    reject_text_metadata: Literal[True]


class ComfyUIWorkflowPack(_StrictModel):
    schema_: Literal["hanclassstudio.comfyui_workflow_pack.v1"] = Field(alias="schema")
    pack_id: Literal["hcs.teaching-illustration-sd15-core"]
    name: str
    version: Literal["1.0.0"]
    runtime: WorkflowRuntimeContract
    model_package_id: Literal["hcs.sd15-teaching-illustration-fp16"]
    capabilities: list[
        Literal["teaching_illustration", "vocabulary_image", "classroom_scene"]
    ] = Field(min_length=3, max_length=3)
    nodes: list[WorkflowNode] = Field(min_length=7, max_length=7)
    sampling: WorkflowSampling
    dimensions: dict[Literal["1:1", "4:3", "16:9"], tuple[int, int]]
    prompt_profile: WorkflowPromptProfile
    output: WorkflowOutput

    @model_validator(mode="after")
    def _fixed_core_graph_contract(self) -> "ComfyUIWorkflowPack":
        expected = [
            ("checkpoint", "CheckpointLoaderSimple"),
            ("positive", "CLIPTextEncode"),
            ("negative", "CLIPTextEncode"),
            ("latent", "EmptyLatentImage"),
            ("sampler", "KSampler"),
            ("decode", "VAEDecode"),
            ("save", "SaveImage"),
        ]
        if [(node.id, node.class_type) for node in self.nodes] != expected:
            raise ValueError("workflow node order and core-node identities are fixed")
        if self.dimensions != {
            "1:1": (512, 512),
            "4:3": (512, 384),
            "16:9": (512, 288),
        }:
            raise ValueError("workflow dimensions are fixed")
        if any(value % 8 for pair in self.dimensions.values() for value in pair):
            raise ValueError("workflow dimensions must be latent-grid aligned")
        return self


class ModelFileIdentity(_StrictModel):
    device: int = Field(ge=0)
    inode: int = Field(gt=0)
    size: int = Field(ge=0)
    mtime_ns: int = Field(ge=0)
    ctime_ns: int = Field(ge=0)


class ModelInstallationRecord(_StrictModel):
    schema_: Literal["hanclassstudio.comfyui_model_installation.v1"] = Field(
        default="hanclassstudio.comfyui_model_installation.v1", alias="schema"
    )
    package_id: Literal["hcs.sd15-teaching-illustration-fp16"] = MODEL_PACKAGE_ID
    version: Literal["1.5-fp16-emaonly"] = "1.5-fp16-emaonly"
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_relative_path: Literal[
        "checkpoints/hcs-sd-v1-5-pruned-emaonly-fp16.safetensors"
    ]
    model_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_size: int = Field(gt=0)
    license_relative_path: Literal["licenses/CreativeML-OpenRAIL-M.txt"]
    license_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    workflow_pack_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_directory_identity: RuntimeDirectoryIdentity
    root_identity: RuntimeDirectoryIdentity
    model_identity: ModelFileIdentity
    license_identity: ModelFileIdentity
    installed_at: str


class ModelStateRecord(_StrictModel):
    schema_: Literal["hanclassstudio.comfyui_model_state.v1"] = Field(
        default="hanclassstudio.comfyui_model_state.v1", alias="schema"
    )
    installed: bool = False
    status: ModelStatus = "not_installed"
    package_id: str | None = None
    version: str | None = None
    installation_identity: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    installed_at: str | None = None
    checked_at: str | None = None
    error: dict[str, str] | None = None


class ModelInstallJournal(_StrictModel):
    schema_: Literal["hanclassstudio.comfyui_model_journal.v1"] = Field(
        default="hanclassstudio.comfyui_model_journal.v1", alias="schema"
    )
    transaction_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    task_id: str
    operation: ModelOperation
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    phase: ModelJournalPhase = "prepared"
    staging_model_relative_path: str
    staging_license_relative_path: str
    backup_model_relative_path: str
    backup_license_relative_path: str
    staged_model_identity: ModelFileIdentity | None = None
    staged_license_identity: ModelFileIdentity | None = None
    previous_installation: dict[str, Any] | None = None
    created_at: str
    updated_at: str
    error_code: str | None = None

    @field_validator(
        "staging_model_relative_path",
        "staging_license_relative_path",
        "backup_model_relative_path",
        "backup_license_relative_path",
    )
    @classmethod
    def _relative_model_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("model journal paths must remain relative")
        return path.as_posix()


class ModelOperationSummary(_StrictModel):
    operation: Literal["repair", "uninstall"]
    package_id: Literal["hcs.sd15-teaching-illustration-fp16"] = MODEL_PACKAGE_ID
    version: Literal["1.5-fp16-emaonly"] = "1.5-fp16-emaonly"
    installation_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    tree_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    replaces_model_files: bool
    preserves_runtime: Literal[True] = True
    preserves_projects: Literal[True] = True
    preserves_other_models: Literal[True] = True


class ModelOperationConfirmation(_StrictModel):
    summary: ModelOperationSummary
    confirmation_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: str


class _ModelConfirmationRecord(_StrictModel):
    token_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary: ModelOperationSummary
    expires_at_epoch: float


class ModelPackageSnapshot(_StrictModel):
    package_id: Literal["hcs.sd15-teaching-illustration-fp16"] = MODEL_PACKAGE_ID
    name: str
    version: str
    status: ModelStatus
    installed: bool
    model_ready: bool
    workflow_pack_id: Literal["hcs.teaching-illustration-sd15-core"] = WORKFLOW_PACK_ID
    workflow_version: str = "1.0.0"
    workflow_ready: bool
    model_size: int
    model_sha256: str
    model_source_revision: str
    model_license: str
    estimated_download_bytes: int
    checked_at: str | None = None
    technical_error: dict[str, str] | None = None


_MODEL_MUTATION_LOCK = threading.RLock()
_CONFIRMATION_LOCK = threading.RLock()
_CONFIRMATIONS: dict[str, _ModelConfirmationRecord] = {}


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def model_manifest_path() -> Path:
    return storage.ROOT_DIR / "providers" / "comfyui" / "model-package-sd15-fp16.v1.json"


def workflow_pack_path() -> Path:
    return (
        storage.ROOT_DIR
        / "providers"
        / "comfyui"
        / "workflows"
        / "teaching-illustration-sd15-core.v1.json"
    )


def _load_json_contract(path: Path, expected_sha256: str, maximum_bytes: int) -> dict[str, Any]:
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ComfyUIModelError("model_manifest_invalid", "A fixed model contract is unavailable") from exc
    if len(payload) > maximum_bytes or hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ComfyUIModelError("model_manifest_invalid", "A fixed model contract identity changed")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ComfyUIModelError("model_manifest_invalid", "A fixed model contract is invalid") from exc
    if not isinstance(value, dict):
        raise ComfyUIModelError("model_manifest_invalid", "A fixed model contract must be an object")
    return value


def load_model_manifest() -> ComfyUIModelManifest:
    try:
        return ComfyUIModelManifest.model_validate(
            _load_json_contract(model_manifest_path(), MODEL_MANIFEST_SHA256, 64 * 1024)
        )
    except ValueError as exc:
        raise ComfyUIModelError("model_manifest_invalid", "The fixed model package is invalid") from exc


def load_workflow_pack() -> ComfyUIWorkflowPack:
    try:
        return ComfyUIWorkflowPack.model_validate(
            _load_json_contract(workflow_pack_path(), WORKFLOW_PACK_SHA256, 64 * 1024)
        )
    except ValueError as exc:
        raise ComfyUIModelError("workflow_pack_invalid", "The fixed workflow pack is invalid") from exc


MODEL_MANIFEST_LOADER: Callable[[], ComfyUIModelManifest] = load_model_manifest
WORKFLOW_PACK_LOADER: Callable[[], ComfyUIWorkflowPack] = load_workflow_pack
RUNTIME_SNAPSHOT = runtime_snapshot
DISK_USAGE = shutil.disk_usage


def _model_root() -> Path:
    return storage.RUNTIME_DIR / "provider-models" / "comfyui"


def _model_path(manifest: ComfyUIModelManifest) -> Path:
    return _model_root() / manifest.runtime.checkpoint_directory / manifest.source.installed_file_name


def _license_path(manifest: ComfyUIModelManifest) -> Path:
    return _model_root() / "licenses" / manifest.license.installed_file_name


def _config_path(name: str) -> Path:
    return storage.CONFIG_DIR / name


def _assert_real_directory(path: Path, *, create: bool = False) -> RuntimeDirectoryIdentity:
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        info = path.lstat()
    except OSError as exc:
        raise ComfyUIModelError("model_identity_mismatch", "A managed model directory is unavailable") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ComfyUIModelError("model_identity_mismatch", "A managed model directory identity changed")
    return RuntimeDirectoryIdentity(device=info.st_dev, inode=info.st_ino)


def _ensure_model_directories(manifest: ComfyUIModelManifest) -> RuntimeDirectoryIdentity:
    _assert_real_directory(storage.RUNTIME_DIR, create=True)
    _assert_real_directory(storage.RUNTIME_DIR / "provider-models", create=True)
    root = _model_root()
    root_identity = _assert_real_directory(root, create=True)
    _assert_real_directory(_model_path(manifest).parent, create=True)
    _assert_real_directory(_license_path(manifest).parent, create=True)
    return root_identity


def _file_identity(path: Path) -> ModelFileIdentity:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ComfyUIModelError("model_identity_mismatch", "A managed model file is unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ComfyUIModelError("model_identity_mismatch", "A managed model file is not a regular file")
    return ModelFileIdentity(
        device=info.st_dev,
        inode=info.st_ino,
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
    )


def _same_file(actual: ModelFileIdentity, expected: ModelFileIdentity) -> bool:
    return actual == expected


def _same_owned_inode(actual: ModelFileIdentity, expected: ModelFileIdentity) -> bool:
    return (actual.device, actual.inode) == (expected.device, expected.inode)


def _sha256_regular_file(
    path: Path,
    *,
    expected_identity: ModelFileIdentity | None = None,
    maximum_bytes: int,
) -> tuple[str, ModelFileIdentity]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ComfyUIModelError("model_identity_mismatch", "A managed model file could not be opened safely") from exc
    digest = hashlib.sha256()
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum_bytes:
            raise ComfyUIModelError("unsafe_model_artifact", "A managed model artifact is invalid")
        identity = ModelFileIdentity(
            device=before.st_dev,
            inode=before.st_ino,
            size=before.st_size,
            mtime_ns=before.st_mtime_ns,
            ctime_ns=before.st_ctime_ns,
        )
        if expected_identity is not None and not _same_file(identity, expected_identity):
            raise ComfyUIModelError("model_identity_mismatch", "A managed model file identity changed")
        total = 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > maximum_bytes:
                raise ComfyUIModelError("unsafe_model_artifact", "A managed model artifact is too large")
            digest.update(chunk)
        after = os.fstat(fd)
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ComfyUIModelError("model_identity_mismatch", "A managed model file changed during validation")
        return digest.hexdigest(), identity
    finally:
        os.close(fd)


_DTYPE_BYTES = {"F16": 2}


def inspect_safetensors(path: Path, manifest: ComfyUIModelManifest) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors artifact could not be opened") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != manifest.source.size:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors artifact size is invalid")
        prefix = os.read(fd, 8)
        if len(prefix) != 8:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors header is truncated")
        header_size = int.from_bytes(prefix, "little", signed=False)
        if header_size != manifest.safetensors.header_size:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors header identity changed")
        header = bytearray()
        while len(header) < header_size:
            chunk = os.read(fd, min(64 * 1024, header_size - len(header)))
            if not chunk:
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors header is truncated")
            header.extend(chunk)
        try:
            decoded = json.loads(header)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors header is invalid JSON") from exc
        if not isinstance(decoded, dict):
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors header must be an object")
        metadata = decoded.pop("__metadata__", None)
        if not isinstance(metadata, dict):
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors metadata is missing")
        required_metadata = {
            "modelspec.architecture": manifest.safetensors.architecture,
            "modelspec.resolution": manifest.safetensors.resolution,
            "modelspec.license": manifest.license.name,
            "format": manifest.safetensors.format,
        }
        if any(metadata.get(key) != value for key, value in required_metadata.items()):
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors model metadata changed")
        if len(decoded) != manifest.safetensors.tensor_count:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor inventory changed")
        data_size = info.st_size - 8 - header_size
        ranges: list[tuple[int, int]] = []
        for name, tensor in decoded.items():
            if (
                not isinstance(name, str)
                or not name
                or len(name) > 512
                or not isinstance(tensor, dict)
                or set(tensor) != {"dtype", "shape", "data_offsets"}
                or tensor.get("dtype") not in manifest.safetensors.allowed_dtypes
            ):
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor metadata is invalid")
            shape = tensor.get("shape")
            offsets = tensor.get("data_offsets")
            if (
                not isinstance(shape, list)
                or any(not isinstance(value, int) or value < 0 for value in shape)
                or not isinstance(offsets, list)
                or len(offsets) != 2
                or any(not isinstance(value, int) for value in offsets)
            ):
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor shape is invalid")
            start, end = offsets
            if start < 0 or end < start or end > data_size:
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor offsets are invalid")
            elements = 1
            for value in shape:
                elements *= value
                if elements > data_size:
                    raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor shape is too large")
            if elements * _DTYPE_BYTES[tensor["dtype"]] != end - start:
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor byte length is invalid")
            ranges.append((start, end))
        ranges.sort()
        cursor = 0
        for start, end in ranges:
            if start != cursor:
                raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors tensor data is not contiguous")
            cursor = end
        if cursor != data_size:
            raise ComfyUIModelError("unsafe_model_artifact", "SafeTensors data length is inconsistent")
    finally:
        os.close(fd)


def _read_json_model(path: Path, model: type[_StrictModel]) -> Any:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ComfyUIModelError("model_state_invalid", "Managed model state could not be read") from exc
    if len(raw) > 256 * 1024:
        raise ComfyUIModelError("model_state_invalid", "Managed model state is too large")
    try:
        return model.model_validate_json(raw)
    except ValueError as exc:
        raise ComfyUIModelError("model_state_invalid", "Managed model state is invalid") from exc


def _read_state() -> ModelStateRecord:
    return _read_json_model(_config_path(MODEL_STATE_FILE), ModelStateRecord) or ModelStateRecord()


def _write_state(state: ModelStateRecord) -> None:
    _atomic_json(_config_path(MODEL_STATE_FILE), state.model_dump(mode="json", by_alias=True))


def _read_installation() -> ModelInstallationRecord | None:
    return _read_json_model(_config_path(MODEL_INSTALLATION_FILE), ModelInstallationRecord)


def _write_installation(record: ModelInstallationRecord) -> None:
    _atomic_json(
        _config_path(MODEL_INSTALLATION_FILE),
        record.model_dump(mode="json", by_alias=True),
    )


def _read_journal() -> ModelInstallJournal | None:
    return _read_json_model(_config_path(MODEL_JOURNAL_FILE), ModelInstallJournal)


def _write_journal(journal: ModelInstallJournal) -> None:
    journal.updated_at = _iso()
    _atomic_json(_config_path(MODEL_JOURNAL_FILE), journal.model_dump(mode="json", by_alias=True))


def _installation_identity(record: ModelInstallationRecord) -> str:
    payload = json.dumps(
        record.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def model_installation_identity(record: ModelInstallationRecord | None = None) -> str:
    """Return the identity of a verified fixed model installation."""
    return _installation_identity(record or validate_model_installation(deep=True))


def _tree_identity(record: ModelInstallationRecord) -> str:
    payload = json.dumps(
        {
            "parent": record.parent_directory_identity.model_dump(mode="json"),
            "root": record.root_identity.model_dump(mode="json"),
            "model": record.model_identity.model_dump(mode="json"),
            "license": record.license_identity.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def _validate_platform(manifest: ComfyUIModelManifest) -> None:
    adapter = manifest.platforms[0]
    machine = platform.machine().lower()
    if platform.system() != "Darwin" or machine not in {"arm64", "aarch64"}:
        raise ComfyUIModelError("unsupported_platform", "The fixed model package supports only macOS Apple Silicon")
    version = tuple(int(part) for part in re.findall(r"\d+", platform.mac_ver()[0])[:2])
    if version < (14, 0):
        raise ComfyUIModelError("unsupported_platform", "The fixed model package requires macOS 14 or newer")
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        memory_mb = pages * page_size // (1024**2)
    except (OSError, ValueError):
        memory_mb = adapter.minimum_memory_mb
    if memory_mb < adapter.minimum_memory_mb:
        raise ComfyUIModelError("insufficient_memory", "The fixed model package requires at least 16 GB memory")


def _assert_runtime_stopped(manifest: ComfyUIModelManifest, *, require_installed: bool) -> None:
    try:
        snapshot = RUNTIME_SNAPSHOT()
    except ComfyUIRuntimeError as exc:
        raise ComfyUIModelError(exc.code, exc.message) from exc
    if require_installed and not snapshot.installed:
        raise ComfyUIModelError("runtime_not_installed", "Install the fixed ComfyUI Runtime first")
    if snapshot.version != manifest.runtime.version or snapshot.source_commit != manifest.runtime.source_commit:
        raise ComfyUIModelError("runtime_identity_mismatch", "The installed Runtime identity is not approved by the model package")
    if snapshot.actual_port is not None or snapshot.status in {"starting", "runtime_ready", "stopping"}:
        raise ComfyUIModelError("runtime_must_be_stopped", "Stop the managed Runtime before changing its fixed model package")


def validate_model_installation(
    manifest: ComfyUIModelManifest | None = None,
    *,
    deep: bool = True,
) -> ModelInstallationRecord:
    manifest = manifest or MODEL_MANIFEST_LOADER()
    workflow = WORKFLOW_PACK_LOADER()
    record = _read_installation()
    if record is None:
        raise ComfyUIModelError("model_not_installed", "The fixed teaching image model is not installed")
    root_identity = _assert_real_directory(_model_root())
    parent_identity = _assert_real_directory(storage.RUNTIME_DIR / "provider-models")
    if (
        root_identity != record.root_identity
        or parent_identity != record.parent_directory_identity
    ):
        raise ComfyUIModelError("model_identity_mismatch", "The managed model root identity changed")
    if (
        record.manifest_sha256 != MODEL_MANIFEST_SHA256
        or record.model_sha256 != manifest.source.sha256
        or record.model_size != manifest.source.size
        or record.license_sha256 != manifest.license.sha256
        or record.workflow_pack_sha256 != WORKFLOW_PACK_SHA256
        or workflow.model_package_id != manifest.package_id
    ):
        raise ComfyUIModelError("model_identity_mismatch", "The model installation record does not match the fixed contracts")
    model_identity = _file_identity(_model_path(manifest))
    license_identity = _file_identity(_license_path(manifest))
    if (
        not _same_file(model_identity, record.model_identity)
        or not _same_file(license_identity, record.license_identity)
        or model_identity.size != manifest.source.size
        or license_identity.size != manifest.license.size
    ):
        raise ComfyUIModelError("model_identity_mismatch", "A managed model package file changed")
    if deep:
        model_sha, _ = _sha256_regular_file(
            _model_path(manifest),
            expected_identity=record.model_identity,
            maximum_bytes=manifest.source.size,
        )
        license_sha, _ = _sha256_regular_file(
            _license_path(manifest),
            expected_identity=record.license_identity,
            maximum_bytes=manifest.license.size,
        )
        if model_sha != manifest.source.sha256 or license_sha != manifest.license.sha256:
            raise ComfyUIModelError("model_checksum_mismatch", "A managed model package checksum changed")
        inspect_safetensors(_model_path(manifest), manifest)
    return record


def _download_model_artifacts(
    model_destination: Path,
    license_destination: Path,
    manifest: ComfyUIModelManifest,
    progress: Callable[[int, int], None],
    cancel: CancellationCheck,
) -> None:
    total = manifest.source.size + manifest.license.size
    _download_exact_artifact(
        model_destination,
        source_url=manifest.source.file_url,
        expected_size=manifest.source.size,
        expected_sha256=manifest.source.sha256,
        allowed_redirect_hosts=frozenset(manifest.source.allowed_redirect_hosts),
        progress=lambda current, _size: progress(current, total),
        cancel=cancel,
        size_error_code="model_size_mismatch",
        checksum_error_code="model_checksum_mismatch",
        max_download_seconds=MODEL_DOWNLOAD_TIMEOUT_SECONDS,
    )
    _download_exact_artifact(
        license_destination,
        source_url=manifest.license.text_url,
        expected_size=manifest.license.size,
        expected_sha256=manifest.license.sha256,
        allowed_redirect_hosts=frozenset(),
        progress=lambda current, _size: progress(manifest.source.size + current, total),
        cancel=cancel,
        size_error_code="license_size_mismatch",
        checksum_error_code="license_checksum_mismatch",
        max_download_seconds=60,
    )


MODEL_DOWNLOADER = _download_model_artifacts


def _journal_path(relative: str) -> Path:
    path = (_model_root() / PurePosixPath(relative)).resolve(strict=False)
    try:
        path.relative_to(_model_root().resolve())
    except ValueError as exc:
        raise ComfyUIModelError("model_identity_mismatch", "A model journal path escaped its root") from exc
    return path


def _unlink_if_owned(path: Path, identity: ModelFileIdentity | None) -> None:
    if identity is None or not path.exists():
        return
    if not _same_owned_inode(_file_identity(path), identity):
        raise ComfyUIModelError("model_identity_mismatch", "Refusing to remove a model file with changed ownership")
    path.unlink()


def _restore_previous(journal: ModelInstallJournal, manifest: ComfyUIModelManifest) -> None:
    previous = (
        ModelInstallationRecord.model_validate(journal.previous_installation)
        if journal.previous_installation
        else None
    )
    model = _model_path(manifest)
    license_file = _license_path(manifest)
    staged_model = journal.staged_model_identity
    staged_license = journal.staged_license_identity
    if model.exists() and staged_model and _same_owned_inode(_file_identity(model), staged_model):
        model.unlink()
    if (
        license_file.exists()
        and staged_license
        and _same_owned_inode(_file_identity(license_file), staged_license)
    ):
        license_file.unlink()
    backup_model = _journal_path(journal.backup_model_relative_path)
    backup_license = _journal_path(journal.backup_license_relative_path)
    if previous:
        if backup_model.exists():
            if not _same_owned_inode(
                _file_identity(backup_model), previous.model_identity
            ):
                raise ComfyUIModelError("model_identity_mismatch", "The retained model backup identity changed")
            os.replace(backup_model, model)
        if backup_license.exists():
            if not _same_owned_inode(
                _file_identity(backup_license), previous.license_identity
            ):
                raise ComfyUIModelError("model_identity_mismatch", "The retained license backup identity changed")
            os.replace(backup_license, license_file)
        previous = previous.model_copy(
            update={
                "model_identity": _file_identity(model),
                "license_identity": _file_identity(license_file),
            }
        )
        _write_installation(previous)
        try:
            validate_model_installation(manifest, deep=True)
            restored_status: ModelStatus = "model_ready"
            restored_error = None
        except ComfyUIModelError as exc:
            restored_status = "repair_required"
            restored_error = {"code": exc.code, "message": exc.message}
        _write_state(
            ModelStateRecord(
                installed=True,
                status=restored_status,
                package_id=previous.package_id,
                version=previous.version,
                installation_identity=_installation_identity(previous),
                installed_at=previous.installed_at,
                checked_at=_iso(),
                error=restored_error,
            )
        )
    else:
        _config_path(MODEL_INSTALLATION_FILE).unlink(missing_ok=True)
        _write_state(ModelStateRecord())


def _cleanup_journal_files(journal: ModelInstallJournal) -> None:
    _unlink_if_owned(_journal_path(journal.staging_model_relative_path), journal.staged_model_identity)
    _unlink_if_owned(_journal_path(journal.staging_license_relative_path), journal.staged_license_identity)
    previous = (
        ModelInstallationRecord.model_validate(journal.previous_installation)
        if journal.previous_installation
        else None
    )
    _unlink_if_owned(
        _journal_path(journal.backup_model_relative_path),
        previous.model_identity if previous else None,
    )
    _unlink_if_owned(
        _journal_path(journal.backup_license_relative_path),
        previous.license_identity if previous else None,
    )


def _capture_staging_identities(journal: ModelInstallJournal) -> None:
    """Bind partial downloads to the journal before an owned rollback removes them."""
    for path, field in (
        (_journal_path(journal.staging_model_relative_path), "staged_model_identity"),
        (_journal_path(journal.staging_license_relative_path), "staged_license_identity"),
    ):
        if getattr(journal, field) is None and path.exists():
            setattr(journal, field, _file_identity(path))


def recover_model_installations() -> list[str]:
    with _MODEL_MUTATION_LOCK:
        journal = _read_journal()
        if journal is None:
            return []
        manifest = MODEL_MANIFEST_LOADER()
        if journal.manifest_sha256 != MODEL_MANIFEST_SHA256:
            raise ComfyUIModelError("model_identity_mismatch", "An interrupted model transaction has an unknown contract")
        if journal.phase == "completed":
            _cleanup_journal_files(journal)
            return ["completed"]
        if journal.operation == "uninstall" and journal.phase == "uninstalling":
            previous = ModelInstallationRecord.model_validate(journal.previous_installation)
            for path, identity in (
                (_model_path(manifest), previous.model_identity),
                (_license_path(manifest), previous.license_identity),
            ):
                if path.exists():
                    _unlink_if_owned(path, identity)
            _config_path(MODEL_INSTALLATION_FILE).unlink(missing_ok=True)
            _write_state(ModelStateRecord())
            journal.phase = "completed"
            _write_journal(journal)
            return ["uninstall_completed"]
        if journal.phase in {"model_published", "state_committed"}:
            try:
                model_identity = _file_identity(_model_path(manifest))
                license_identity = _file_identity(_license_path(manifest))
                if (
                    journal.staged_model_identity is None
                    or journal.staged_license_identity is None
                    or not _same_owned_inode(
                        model_identity, journal.staged_model_identity
                    )
                    or not _same_owned_inode(
                        license_identity, journal.staged_license_identity
                    )
                ):
                    raise ComfyUIModelError("model_identity_mismatch", "Published model identity is incomplete")
                model_sha, _ = _sha256_regular_file(
                    _model_path(manifest),
                    expected_identity=model_identity,
                    maximum_bytes=manifest.source.size,
                )
                license_sha, _ = _sha256_regular_file(
                    _license_path(manifest),
                    expected_identity=license_identity,
                    maximum_bytes=manifest.license.size,
                )
                if model_sha != manifest.source.sha256 or license_sha != manifest.license.sha256:
                    raise ComfyUIModelError("model_checksum_mismatch", "Published model checksum is invalid")
                inspect_safetensors(_model_path(manifest), manifest)
                record = ModelInstallationRecord(
                    manifest_sha256=MODEL_MANIFEST_SHA256,
                    model_relative_path=f"checkpoints/{manifest.source.installed_file_name}",
                    model_sha256=manifest.source.sha256,
                    model_size=manifest.source.size,
                    license_relative_path=f"licenses/{manifest.license.installed_file_name}",
                    license_sha256=manifest.license.sha256,
                    workflow_pack_sha256=WORKFLOW_PACK_SHA256,
                    parent_directory_identity=_assert_real_directory(
                        storage.RUNTIME_DIR / "provider-models"
                    ),
                    root_identity=_assert_real_directory(_model_root()),
                    model_identity=model_identity,
                    license_identity=license_identity,
                    installed_at=journal.created_at,
                )
                _write_installation(record)
                _write_state(
                    ModelStateRecord(
                        installed=True,
                        status="model_ready",
                        package_id=record.package_id,
                        version=record.version,
                        installation_identity=_installation_identity(record),
                        installed_at=record.installed_at,
                        checked_at=_iso(),
                    )
                )
                _cleanup_journal_files(journal)
                journal.phase = "completed"
                _write_journal(journal)
                return ["published_state_committed"]
            except ComfyUIModelError:
                pass
        journal.phase = "rolling_back"
        _write_journal(journal)
        _restore_previous(journal, manifest)
        _cleanup_journal_files(journal)
        journal.phase = "rolled_back"
        _write_journal(journal)
        return ["rolled_back"]


def _default_progress(
    _phase: str,
    _percent: int,
    _message: str,
    _current: int | None,
    _total: int | None,
) -> None:
    return


def _default_cancel() -> None:
    return


def _new_journal(
    task_id: str,
    operation: ModelOperation,
    previous: ModelInstallationRecord | None,
) -> ModelInstallJournal:
    transaction_id = secrets.token_hex(16)
    prefix = f".hcs-{transaction_id}"
    now = _iso()
    return ModelInstallJournal(
        transaction_id=transaction_id,
        task_id=task_id,
        operation=operation,
        manifest_sha256=MODEL_MANIFEST_SHA256,
        staging_model_relative_path=f"{prefix}.model.download",
        staging_license_relative_path=f"{prefix}.license.download",
        backup_model_relative_path=f"{prefix}.model.backup",
        backup_license_relative_path=f"{prefix}.license.backup",
        previous_installation=(
            previous.model_dump(mode="json", by_alias=True) if previous else None
        ),
        created_at=now,
        updated_at=now,
    )


def assert_model_operation_identity(summary: ModelOperationSummary) -> ModelInstallationRecord:
    record = _model_operation_record()
    if (
        _installation_identity(record) != summary.installation_identity
        or _tree_identity(record) != summary.tree_identity
        or record.model_sha256 != summary.model_sha256
    ):
        raise ComfyUIModelError("confirmation_stale", "The managed model identity changed after confirmation")
    return record


def _model_operation_record(
    manifest: ComfyUIModelManifest | None = None,
) -> ModelInstallationRecord:
    """Bind a destructive operation to real files in the unchanged owned root.

    Repair must remain possible after checksum or mtime damage, so this check
    validates the installation contract, root ownership, and current regular
    file identities without claiming that the payload is generation-ready.
    """
    manifest = manifest or MODEL_MANIFEST_LOADER()
    workflow = WORKFLOW_PACK_LOADER()
    record = _read_installation()
    if record is None:
        raise ComfyUIModelError(
            "model_not_installed", "The fixed teaching image model is not installed"
        )
    if (
        _assert_real_directory(_model_root()) != record.root_identity
        or _assert_real_directory(storage.RUNTIME_DIR / "provider-models")
        != record.parent_directory_identity
    ):
        raise ComfyUIModelError(
            "model_identity_mismatch", "The managed model root identity changed"
        )
    if (
        record.manifest_sha256 != MODEL_MANIFEST_SHA256
        or record.model_sha256 != manifest.source.sha256
        or record.license_sha256 != manifest.license.sha256
        or record.workflow_pack_sha256 != WORKFLOW_PACK_SHA256
        or workflow.model_package_id != manifest.package_id
    ):
        raise ComfyUIModelError(
            "model_identity_mismatch",
            "The model installation record does not match the fixed contracts",
        )
    return record.model_copy(
        update={
            "model_identity": _file_identity(_model_path(manifest)),
            "license_identity": _file_identity(_license_path(manifest)),
        }
    )


def prepare_model_operation(
    operation: Literal["repair", "uninstall"],
) -> ModelOperationConfirmation:
    with _MODEL_MUTATION_LOCK:
        manifest = MODEL_MANIFEST_LOADER()
        _assert_runtime_stopped(manifest, require_installed=False)
        record = _model_operation_record(manifest)
        summary = ModelOperationSummary(
            operation=operation,
            installation_identity=_installation_identity(record),
            model_sha256=record.model_sha256,
            tree_identity=_tree_identity(record),
            replaces_model_files=operation == "repair",
        )
        token = secrets.token_hex(32)
        expires = time.time() + MODEL_CONFIRMATION_TTL_SECONDS
        with _CONFIRMATION_LOCK:
            _CONFIRMATIONS[hashlib.sha256(token.encode()).hexdigest()] = _ModelConfirmationRecord(
                token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                summary=summary,
                expires_at_epoch=expires,
            )
        return ModelOperationConfirmation(
            summary=summary,
            confirmation_token=token,
            expires_at=datetime.fromtimestamp(expires, timezone.utc).isoformat(),
        )


def consume_model_operation_confirmation(
    operation: Literal["repair", "uninstall"],
    token: str,
    expected_model_identity: str,
) -> ModelOperationSummary:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with _CONFIRMATION_LOCK:
        record = _CONFIRMATIONS.pop(token_hash, None)
    if record is None or record.token_sha256 != token_hash:
        raise ComfyUIModelError("confirmation_invalid", "The model confirmation token is invalid or already used")
    if record.expires_at_epoch < time.time():
        raise ComfyUIModelError("confirmation_expired", "The model confirmation token expired")
    if (
        record.summary.operation != operation
        or record.summary.installation_identity != expected_model_identity
    ):
        raise ComfyUIModelError("confirmation_invalid", "The model confirmation does not match this operation")
    return record.summary


def run_model_install(
    task_id: str,
    *,
    operation: Literal["install", "repair"] = "install",
    progress: ProgressCallback = _default_progress,
    cancel: CancellationCheck = _default_cancel,
    confirmation: ModelOperationSummary | None = None,
) -> ModelInstallationRecord:
    manifest = MODEL_MANIFEST_LOADER()
    WORKFLOW_PACK_LOADER()
    with _MODEL_MUTATION_LOCK:
        recover_model_installations()
        _validate_platform(manifest)
        _assert_runtime_stopped(manifest, require_installed=True)
        current = _read_installation()
        if operation == "install" and current is not None:
            raise ComfyUIModelError("model_already_installed", "The fixed model is already installed; use repair")
        if operation == "repair":
            if confirmation is None or confirmation.operation != "repair":
                raise ComfyUIModelError("confirmation_invalid", "Model repair requires backend confirmation")
            current = assert_model_operation_identity(confirmation)
        root_identity = _ensure_model_directories(manifest)
        if DISK_USAGE(_model_root()).free < manifest.platforms[0].minimum_free_disk_bytes:
            raise ComfyUIModelError("insufficient_disk", "Not enough free disk for the fixed model package")
        model = _model_path(manifest)
        license_file = _license_path(manifest)
        if current is None and (model.exists() or license_file.exists()):
            raise ComfyUIModelError("model_path_conflict", "The fixed model target is occupied by an unowned file")
        journal = _new_journal(task_id, operation, current)
        _write_journal(journal)
        _write_state(
            ModelStateRecord(
                installed=current is not None,
                status="installing",
                package_id=manifest.package_id,
                version=manifest.version,
                installation_identity=_installation_identity(current) if current else None,
                installed_at=current.installed_at if current else None,
            )
        )
        staging_model = _journal_path(journal.staging_model_relative_path)
        staging_license = _journal_path(journal.staging_license_relative_path)
        backup_model = _journal_path(journal.backup_model_relative_path)
        backup_license = _journal_path(journal.backup_license_relative_path)
        total = manifest.source.size + manifest.license.size
        try:
            cancel()
            progress("preflight", 5, "正在确认固定模型包、许可证和磁盘边界", 0, total)
            journal.phase = "downloading"
            _write_journal(journal)

            def download_progress(current_bytes: int, total_bytes: int) -> None:
                cancel()
                percent = 5 + int(current_bytes * 65 / total_bytes)
                progress("installing_model", percent, "正在下载固定教学图片模型", current_bytes, total_bytes)

            MODEL_DOWNLOADER(
                staging_model,
                staging_license,
                manifest,
                download_progress,
                cancel,
            )
            journal.staged_model_identity = _file_identity(staging_model)
            journal.staged_license_identity = _file_identity(staging_license)
            _write_journal(journal)
            progress("verifying", 75, "正在校验 SafeTensors、许可证和固定身份", total, total)
            inspect_safetensors(staging_model, manifest)
            model_sha, _ = _sha256_regular_file(
                staging_model,
                expected_identity=journal.staged_model_identity,
                maximum_bytes=manifest.source.size,
            )
            license_sha, _ = _sha256_regular_file(
                staging_license,
                expected_identity=journal.staged_license_identity,
                maximum_bytes=manifest.license.size,
            )
            if model_sha != manifest.source.sha256 or license_sha != manifest.license.sha256:
                raise ComfyUIModelError("model_checksum_mismatch", "The fixed model package checksum changed")
            journal.phase = "verified"
            _write_journal(journal)
            cancel()
            progress("installing_workflow", 82, "正在校验固定官方节点工作流", total, total)
            WORKFLOW_PACK_LOADER()
            journal.phase = "publish_prepared"
            _write_journal(journal)
            if current:
                os.replace(model, backup_model)
                os.replace(license_file, backup_license)
                current = current.model_copy(
                    update={
                        "model_identity": _file_identity(backup_model),
                        "license_identity": _file_identity(backup_license),
                    }
                )
                journal.previous_installation = current.model_dump(
                    mode="json", by_alias=True
                )
                _write_journal(journal)
            os.replace(staging_model, model)
            os.replace(staging_license, license_file)
            model.chmod(0o600)
            license_file.chmod(0o600)
            journal.staged_model_identity = _file_identity(model)
            journal.staged_license_identity = _file_identity(license_file)
            journal.phase = "model_published"
            _write_journal(journal)
            record = ModelInstallationRecord(
                manifest_sha256=MODEL_MANIFEST_SHA256,
                model_relative_path=f"checkpoints/{manifest.source.installed_file_name}",
                model_sha256=manifest.source.sha256,
                model_size=manifest.source.size,
                license_relative_path=f"licenses/{manifest.license.installed_file_name}",
                license_sha256=manifest.license.sha256,
                workflow_pack_sha256=WORKFLOW_PACK_SHA256,
                parent_directory_identity=_assert_real_directory(
                    storage.RUNTIME_DIR / "provider-models"
                ),
                root_identity=root_identity,
                model_identity=_file_identity(model),
                license_identity=_file_identity(license_file),
                installed_at=_iso(),
            )
            _write_installation(record)
            _write_state(
                ModelStateRecord(
                    installed=True,
                    status="model_ready",
                    package_id=record.package_id,
                    version=record.version,
                    installation_identity=_installation_identity(record),
                    installed_at=record.installed_at,
                    checked_at=_iso(),
                )
            )
            journal.phase = "state_committed"
            _write_journal(journal)
            _cleanup_journal_files(journal)
            journal.phase = "completed"
            _write_journal(journal)
            progress("completed", 100, "固定教学图片模型和工作流已就绪", total, total)
            return record
        except ComfyUIModelError as exc:
            if journal.phase not in {"state_committed", "completed"}:
                _capture_staging_identities(journal)
                journal.phase = "rolling_back"
                journal.error_code = exc.code
                _write_journal(journal)
                _restore_previous(journal, manifest)
                _cleanup_journal_files(journal)
                journal.phase = "rolled_back"
                _write_journal(journal)
            raise
        except (OSError, ComfyUIRuntimeError) as exc:
            if journal.phase not in {"state_committed", "completed"}:
                _capture_staging_identities(journal)
                journal.phase = "rolling_back"
                journal.error_code = "model_install_failed"
                _write_journal(journal)
                _restore_previous(journal, manifest)
                _cleanup_journal_files(journal)
                journal.phase = "rolled_back"
                _write_journal(journal)
            raise ComfyUIModelError("model_install_failed", "The fixed model package could not be installed safely") from exc


def run_model_uninstall(
    task_id: str,
    *,
    progress: ProgressCallback = _default_progress,
    cancel: CancellationCheck = _default_cancel,
    confirmation: ModelOperationSummary | None = None,
) -> None:
    manifest = MODEL_MANIFEST_LOADER()
    with _MODEL_MUTATION_LOCK:
        recover_model_installations()
        _assert_runtime_stopped(manifest, require_installed=False)
        if confirmation is None or confirmation.operation != "uninstall":
            raise ComfyUIModelError("confirmation_invalid", "Model uninstall requires backend confirmation")
        record = assert_model_operation_identity(confirmation)
        journal = _new_journal(task_id, "uninstall", record)
        journal.phase = "uninstalling"
        _write_journal(journal)
        progress("preflight", 10, "正在复核模型所有权与保留边界", None, None)
        try:
            cancel()
            progress("uninstalling_model", 55, "正在移除 HanClassStudio 管理的固定模型", None, None)
            _unlink_if_owned(_model_path(manifest), record.model_identity)
            _unlink_if_owned(_license_path(manifest), record.license_identity)
            _config_path(MODEL_INSTALLATION_FILE).unlink(missing_ok=True)
            _write_state(ModelStateRecord())
            journal.phase = "completed"
            _write_journal(journal)
            progress("completed", 100, "固定教学图片模型已卸载", None, None)
        except ComfyUIModelError:
            raise
        except OSError as exc:
            journal.phase = "failed"
            journal.error_code = "model_uninstall_failed"
            _write_journal(journal)
            raise ComfyUIModelError("model_uninstall_failed", "The fixed model could not be uninstalled safely") from exc


def model_snapshot(*, recover: bool = True, deep: bool = False) -> ModelPackageSnapshot:
    try:
        manifest = MODEL_MANIFEST_LOADER()
        workflow = WORKFLOW_PACK_LOADER()
    except ComfyUIModelError as exc:
        return ModelPackageSnapshot(
            name="Stable Diffusion v1.5 FP16 教学插图模型",
            version="1.5-fp16-emaonly",
            status="repair_required",
            installed=False,
            model_ready=False,
            workflow_ready=False,
            model_size=2_132_696_762,
            model_sha256="e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916",
            model_source_revision="4fddeb7f9096623f1b77f4708feb96126a08a0cf",
            model_license="CreativeML Open RAIL-M",
            estimated_download_bytes=2_132_711_147,
            technical_error={"code": exc.code, "message": exc.message},
        )
    if recover:
        try:
            recover_model_installations()
        except ComfyUIModelError as exc:
            return ModelPackageSnapshot(
                name=manifest.name,
                version=manifest.version,
                status="repair_required",
                installed=_read_installation() is not None,
                model_ready=False,
                workflow_ready=True,
                model_size=manifest.source.size,
                model_sha256=manifest.source.sha256,
                model_source_revision=manifest.source.revision,
                model_license=manifest.license.name,
                estimated_download_bytes=manifest.source.size + manifest.license.size,
                technical_error={"code": exc.code, "message": exc.message},
            )
    state = _read_state()
    installed = _read_installation() is not None
    try:
        record = validate_model_installation(manifest, deep=deep)
        return ModelPackageSnapshot(
            name=manifest.name,
            version=manifest.version,
            status="model_ready",
            installed=True,
            model_ready=True,
            workflow_ready=workflow.pack_id == WORKFLOW_PACK_ID,
            model_size=manifest.source.size,
            model_sha256=manifest.source.sha256,
            model_source_revision=manifest.source.revision,
            model_license=manifest.license.name,
            estimated_download_bytes=manifest.source.size + manifest.license.size,
            checked_at=state.checked_at or record.installed_at,
        )
    except ComfyUIModelError as exc:
        occupied = _model_path(manifest).exists() or _license_path(manifest).exists()
        status: ModelStatus = "repair_required" if installed or occupied else "not_installed"
        return ModelPackageSnapshot(
            name=manifest.name,
            version=manifest.version,
            status=status,
            installed=installed,
            model_ready=False,
            workflow_ready=True,
            model_size=manifest.source.size,
            model_sha256=manifest.source.sha256,
            model_source_revision=manifest.source.revision,
            model_license=manifest.license.name,
            estimated_download_bytes=manifest.source.size + manifest.license.size,
            checked_at=state.checked_at,
            technical_error=(
                {"code": exc.code, "message": exc.message}
                if status == "repair_required"
                else None
            ),
        )


def model_generation_guard() -> threading.RLock:
    """Share the package mutation lock with one controlled generation."""
    return _MODEL_MUTATION_LOCK
