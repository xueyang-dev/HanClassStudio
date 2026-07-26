from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import time
from pathlib import Path

import hcs_api.comfyui_model as model
import hcs_api.comfyui_runtime as runtime
import pytest
from hcs_api import storage
from hcs_api.comfyui_archive import load_runtime_manifest
from hcs_api.comfyui_teaching_image import (
    TeachingImageRequest,
    generate_teaching_image,
    generation_capability_snapshot,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("HCS_RUN_REAL_COMFYUI_IMAGE") != "1",
    reason="set HCS_RUN_REAL_COMFYUI_IMAGE=1 for the large local image lifecycle",
)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def test_real_fixed_model_workflow_generation_and_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    if platform.system() != "Darwin" or platform.machine().lower() not in {
        "arm64",
        "aarch64",
    }:
        pytest.skip("real Phase 2C adapter is enabled only for macOS Apple Silicon")
    if shutil.disk_usage(tmp_path).free < 10 * 1024**3:
        pytest.skip("real Phase 2C lifecycle requires at least 10 GB free disk")

    root = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", root)
    monkeypatch.setattr(storage, "PROJECTS_DIR", root / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", root / "config")
    monkeypatch.setattr(
        storage,
        "PROVIDER_SETTINGS_PATH",
        root / "config/provider_settings.json",
    )
    controlled_temp = root / "tmp"
    controlled_temp.mkdir(parents=True)
    monkeypatch.setenv("TMPDIR", str(controlled_temp))
    runtime_manifest = load_runtime_manifest()
    model_manifest = model.load_model_manifest()
    toolchain_cache_value = os.environ.get("HCS_COMFYUI_REAL_TOOLCHAIN_CACHE")
    if toolchain_cache_value:
        toolchain_cache = Path(toolchain_cache_value).resolve()
        controlled_cache_root = (storage.ROOT_DIR / ".workbuddy").resolve()
        try:
            toolchain_cache.relative_to(controlled_cache_root)
        except ValueError:
            pytest.fail("real toolchain cache must remain inside .workbuddy")
        runtime.verify_python_toolchain(runtime_manifest, toolchain_cache)

        def prepare_cached_toolchain(destination: Path, current_manifest, cancel):
            cancel()
            shutil.copytree(toolchain_cache, destination)
            return runtime.verify_python_toolchain(current_manifest, destination)

        monkeypatch.setattr(runtime, "TOOLCHAIN_PREPARER", prepare_cached_toolchain)

    report: dict[str, object] = {
        "schema": "hanclassstudio.comfyui_image_real_validation.v1",
        "validated_at": runtime._iso(),
        "platform": "macos",
        "architecture": "arm64",
        "runtime_version": runtime_manifest.version,
        "runtime_commit": runtime_manifest.source_commit,
        "model_package_id": model_manifest.package_id,
        "model_source_revision": model_manifest.source.revision,
        "model_size": model_manifest.source.size,
        "model_sha256": model_manifest.source.sha256,
        "model_license": model_manifest.license.name,
        "workflow_pack_id": model.WORKFLOW_PACK_ID,
        "workflow_pack_sha256": model.WORKFLOW_PACK_SHA256,
        "custom_nodes_allowed": False,
    }
    model_cache_value = os.environ.get("HCS_COMFYUI_REAL_MODEL_CACHE")
    if model_cache_value:
        model_cache = Path(model_cache_value).resolve()
        controlled_cache_root = (storage.ROOT_DIR / ".workbuddy").resolve()
        try:
            model_cache.relative_to(controlled_cache_root)
        except ValueError:
            pytest.fail("real model cache must remain inside .workbuddy")
        cached_weight = model_cache / model_manifest.source.file_name
        cached_license = model_cache / model_manifest.license.installed_file_name
        assert cached_weight.stat().st_size == model_manifest.source.size
        assert _sha(cached_weight) == model_manifest.source.sha256
        assert cached_license.stat().st_size == model_manifest.license.size
        assert _sha(cached_license) == model_manifest.license.sha256
        model.inspect_safetensors(cached_weight, model_manifest)

        def copy_verified_model_cache(
            destination_model: Path,
            destination_license: Path,
            _manifest,
            progress,
            cancel,
        ) -> None:
            cancel()
            shutil.copyfile(cached_weight, destination_model)
            progress(
                model_manifest.source.size,
                model_manifest.source.size + model_manifest.license.size,
            )
            shutil.copyfile(cached_license, destination_license)
            progress(
                model_manifest.source.size + model_manifest.license.size,
                model_manifest.source.size + model_manifest.license.size,
            )

        monkeypatch.setattr(model, "MODEL_DOWNLOADER", copy_verified_model_cache)
        report["initial_install_used_verified_local_cache"] = True
    runtime_installed = False
    model_installed = False
    running = False
    artifact_path: Path | None = None
    try:
        started = time.monotonic()
        runtime.run_runtime_install("phase2c-real-runtime")
        runtime_installed = True
        report["runtime_install_seconds"] = round(time.monotonic() - started, 3)

        started = time.monotonic()
        installed_model = model.run_model_install("phase2c-real-model")
        model_installed = True
        report["model_install_seconds"] = round(time.monotonic() - started, 3)
        report["model_installation_identity"] = model.model_installation_identity(
            installed_model
        )
        model.validate_model_installation(deep=True)

        repair_cache = root / "repair-cache"
        repair_cache.mkdir()
        cached_model = repair_cache / model_manifest.source.file_name
        cached_license = repair_cache / model_manifest.license.installed_file_name
        shutil.copyfile(
            root
            / "provider-models/comfyui/checkpoints"
            / model_manifest.source.installed_file_name,
            cached_model,
        )
        shutil.copyfile(
            root
            / "provider-models/comfyui/licenses"
            / model_manifest.license.installed_file_name,
            cached_license,
        )
        assert cached_model.stat().st_size == model_manifest.source.size
        assert _sha(cached_model) == model_manifest.source.sha256
        assert _sha(cached_license) == model_manifest.license.sha256

        def copy_verified_repair(
            destination_model: Path,
            destination_license: Path,
            _manifest,
            progress,
            cancel,
        ) -> None:
            cancel()
            shutil.copyfile(cached_model, destination_model)
            progress(model_manifest.source.size, model_manifest.source.size + model_manifest.license.size)
            shutil.copyfile(cached_license, destination_license)
            progress(
                model_manifest.source.size + model_manifest.license.size,
                model_manifest.source.size + model_manifest.license.size,
            )

        started = time.monotonic()
        health = runtime.start_runtime()
        running = True
        report["runtime_start_seconds"] = round(time.monotonic() - started, 3)
        assert health.healthy is True
        capability = generation_capability_snapshot(deep=True)
        assert capability.runtime_ready is True
        assert capability.model_ready is True
        assert capability.workflow_ready is True
        assert capability.generation_ready is True
        report["generation_capability"] = capability.model_dump(
            mode="json", by_alias=True
        )

        project = storage.ensure_project("phase2c-real")
        request = TeachingImageRequest(
            asset_id="classroom-greeting",
            purpose="classroom_scene",
            subject="two students and one teacher",
            action="the students smile, wave, and greet the teacher",
            environment="a bright uncluttered classroom",
            aspect_ratio="4:3",
            seed=20260726,
            source_trace=["manual:phase-2c-real-validation"],
        )
        started = time.monotonic()
        artifact = generate_teaching_image(project, request)
        report["generation_seconds"] = round(time.monotonic() - started, 3)
        artifact_path = project / artifact.path
        assert artifact_path.is_file()
        assert artifact_path.stat().st_size == artifact.size_bytes
        assert _sha(artifact_path) == artifact.sha256
        assert artifact.width == 512 and artifact.height == 384
        saved_manifest = json.loads(
            (project / "assets/data/asset_manifest.json").read_text()
        )
        assert (
            saved_manifest["images"][0]["verified_image_artifact"]["sha256"]
            == artifact.sha256
        )
        report["verified_image_artifact"] = artifact.model_dump(
            mode="json", by_alias=True
        )

        output_value = os.environ.get("HCS_COMFYUI_IMAGE_REAL_OUTPUT_DIR")
        if output_value:
            output = Path(output_value).resolve()
            output.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(artifact_path, output / "phase2c-classroom-greeting.png")
            report["retained_image"] = str(
                output / "phase2c-classroom-greeting.png"
            )

        runtime.stop_runtime()
        running = False
        assert generation_capability_snapshot().generation_ready is False

        confirmation = model.prepare_model_operation("repair")
        summary = model.consume_model_operation_confirmation(
            "repair",
            confirmation.confirmation_token,
            confirmation.summary.installation_identity,
        )
        original_downloader = model.MODEL_DOWNLOADER
        monkeypatch.setattr(model, "MODEL_DOWNLOADER", copy_verified_repair)
        started = time.monotonic()
        repaired = model.run_model_install(
            "phase2c-real-model-repair",
            operation="repair",
            confirmation=summary,
        )
        report["model_repair_seconds"] = round(time.monotonic() - started, 3)
        report["repair_used_verified_local_cache"] = True
        report["repaired_model_installation_identity"] = (
            model.model_installation_identity(repaired)
        )
        model.validate_model_installation(deep=True)
        monkeypatch.setattr(model, "MODEL_DOWNLOADER", original_downloader)

        started = time.monotonic()
        repaired_health = runtime.start_runtime()
        running = True
        report["post_repair_runtime_start_seconds"] = round(
            time.monotonic() - started, 3
        )
        assert repaired_health.healthy is True
        post_repair_capability = generation_capability_snapshot(deep=True)
        assert post_repair_capability.generation_ready is True
        report["post_repair_generation_capability"] = (
            post_repair_capability.model_dump(mode="json", by_alias=True)
        )
        runtime.stop_runtime()
        running = False
        assert generation_capability_snapshot().generation_ready is False

        confirmation = model.prepare_model_operation("uninstall")
        summary = model.consume_model_operation_confirmation(
            "uninstall",
            confirmation.confirmation_token,
            confirmation.summary.installation_identity,
        )
        model.run_model_uninstall(
            "phase2c-real-model-uninstall", confirmation=summary
        )
        model_installed = False
        assert model.model_snapshot().installed is False
        assert artifact_path.is_file()

        confirmation_runtime = runtime.prepare_runtime_operation("uninstall")
        runtime_summary = runtime.consume_runtime_operation_confirmation(
            "uninstall",
            confirmation_runtime.confirmation_token,
            confirmation_runtime.summary.installation_identity,
        )
        runtime.run_runtime_uninstall(
            "phase2c-real-runtime-uninstall",
            confirmation=runtime_summary,
        )
        runtime_installed = False
        assert runtime.runtime_snapshot().installed is False
        assert artifact_path.is_file()
        report["lifecycle_cleanup"] = {
            "model_removed": True,
            "runtime_removed": True,
            "project_image_preserved": True,
        }
    except (model.ComfyUIModelError, runtime.ComfyUIRuntimeError) as exc:
        report["error"] = {"code": exc.code, "message": exc.message}
        report["runtime_log_tail"] = runtime.log_summary("runtime", max_lines=60)
        report["install_log_tail"] = runtime.log_summary("install", max_lines=30)
        raise
    finally:
        if running:
            try:
                runtime.stop_runtime(force=True)
            except runtime.ComfyUIRuntimeError:
                pass
        if model_installed:
            try:
                confirmation = model.prepare_model_operation("uninstall")
                summary = model.consume_model_operation_confirmation(
                    "uninstall",
                    confirmation.confirmation_token,
                    confirmation.summary.installation_identity,
                )
                model.run_model_uninstall(
                    "phase2c-real-model-cleanup", confirmation=summary
                )
            except model.ComfyUIModelError:
                pass
        if runtime_installed:
            try:
                confirmation = runtime.prepare_runtime_operation("uninstall")
                summary = runtime.consume_runtime_operation_confirmation(
                    "uninstall",
                    confirmation.confirmation_token,
                    confirmation.summary.installation_identity,
                )
                runtime.run_runtime_uninstall(
                    "phase2c-real-runtime-cleanup", confirmation=summary
                )
            except runtime.ComfyUIRuntimeError:
                pass
        report_value = os.environ.get("HCS_COMFYUI_IMAGE_REAL_REPORT")
        if report_value:
            report_path = Path(report_value)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
