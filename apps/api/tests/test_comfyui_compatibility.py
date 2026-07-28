from __future__ import annotations

import json
from types import SimpleNamespace

import hcs_api.comfyui_compatibility as compatibility
import pytest


@pytest.fixture(autouse=True)
def _reset_cache() -> None:
    compatibility.reset_machine_compatibility_cache()
    yield
    compatibility.reset_machine_compatibility_cache()


def _supported(
    monkeypatch,
    *,
    memory: int | None = 16 * 1024**3,
    disk: int | None = 12 * 1024**3,
    backend: bool | None = True,
) -> None:
    monkeypatch.setattr(compatibility, "SYSTEM_NAME", lambda: "Darwin")
    monkeypatch.setattr(compatibility, "MACHINE_NAME", lambda: "arm64")
    monkeypatch.setattr(
        compatibility,
        "MAC_VERSION",
        lambda: ("26.5.2", ("", "", ""), ""),
    )
    monkeypatch.setattr(compatibility, "MEMORY_PROBER", lambda: memory)
    monkeypatch.setattr(compatibility, "DISK_PROBER", lambda: disk)
    monkeypatch.setattr(
        compatibility,
        "INFERENCE_BACKEND_PROBER",
        lambda: (backend, "fixture_metal" if backend is not None else None),
    )


def test_fixed_contract_binds_runtime_model_workflow_and_disk() -> None:
    contract = compatibility.load_compatibility_contract()
    assert contract.requirements.runtime_manifest_sha256 == (
        "e6550ecd7a4b43aa85c7312cb69cc006651ea832e184867e1494699760ac186a"
    )
    assert contract.requirements.model_manifest_sha256 == (
        "b86be7b3fc04afc839913e1d7a20aba19d4a0de401beeb08e970c829ef40c658"
    )
    assert contract.requirements.workflow_pack_sha256 == (
        "e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e"
    )
    assert contract.disk.runtime_download_bytes == 673_583_054
    assert contract.disk.model_download_bytes == 2_132_711_147
    assert contract.cpu_fallback_allowed is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("spdisplays_metal4", True),
        ("Metal supported", True),
        ("Metal not supported", False),
        (False, False),
        (None, None),
    ],
)
def test_mps_probe_requires_positive_system_profiler_evidence(
    monkeypatch, value: object, expected: bool | None
) -> None:
    monkeypatch.setattr(
        compatibility.shutil,
        "which",
        lambda _name: "/usr/bin/system_profiler",
    )
    monkeypatch.setattr(
        compatibility.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "SPDisplaysDataType": [
                        {"spdisplays_mtlgpufamilysupport": value}
                    ]
                }
            ),
        ),
    )

    available, _evidence = compatibility._probe_mps()

    assert available is expected


def test_real_validated_macos_arm64_is_compatible_but_limited(
    monkeypatch,
) -> None:
    _supported(monkeypatch)
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "compatible_limited"
    assert snapshot.model_compatible is True
    assert snapshot.inference_backend == "mps"
    assert snapshot.inference_backend_available is True
    assert snapshot.platform_real_validated is True
    assert snapshot.requirements_identity_verified is True
    assert [reason.code for reason in snapshot.reasons] == ["experimental_support"]


def test_unknown_backend_fails_closed(monkeypatch) -> None:
    _supported(monkeypatch, backend=None)
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "unknown"
    assert snapshot.model_compatible is False
    assert "mps_probe_failed" in {reason.code for reason in snapshot.reasons}
    with pytest.raises(compatibility.LocalImageCompatibilityError) as error:
        compatibility.require_machine_compatibility("generate")
    assert error.value.code == "machine_compatibility_unknown"


def test_known_platform_and_memory_failures_are_incompatible(
    monkeypatch,
) -> None:
    _supported(monkeypatch, memory=8 * 1024**3)
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "incompatible"
    assert "memory_below_minimum" in {reason.code for reason in snapshot.reasons}
    monkeypatch.setattr(compatibility, "SYSTEM_NAME", lambda: "Linux")
    monkeypatch.setattr(compatibility, "DISK_PROBER", lambda: None)
    compatibility.reset_machine_compatibility_cache()
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "incompatible"
    assert snapshot.platform_support == "unavailable"
    assert "unsupported_os" in {reason.code for reason in snapshot.reasons}


def test_disk_limit_is_operation_specific(monkeypatch) -> None:
    _supported(monkeypatch, disk=6 * 1024**3)
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "compatible_limited"
    assert compatibility.compatibility_allows_action(snapshot, "start_runtime")
    assert compatibility.compatibility_allows_action(snapshot, "install_model")
    assert not compatibility.compatibility_allows_action(snapshot, "install_runtime")
    with pytest.raises(compatibility.LocalImageCompatibilityError) as error:
        compatibility.require_machine_compatibility("install_runtime")
    assert error.value.code == "insufficient_disk"


def test_fixed_requirement_mismatch_blocks_all_actions(
    monkeypatch,
) -> None:
    _supported(monkeypatch)
    monkeypatch.setattr(
        compatibility, "_requirements_match", lambda _requirements: False
    )
    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert snapshot.status == "incompatible"
    assert snapshot.requirements_identity_verified is False
    assert not compatibility.compatibility_allows_action(snapshot, "generate")


def test_force_refresh_bypasses_cached_probe(monkeypatch) -> None:
    _supported(monkeypatch)
    calls = 0

    def backend() -> tuple[bool, str]:
        nonlocal calls
        calls += 1
        return True, "fixture_metal"

    monkeypatch.setattr(compatibility, "INFERENCE_BACKEND_PROBER", backend)
    compatibility.machine_compatibility_snapshot()
    compatibility.machine_compatibility_snapshot()
    assert calls == 1
    compatibility.machine_compatibility_snapshot(force_refresh=True)
    assert calls == 2


def test_fixed_manifest_change_invalidates_unexpired_positive_cache(
    monkeypatch,
) -> None:
    _supported(monkeypatch)
    state = {"identity": "fixed-a", "requirements_match": True}
    calls = 0

    def backend() -> tuple[bool, str]:
        nonlocal calls
        calls += 1
        return True, "fixture_metal"

    monkeypatch.setattr(compatibility, "INFERENCE_BACKEND_PROBER", backend)
    monkeypatch.setattr(
        compatibility,
        "_fixed_inputs_identity",
        lambda: state["identity"],
    )
    monkeypatch.setattr(
        compatibility,
        "_requirements_match",
        lambda _requirements: state["requirements_match"],
    )

    assert compatibility.machine_compatibility_snapshot().model_compatible is True
    assert compatibility.machine_compatibility_snapshot().model_compatible is True
    assert calls == 1

    state.update(identity="fixed-b", requirements_match=False)
    changed = compatibility.machine_compatibility_snapshot()

    assert calls == 2
    assert changed.status == "incompatible"
    assert changed.model_compatible is False
    assert changed.requirements_identity_verified is False


def test_fixed_inputs_changing_during_probe_fail_closed(monkeypatch) -> None:
    _supported(monkeypatch)
    identities = iter(("before", "after"))
    monkeypatch.setattr(
        compatibility,
        "_fixed_inputs_identity",
        lambda: next(identities),
    )

    snapshot = compatibility.machine_compatibility_snapshot(force_refresh=True)

    assert snapshot.status == "incompatible"
    assert snapshot.model_compatible is False
    assert snapshot.requirements_identity_verified is False
    assert "requirements_identity_mismatch" in {
        reason.code for reason in snapshot.reasons
    }
