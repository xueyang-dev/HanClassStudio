"""Backend-authoritative machine gate for the frozen local image capability."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import storage

COMPATIBILITY_CONTRACT_SHA256 = (
    "493723bacabef0edf3b1fef69862c8fb1a9635cbf1729bbfe96cfe4e2a4662b8"
)
CompatibilityStatus = Literal[
    "compatible", "compatible_limited", "incompatible", "unknown"
]
CompatibilityAction = Literal[
    "install_runtime",
    "repair_runtime",
    "start_runtime",
    "install_model",
    "repair_model",
    "generate",
]
CompatibilityReasonCode = Literal[
    "unsupported_os",
    "unsupported_architecture",
    "os_version_too_old",
    "os_version_unknown",
    "mps_unavailable",
    "mps_probe_failed",
    "memory_below_minimum",
    "memory_unknown",
    "disk_below_runtime_minimum",
    "disk_below_install_minimum",
    "disk_unknown",
    "platform_not_real_validated",
    "experimental_support",
    "requirements_contract_unavailable",
    "requirements_contract_identity_mismatch",
    "requirements_identity_mismatch",
]

_UNKNOWN_REASONS = frozenset(
    {
        "os_version_unknown",
        "mps_probe_failed",
        "memory_unknown",
        "disk_unknown",
        "requirements_contract_unavailable",
        "requirements_contract_identity_mismatch",
    }
)
_INCOMPATIBLE_REASONS = frozenset(
    {
        "unsupported_os",
        "unsupported_architecture",
        "os_version_too_old",
        "mps_unavailable",
        "memory_below_minimum",
        "disk_below_runtime_minimum",
        "platform_not_real_validated",
        "requirements_identity_mismatch",
    }
)


class LocalImageCompatibilityError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class FixedRequirements(_StrictModel):
    runtime_package_id: Literal["hcs.comfyui-runtime"]
    runtime_version: Literal["0.28.0"]
    runtime_source_commit: Literal["700821e1364eaab0e8f21c538a2131719fec57bf"]
    runtime_manifest_path: Literal["providers/comfyui/runtime-manifest.v1.json"]
    runtime_manifest_sha256: Literal[
        "e6550ecd7a4b43aa85c7312cb69cc006651ea832e184867e1494699760ac186a"
    ]
    model_package_id: Literal["hcs.sd15-teaching-illustration-fp16"]
    model_version: Literal["1.5-fp16-emaonly"]
    model_manifest_path: Literal["providers/comfyui/model-package-sd15-fp16.v1.json"]
    model_manifest_sha256: Literal[
        "b86be7b3fc04afc839913e1d7a20aba19d4a0de401beeb08e970c829ef40c658"
    ]
    workflow_pack_id: Literal["hcs.teaching-illustration-sd15-core"]
    workflow_version: Literal["1.0.0"]
    workflow_pack_path: Literal[
        "providers/comfyui/workflows/teaching-illustration-sd15-core.v1.json"
    ]
    workflow_pack_sha256: Literal[
        "e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e"
    ]


class RealValidation(_StrictModel):
    validated: bool
    validated_at: str
    hardware: str
    evidence: Literal["docs/comfyui-teaching-image-phase-2c.md"]


class PlatformRequirement(_StrictModel):
    operating_system: Literal["macos"]
    architecture: Literal["arm64"]
    minimum_os_version: Literal["14.0"]
    inference_backend: Literal["mps"]
    minimum_memory_bytes: Literal[17_179_869_184]
    support: Literal["experimental"]
    real_validation: RealValidation


class DiskRequirements(_StrictModel):
    runtime_download_bytes: Literal[673_583_054]
    model_download_bytes: Literal[2_132_711_147]
    temporary_download_peak_bytes: Literal[2_132_711_147]
    full_install_minimum_free_bytes: Literal[10_737_418_240]
    runtime_install_minimum_free_bytes: Literal[8_589_934_592]
    model_install_minimum_free_bytes: Literal[5_368_709_120]
    generation_minimum_free_bytes: Literal[1_073_741_824]


class LocalImageCompatibilityContract(_StrictModel):
    schema_: Literal["hanclassstudio.local_image_compatibility_contract.v1"] = Field(
        alias="schema"
    )
    contract_id: Literal["hcs.local-basic-image-generation.compatibility"]
    version: Literal["1.0.0"]
    capability_name: Literal["Local basic image generation"]
    requirements: FixedRequirements
    platforms: list[PlatformRequirement] = Field(min_length=1, max_length=1)
    disk: DiskRequirements
    cache_ttl_seconds: Literal[300]
    cpu_fallback_allowed: Literal[False]

    @model_validator(mode="after")
    def _fixed_platform(self) -> LocalImageCompatibilityContract:
        platform_requirement = self.platforms[0]
        if not platform_requirement.real_validation.validated:
            raise ValueError("enabled local image platform must have real validation")
        return self


class CompatibilityReason(_StrictModel):
    code: CompatibilityReasonCode
    blocking: bool
    message: str
    observed: str | None = None
    required: str | None = None


class LocalImageMachineCompatibility(_StrictModel):
    schema_: Literal["hanclassstudio.local_image_machine_compatibility.v1"] = Field(
        default="hanclassstudio.local_image_machine_compatibility.v1",
        alias="schema",
    )
    contract_id: str
    contract_version: str | None
    contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: CompatibilityStatus
    model_compatible: bool
    operating_system: str
    os_version: str | None
    architecture: str
    inference_backend: str | None
    inference_backend_available: bool | None
    total_memory_bytes: int | None = Field(default=None, ge=0)
    free_disk_bytes: int | None = Field(default=None, ge=0)
    platform_support: Literal["experimental", "unavailable", "unknown"]
    platform_real_validated: bool | None
    requirements_identity_verified: bool
    requirements: FixedRequirements | None
    disk_requirements: DiskRequirements | None
    reasons: list[CompatibilityReason]
    checked_at: str
    expires_at: str

    @model_validator(mode="after")
    def _fail_closed_state_invariants(self) -> LocalImageMachineCompatibility:
        compatible = self.status in {"compatible", "compatible_limited"}
        if self.model_compatible != compatible:
            raise ValueError("machine compatibility state is inconsistent")
        if compatible and not self.requirements_identity_verified:
            raise ValueError("compatible state requires verified fixed identities")
        return self


_CACHE_LOCK = threading.RLock()
_CACHE: LocalImageMachineCompatibility | None = None
_CACHE_INPUT_IDENTITY: str | None = None


def compatibility_contract_path() -> Path:
    return (
        storage.ROOT_DIR / "providers" / "comfyui" / "local-image-compatibility.v1.json"
    )


def _read_bounded_regular_file(path: Path, maximum_bytes: int) -> bytes:
    consumed = 0
    chunks: list[bytes] = []
    with path.open("rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum_bytes:
            raise OSError("compatibility contract input is not a bounded regular file")
        while chunk := handle.read(1024 * 1024):
            consumed += len(chunk)
            if consumed > maximum_bytes:
                raise OSError("compatibility contract input exceeded its limit")
            chunks.append(chunk)
    return b"".join(chunks)


def _sha256_regular_file(path: Path, maximum_bytes: int) -> str:
    return hashlib.sha256(_read_bounded_regular_file(path, maximum_bytes)).hexdigest()


def _fixed_inputs_identity() -> str:
    """Fingerprint code-owned inputs so a positive cache cannot outlive them."""
    digest = hashlib.sha256()
    inputs = (
        (
            "providers/comfyui/local-image-compatibility.v1.json",
            compatibility_contract_path(),
            64 * 1024,
        ),
        (
            "providers/comfyui/runtime-manifest.v1.json",
            storage.ROOT_DIR / "providers/comfyui/runtime-manifest.v1.json",
            512 * 1024,
        ),
        (
            "providers/comfyui/model-package-sd15-fp16.v1.json",
            storage.ROOT_DIR
            / "providers/comfyui/model-package-sd15-fp16.v1.json",
            512 * 1024,
        ),
        (
            "providers/comfyui/workflows/teaching-illustration-sd15-core.v1.json",
            storage.ROOT_DIR
            / "providers/comfyui/workflows/teaching-illustration-sd15-core.v1.json",
            512 * 1024,
        ),
    )
    for label, path, maximum_bytes in inputs:
        digest.update(label.encode())
        digest.update(b"\0")
        try:
            payload = _read_bounded_regular_file(path, maximum_bytes)
        except OSError:
            digest.update(b"unavailable")
        else:
            digest.update(hashlib.sha256(payload).digest())
        digest.update(b"\0")
    return digest.hexdigest()


def load_compatibility_contract() -> LocalImageCompatibilityContract:
    path = compatibility_contract_path()
    try:
        payload = _read_bounded_regular_file(path, 64 * 1024)
        if hashlib.sha256(payload).hexdigest() != COMPATIBILITY_CONTRACT_SHA256:
            raise LocalImageCompatibilityError(
                "requirements_contract_identity_mismatch",
                "The fixed local image compatibility contract identity changed",
            )
        return LocalImageCompatibilityContract.model_validate_json(payload)
    except LocalImageCompatibilityError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise LocalImageCompatibilityError(
            "requirements_contract_unavailable",
            "The fixed local image compatibility contract is unavailable",
        ) from exc


def _memory_bytes() -> int | None:
    try:
        value = int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
        return value if value > 0 else None
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _free_disk_bytes() -> int | None:
    target = storage.RUNTIME_DIR
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        return shutil.disk_usage(target).free
    except OSError:
        return None


def _probe_mps() -> tuple[bool | None, str | None]:
    executable = Path("/usr/sbin/system_profiler")
    if not executable.is_file():
        discovered = shutil.which("system_profiler")
        if not discovered:
            return None, None
        executable = Path(discovered)
    try:
        result = subprocess.run(
            [str(executable), "SPDisplaysDataType", "-json"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            cwd="/",
            env={
                "LANG": "C",
                "LC_ALL": "C",
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            },
        )
        if (
            result.returncode != 0
            or not result.stdout
            or len(result.stdout.encode("utf-8")) > 1024 * 1024
        ):
            return None, None
        payload = json.loads(result.stdout)
        displays = payload.get("SPDisplaysDataType")
        if not isinstance(displays, list):
            return None, None
        saw_metal_key = False
        saw_unverifiable_value = False
        for display in displays:
            if not isinstance(display, dict):
                continue
            for key, value in display.items():
                if not key.startswith(("spdisplays_metal", "spdisplays_mtl")):
                    continue
                saw_metal_key = True
                if isinstance(value, bool):
                    if value:
                        return True, "system_profiler_metal"
                    continue
                if not isinstance(value, str) or not value.strip():
                    saw_unverifiable_value = True
                    continue
                normalized = value.casefold()
                if any(
                    marker in normalized
                    for marker in ("not supported", "unsupported", "unavailable")
                ):
                    continue
                return True, "system_profiler_metal"
        if saw_metal_key and saw_unverifiable_value:
            return None, None
        return False, "system_profiler_no_metal"
    except (OSError, subprocess.SubprocessError, UnicodeError, json.JSONDecodeError):
        return None, None


MEMORY_PROBER: Callable[[], int | None] = _memory_bytes
DISK_PROBER: Callable[[], int | None] = _free_disk_bytes
INFERENCE_BACKEND_PROBER: Callable[[], tuple[bool | None, str | None]] = _probe_mps
CONTRACT_LOADER: Callable[[], LocalImageCompatibilityContract] = (
    load_compatibility_contract
)
SYSTEM_NAME: Callable[[], str] = platform.system
MACHINE_NAME: Callable[[], str] = platform.machine
MAC_VERSION: Callable[[], tuple[str, tuple[str, str, str], str]] = platform.mac_ver


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _normalized_platform() -> tuple[str, str]:
    system_name = SYSTEM_NAME().lower()
    machine_name = MACHINE_NAME().lower()
    operating_system = {
        "darwin": "macos",
        "windows": "windows",
        "linux": "linux",
    }.get(system_name, system_name or "unknown")
    architecture = {
        "aarch64": "arm64",
        "amd64": "x86_64",
    }.get(machine_name, machine_name or "unknown")
    return operating_system, architecture


def _version_tuple(value: str) -> tuple[int, int] | None:
    try:
        parts = value.split(".")
        if len(parts) < 2:
            return None
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _requirements_match(requirements: FixedRequirements) -> bool:
    for path_name, expected_sha256 in (
        (requirements.runtime_manifest_path, requirements.runtime_manifest_sha256),
        (requirements.model_manifest_path, requirements.model_manifest_sha256),
        (requirements.workflow_pack_path, requirements.workflow_pack_sha256),
    ):
        try:
            if (
                _sha256_regular_file(storage.ROOT_DIR / path_name, 512 * 1024)
                != expected_sha256
            ):
                return False
        except OSError:
            return False
    return True


def _reason(
    code: CompatibilityReasonCode,
    message: str,
    *,
    blocking: bool,
    observed: str | None = None,
    required: str | None = None,
) -> CompatibilityReason:
    return CompatibilityReason(
        code=code,
        blocking=blocking,
        message=message,
        observed=observed,
        required=required,
    )


def _unknown_contract_snapshot(
    error: LocalImageCompatibilityError,
    checked_at: datetime,
) -> LocalImageMachineCompatibility:
    operating_system, architecture = _normalized_platform()
    reason_code: CompatibilityReasonCode = (
        "requirements_contract_identity_mismatch"
        if error.code == "requirements_contract_identity_mismatch"
        else "requirements_contract_unavailable"
    )
    return LocalImageMachineCompatibility(
        contract_id="hcs.local-basic-image-generation.compatibility",
        contract_version=None,
        contract_sha256=COMPATIBILITY_CONTRACT_SHA256,
        status="unknown",
        model_compatible=False,
        operating_system=operating_system,
        os_version=(MAC_VERSION()[0] or None) if operating_system == "macos" else None,
        architecture=architecture,
        inference_backend=None,
        inference_backend_available=None,
        total_memory_bytes=MEMORY_PROBER(),
        free_disk_bytes=DISK_PROBER(),
        platform_support="unknown",
        platform_real_validated=None,
        requirements_identity_verified=False,
        requirements=None,
        disk_requirements=None,
        reasons=[
            _reason(
                reason_code,
                error.message,
                blocking=True,
            )
        ],
        checked_at=_iso(checked_at),
        expires_at=_iso(checked_at + timedelta(seconds=300)),
    )


def _probe() -> LocalImageMachineCompatibility:
    checked_at = datetime.now(timezone.utc)
    try:
        contract = CONTRACT_LOADER()
    except LocalImageCompatibilityError as exc:
        return _unknown_contract_snapshot(exc, checked_at)

    operating_system, architecture = _normalized_platform()
    requirement = contract.platforms[0]
    platform_matches = (
        operating_system == requirement.operating_system
        and architecture == requirement.architecture
    )
    os_version = (MAC_VERSION()[0] or None) if operating_system == "macos" else None
    memory = MEMORY_PROBER()
    free_disk = DISK_PROBER()
    backend_available: bool | None = None
    backend_evidence: str | None = None
    reasons: list[CompatibilityReason] = []

    if operating_system != requirement.operating_system:
        reasons.append(
            _reason(
                "unsupported_os",
                "Local basic image generation supports only macOS",
                blocking=True,
                observed=operating_system,
                required=requirement.operating_system,
            )
        )
    elif architecture != requirement.architecture:
        reasons.append(
            _reason(
                "unsupported_architecture",
                "Local basic image generation supports only Apple Silicon",
                blocking=True,
                observed=architecture,
                required=requirement.architecture,
            )
        )
    else:
        current_version = _version_tuple(os_version or "")
        minimum_version = _version_tuple(requirement.minimum_os_version)
        if current_version is None:
            reasons.append(
                _reason(
                    "os_version_unknown",
                    "The macOS version could not be determined",
                    blocking=True,
                    required=requirement.minimum_os_version,
                )
            )
        elif minimum_version is not None and current_version < minimum_version:
            reasons.append(
                _reason(
                    "os_version_too_old",
                    "Local basic image generation requires a newer macOS version",
                    blocking=True,
                    observed=os_version,
                    required=requirement.minimum_os_version,
                )
            )
        backend_available, backend_evidence = INFERENCE_BACKEND_PROBER()
        if backend_available is None:
            reasons.append(
                _reason(
                    "mps_probe_failed",
                    "The required Apple Metal inference backend could not be verified",
                    blocking=True,
                    required=requirement.inference_backend,
                )
            )
        elif not backend_available:
            reasons.append(
                _reason(
                    "mps_unavailable",
                    "The required Apple Metal inference backend is unavailable",
                    blocking=True,
                    observed=backend_evidence,
                    required=requirement.inference_backend,
                )
            )

    if memory is None:
        reasons.append(
            _reason(
                "memory_unknown",
                "Total memory could not be determined",
                blocking=True,
                required=str(requirement.minimum_memory_bytes),
            )
        )
    elif memory < requirement.minimum_memory_bytes:
        reasons.append(
            _reason(
                "memory_below_minimum",
                "Local basic image generation requires at least 16 GB memory",
                blocking=True,
                observed=str(memory),
                required=str(requirement.minimum_memory_bytes),
            )
        )

    if free_disk is None:
        reasons.append(
            _reason(
                "disk_unknown",
                "Free disk space could not be determined",
                blocking=True,
                required=str(contract.disk.full_install_minimum_free_bytes),
            )
        )
    elif free_disk < contract.disk.generation_minimum_free_bytes:
        reasons.append(
            _reason(
                "disk_below_runtime_minimum",
                "Not enough free disk remains to run local image generation safely",
                blocking=True,
                observed=str(free_disk),
                required=str(contract.disk.generation_minimum_free_bytes),
            )
        )
    elif free_disk < contract.disk.full_install_minimum_free_bytes:
        reasons.append(
            _reason(
                "disk_below_install_minimum",
                "The device can run an existing installation but lacks the full install reserve",
                blocking=False,
                observed=str(free_disk),
                required=str(contract.disk.full_install_minimum_free_bytes),
            )
        )

    requirements_verified = _requirements_match(contract.requirements)
    if not requirements_verified:
        reasons.append(
            _reason(
                "requirements_identity_mismatch",
                "A fixed Runtime, model, or workflow requirement identity changed",
                blocking=True,
            )
        )
    if not requirement.real_validation.validated:
        reasons.append(
            _reason(
                "platform_not_real_validated",
                "This platform has not completed a real local image lifecycle",
                blocking=True,
            )
        )
    if requirement.support == "experimental":
        reasons.append(
            _reason(
                "experimental_support",
                "macOS Apple Silicon support is real-validated but remains limited",
                blocking=False,
            )
        )

    codes = {reason.code for reason in reasons}
    if codes & _INCOMPATIBLE_REASONS:
        status: CompatibilityStatus = "incompatible"
    elif codes & _UNKNOWN_REASONS:
        status = "unknown"
    elif reasons:
        status = "compatible_limited"
    else:
        status = "compatible"
    return LocalImageMachineCompatibility(
        contract_id=contract.contract_id,
        contract_version=contract.version,
        contract_sha256=COMPATIBILITY_CONTRACT_SHA256,
        status=status,
        model_compatible=status in {"compatible", "compatible_limited"},
        operating_system=operating_system,
        os_version=os_version,
        architecture=architecture,
        inference_backend=requirement.inference_backend,
        inference_backend_available=backend_available,
        total_memory_bytes=memory,
        free_disk_bytes=free_disk,
        platform_support=(requirement.support if platform_matches else "unavailable"),
        platform_real_validated=(
            requirement.real_validation.validated if platform_matches else False
        ),
        requirements_identity_verified=requirements_verified,
        requirements=contract.requirements,
        disk_requirements=contract.disk,
        reasons=reasons,
        checked_at=_iso(checked_at),
        expires_at=_iso(checked_at + timedelta(seconds=contract.cache_ttl_seconds)),
    )


def reset_machine_compatibility_cache() -> None:
    global _CACHE, _CACHE_INPUT_IDENTITY
    with _CACHE_LOCK:
        _CACHE = None
        _CACHE_INPUT_IDENTITY = None


def machine_compatibility_snapshot(
    *,
    force_refresh: bool = False,
) -> LocalImageMachineCompatibility:
    global _CACHE, _CACHE_INPUT_IDENTITY
    now = datetime.now(timezone.utc)
    with _CACHE_LOCK:
        input_identity = _fixed_inputs_identity()
        if not force_refresh and _CACHE is not None:
            try:
                if (
                    _CACHE_INPUT_IDENTITY == input_identity
                    and datetime.fromisoformat(_CACHE.expires_at) > now
                ):
                    return _CACHE
            except ValueError:
                pass
        snapshot = _probe()
        current_input_identity = _fixed_inputs_identity()
        if current_input_identity != input_identity:
            snapshot = snapshot.model_copy(
                update={
                    "status": "incompatible",
                    "model_compatible": False,
                    "requirements_identity_verified": False,
                    "reasons": [
                        *[
                            reason
                            for reason in snapshot.reasons
                            if reason.code != "requirements_identity_mismatch"
                        ],
                        _reason(
                            "requirements_identity_mismatch",
                            "A fixed requirement identity changed during compatibility probing",
                            blocking=True,
                        ),
                    ],
                }
            )
        _CACHE = snapshot
        _CACHE_INPUT_IDENTITY = current_input_identity
        return _CACHE


def compatibility_allows_action(
    snapshot: LocalImageMachineCompatibility,
    action: CompatibilityAction,
) -> bool:
    if (
        snapshot.status not in {"compatible", "compatible_limited"}
        or not snapshot.model_compatible
        or not snapshot.requirements_identity_verified
        or snapshot.free_disk_bytes is None
    ):
        return False
    disk = snapshot.disk_requirements
    if disk is None:
        return False
    threshold = {
        "install_runtime": disk.full_install_minimum_free_bytes,
        "repair_runtime": disk.runtime_install_minimum_free_bytes,
        "start_runtime": disk.generation_minimum_free_bytes,
        "install_model": disk.model_install_minimum_free_bytes,
        "repair_model": disk.model_install_minimum_free_bytes,
        "generate": disk.generation_minimum_free_bytes,
    }[action]
    return snapshot.free_disk_bytes >= threshold


def require_machine_compatibility(
    action: CompatibilityAction,
) -> LocalImageMachineCompatibility:
    snapshot = machine_compatibility_snapshot(force_refresh=True)
    if snapshot.status == "unknown":
        raise LocalImageCompatibilityError(
            "machine_compatibility_unknown",
            "Machine compatibility could not be verified; the operation was refused",
        )
    if snapshot.status == "incompatible":
        raise LocalImageCompatibilityError(
            "machine_incompatible",
            "This machine is incompatible with the fixed local image capability",
        )
    if not compatibility_allows_action(snapshot, action):
        raise LocalImageCompatibilityError(
            "insufficient_disk",
            "The operation does not have the required free disk reserve",
        )
    return snapshot
