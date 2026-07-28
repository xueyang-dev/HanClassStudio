from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import hcs_api.comfyui_model as model
from hcs_api.comfyui_compatibility import LocalImageCompatibilityError
import hcs_api.storage as storage


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _safetensors() -> bytes:
    header = json.dumps(
        {
            "__metadata__": {
                "modelspec.architecture": "stable-diffusion-v1",
                "modelspec.resolution": "512x512",
                "modelspec.license": "CreativeML Open RAIL-M",
                "format": "pt",
            },
            "fixture": {
                "dtype": "F16",
                "shape": [],
                "data_offsets": [0, 2],
            },
        },
        separators=(",", ":"),
    ).encode()
    return len(header).to_bytes(8, "little") + header + b"\0\0"


def _isolate(tmp_path: Path, monkeypatch) -> tuple[model.ComfyUIModelManifest, bytes, bytes]:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    model._CONFIRMATIONS.clear()
    manifest = model.load_model_manifest().model_copy(deep=True)
    weight = _safetensors()
    license_text = b"CreativeML Open RAIL-M fixture\n"
    header_size = int.from_bytes(weight[:8], "little")
    manifest.source.size = len(weight)
    manifest.source.sha256 = _sha(weight)
    manifest.license.size = len(license_text)
    manifest.license.sha256 = _sha(license_text)
    manifest.safetensors.header_size = header_size
    manifest.safetensors.tensor_count = 1
    monkeypatch.setattr(model, "MODEL_MANIFEST_LOADER", lambda: manifest)
    monkeypatch.setattr(
        model, "_validate_platform", lambda _manifest, _action="install_model": None
    )
    monkeypatch.setattr(
        model,
        "RUNTIME_SNAPSHOT",
        lambda: SimpleNamespace(
            installed=True,
            version="0.28.0",
            source_commit="700821e1364eaab0e8f21c538a2131719fec57bf",
            actual_port=None,
            status="stopped",
        ),
    )
    monkeypatch.setattr(
        model,
        "DISK_USAGE",
        lambda _path: SimpleNamespace(free=10 * 1024**3),
    )

    def download(
        model_path: Path,
        license_path: Path,
        _manifest,
        progress,
        cancel,
    ) -> None:
        cancel()
        model_path.write_bytes(weight)
        license_path.write_bytes(license_text)
        progress(len(weight) + len(license_text), len(weight) + len(license_text))

    monkeypatch.setattr(model, "MODEL_DOWNLOADER", download)
    return manifest, weight, license_text


def test_fixed_model_and_workflow_contracts_are_digest_pinned() -> None:
    manifest = model.load_model_manifest()
    workflow = model.load_workflow_pack()
    assert manifest.source.size == 2_132_696_762
    assert manifest.source.sha256 == (
        "e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916"
    )
    assert manifest.license.name == "CreativeML Open RAIL-M"
    assert workflow.model_package_id == manifest.package_id
    assert [node.class_type for node in workflow.nodes] == [
        "CheckpointLoaderSimple",
        "CLIPTextEncode",
        "CLIPTextEncode",
        "EmptyLatentImage",
        "KSampler",
        "VAEDecode",
        "SaveImage",
    ]


def test_model_install_platform_gate_fails_closed_when_compatibility_is_unknown(
    monkeypatch,
) -> None:
    actions = []

    def blocked(action):
        actions.append(action)
        raise LocalImageCompatibilityError(
            "machine_compatibility_unknown", "fixture unknown"
        )

    monkeypatch.setattr(model, "COMPATIBILITY_GUARD", blocked)
    with pytest.raises(model.ComfyUIModelError) as error:
        model._validate_platform(model.load_model_manifest(), "repair_model")
    assert error.value.code == "machine_compatibility_unknown"
    assert actions == ["repair_model"]


def test_model_install_rechecks_compatibility_before_publish(
    tmp_path, monkeypatch
) -> None:
    manifest, _weight, _license = _isolate(tmp_path, monkeypatch)
    actions: list[str] = []

    def validate(_manifest, action="install_model"):
        actions.append(action)
        if action == "generate":
            raise model.ComfyUIModelError(
                "machine_incompatible", "fixture changed before publish"
            )

    monkeypatch.setattr(model, "_validate_platform", validate)

    with pytest.raises(model.ComfyUIModelError) as error:
        model.run_model_install("blocked-before-publish")

    assert error.value.code == "machine_incompatible"
    assert actions == ["install_model", "generate"]
    assert not (
        storage.RUNTIME_DIR
        / "provider-models/comfyui/checkpoints"
        / manifest.source.installed_file_name
    ).exists()
    assert model.model_snapshot().installed is False


def test_model_install_repair_uninstall_and_tamper_detection(tmp_path, monkeypatch) -> None:
    manifest, weight, _license = _isolate(tmp_path, monkeypatch)
    installed = model.run_model_install("install-fixture")
    assert model.validate_model_installation(deep=True).model_sha256 == manifest.source.sha256
    assert model.model_snapshot().model_ready is True
    assert (storage.RUNTIME_DIR / "provider-models/comfyui/checkpoints" / manifest.source.installed_file_name).read_bytes() == weight

    confirmation = model.prepare_model_operation("repair")
    summary = model.consume_model_operation_confirmation(
        "repair",
        confirmation.confirmation_token,
        confirmation.summary.installation_identity,
    )
    repaired = model.run_model_install(
        "repair-fixture",
        operation="repair",
        confirmation=summary,
    )
    assert repaired.model_identity.inode != installed.model_identity.inode

    target = storage.RUNTIME_DIR / "provider-models/comfyui/checkpoints" / manifest.source.installed_file_name
    target.write_bytes(weight[:-1] + b"x")
    assert model.model_snapshot(deep=True).status == "repair_required"
    confirmation = model.prepare_model_operation("repair")
    summary = model.consume_model_operation_confirmation(
        "repair",
        confirmation.confirmation_token,
        confirmation.summary.installation_identity,
    )
    repaired = model.run_model_install(
        "repair-corrupt-fixture",
        operation="repair",
        confirmation=summary,
    )
    model.validate_model_installation(deep=True)

    monkeypatch.setattr(
        model,
        "COMPATIBILITY_GUARD",
        lambda _action: (_ for _ in ()).throw(
            AssertionError("owned uninstall must bypass machine compatibility")
        ),
    )
    confirmation = model.prepare_model_operation("uninstall")
    summary = model.consume_model_operation_confirmation(
        "uninstall",
        confirmation.confirmation_token,
        confirmation.summary.installation_identity,
    )
    model.run_model_uninstall("uninstall-fixture", confirmation=summary)
    assert not target.exists()
    assert model.model_snapshot().installed is False
    assert repaired.package_id == model.MODEL_PACKAGE_ID


def test_failed_repair_rolls_back_owned_files_and_cleans_partial_download(
    tmp_path, monkeypatch
) -> None:
    manifest, weight, _license = _isolate(tmp_path, monkeypatch)
    original = model.run_model_install("install-fixture")
    confirmation = model.prepare_model_operation("repair")
    summary = model.consume_model_operation_confirmation(
        "repair",
        confirmation.confirmation_token,
        confirmation.summary.installation_identity,
    )

    def fail_download(model_path, _license_path, _manifest, _progress, _cancel):
        model_path.write_bytes(b"partial")
        raise model.ComfyUIModelError("download_failed", "fixture failure")

    monkeypatch.setattr(model, "MODEL_DOWNLOADER", fail_download)
    with pytest.raises(model.ComfyUIModelError, match="fixture failure"):
        model.run_model_install(
            "repair-failure",
            operation="repair",
            confirmation=summary,
        )
    restored = model.validate_model_installation(deep=True)
    assert restored.model_identity == original.model_identity
    root = storage.RUNTIME_DIR / "provider-models/comfyui"
    assert not list(root.glob(".hcs-*.download"))
    assert (
        root / "checkpoints" / manifest.source.installed_file_name
    ).read_bytes() == weight


def test_confirmation_is_single_use_and_identity_bound(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    model.run_model_install("install-fixture")
    confirmation = model.prepare_model_operation("uninstall")
    with pytest.raises(model.ComfyUIModelError, match="does not match"):
        model.consume_model_operation_confirmation(
            "uninstall",
            confirmation.confirmation_token,
            "0" * 64,
        )
    with pytest.raises(model.ComfyUIModelError, match="already used"):
        model.consume_model_operation_confirmation(
            "uninstall",
            confirmation.confirmation_token,
            confirmation.summary.installation_identity,
        )


def test_model_install_rejects_replaced_physical_parent(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    storage.RUNTIME_DIR.mkdir(parents=True)
    outside = tmp_path / "outside-models"
    outside.mkdir()
    (storage.RUNTIME_DIR / "provider-models").symlink_to(outside, target_is_directory=True)
    with pytest.raises(model.ComfyUIModelError, match="identity changed"):
        model.run_model_install("unsafe-parent")
    assert not list(outside.rglob("*"))


def test_cancelled_model_install_rolls_back_before_publish(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)

    def cancel() -> None:
        raise model.ComfyUIModelError("cancelled", "fixture cancellation")

    with pytest.raises(model.ComfyUIModelError, match="fixture cancellation"):
        model.run_model_install("cancelled-install", cancel=cancel)
    assert model.model_snapshot().installed is False
    root = storage.RUNTIME_DIR / "provider-models/comfyui"
    assert not list(root.glob(".hcs-*.download"))


def test_recovery_commits_verified_publish_after_process_loss(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    original_write = model._write_installation
    crashed = False

    class SimulatedProcessLoss(BaseException):
        pass

    def crash_before_state_commit(record) -> None:
        nonlocal crashed
        if not crashed:
            crashed = True
            raise SimulatedProcessLoss
        original_write(record)

    monkeypatch.setattr(model, "_write_installation", crash_before_state_commit)
    with pytest.raises(SimulatedProcessLoss):
        model.run_model_install("publish-crash")
    assert model._read_journal().phase == "model_published"
    monkeypatch.setattr(model, "_write_installation", original_write)
    assert model.recover_model_installations() == ["published_state_committed"]
    assert model.validate_model_installation(deep=True).package_id == model.MODEL_PACKAGE_ID


def test_recovery_finishes_interrupted_owned_uninstall(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    model.run_model_install("install-fixture")
    confirmation = model.prepare_model_operation("uninstall")
    summary = model.consume_model_operation_confirmation(
        "uninstall",
        confirmation.confirmation_token,
        confirmation.summary.installation_identity,
    )
    original_unlink = model._unlink_if_owned
    crashed = False

    class SimulatedProcessLoss(BaseException):
        pass

    def crash_after_first_unlink(path, identity) -> None:
        nonlocal crashed
        original_unlink(path, identity)
        if (
            not crashed
            and path.name == model.MODEL_MANIFEST_LOADER().source.installed_file_name
        ):
            crashed = True
            raise SimulatedProcessLoss

    monkeypatch.setattr(model, "_unlink_if_owned", crash_after_first_unlink)
    with pytest.raises(SimulatedProcessLoss):
        model.run_model_uninstall("uninstall-crash", confirmation=summary)
    monkeypatch.setattr(model, "_unlink_if_owned", original_unlink)
    assert model.recover_model_installations() == ["uninstall_completed"]
    assert model.model_snapshot().installed is False
