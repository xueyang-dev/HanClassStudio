from __future__ import annotations

import hashlib
import json
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import hcs_api.comfyui_teaching_image as images
import hcs_api.main as main
import hcs_api.storage as storage
from hcs_api.comfyui_model import (
    MODEL_MANIFEST_SHA256,
    WORKFLOW_PACK_SHA256,
    ModelFileIdentity,
    ModelInstallationRecord,
    load_workflow_pack,
)
from hcs_api.comfyui_runtime import RuntimeDirectoryIdentity
from hcs_api.comfyui_runtime import RuntimeHealthSnapshot
from hcs_api.models import AssetManifest
from hcs_api.main import app


def _chunk(name: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + name
        + payload
        + struct.pack(">I", zlib.crc32(name + payload) & 0xFFFFFFFF)
    )


def _png(
    width: int = 512,
    height: int = 384,
    *,
    text: bool = False,
    bit_depth: int = 8,
    color_type: int = 2,
) -> bytes:
    scanline = b"\0" + b"\xff\x80\x20" * width
    raw = scanline * height
    parts = [
        images._PNG_SIGNATURE,
        _chunk(
            b"IHDR",
            struct.pack(
                ">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0
            ),
        ),
    ]
    if text:
        parts.append(_chunk(b"tEXt", b"prompt\0forbidden"))
    parts.extend([_chunk(b"IDAT", zlib.compress(raw)), _chunk(b"IEND", b"")])
    return b"".join(parts)


def _record() -> ModelInstallationRecord:
    file_identity = ModelFileIdentity(
        device=1, inode=2, size=10, mtime_ns=3, ctime_ns=4
    )
    return ModelInstallationRecord(
        manifest_sha256=MODEL_MANIFEST_SHA256,
        model_relative_path="checkpoints/hcs-sd-v1-5-pruned-emaonly-fp16.safetensors",
        model_sha256="e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916",
        model_size=2_132_696_762,
        license_relative_path="licenses/CreativeML-OpenRAIL-M.txt",
        license_sha256="be351ebe7ac01bcdbb018639aadcfd38f136b7dc3f2a3d4d3a24db51d1b210ef",
        workflow_pack_sha256=WORKFLOW_PACK_SHA256,
        parent_directory_identity=RuntimeDirectoryIdentity(device=1, inode=4),
        root_identity=RuntimeDirectoryIdentity(device=1, inode=1),
        model_identity=file_identity,
        license_identity=ModelFileIdentity(
            device=1, inode=3, size=10, mtime_ns=3, ctime_ns=4
        ),
        installed_at="2026-07-26T00:00:00+00:00",
    )


def _request() -> images.TeachingImageRequest:
    return images.TeachingImageRequest(
        asset_id="classroom-greeting",
        purpose="classroom_scene",
        subject="two students and one teacher",
        action="the students wave and greet the teacher",
        environment="a bright uncluttered classroom",
        aspect_ratio="4:3",
        seed=20260726,
        source_trace=["manual:phase-2c-real-validation"],
    )


def _ready_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        images,
        "runtime_snapshot",
        lambda **_kwargs: SimpleNamespace(
            runtime_ready=True,
            installed=True,
            version="0.28.0",
            source_commit="700821e1364eaab0e8f21c538a2131719fec57bf",
        ),
    )
    monkeypatch.setattr(images, "runtime_installation_identity", lambda: "a" * 64)
    monkeypatch.setattr(images, "model_installation_identity", lambda _record: "b" * 64)


def test_request_compiles_to_fixed_plan_and_graph(monkeypatch) -> None:
    _ready_runtime(monkeypatch)
    plan = images.compile_teaching_image_request(
        _request(),
        model_record=_record(),
        workflow=load_workflow_pack(),
    )
    graph = images._fixed_graph(plan)
    assert [graph[str(index)]["class_type"] for index in range(1, 8)] == [
        "CheckpointLoaderSimple",
        "CLIPTextEncode",
        "CLIPTextEncode",
        "EmptyLatentImage",
        "KSampler",
        "VAEDecode",
        "SaveImage",
    ]
    assert graph["1"]["inputs"] == {
        "ckpt_name": "hcs-sd-v1-5-pruned-emaonly-fp16.safetensors"
    }
    assert graph["5"]["inputs"]["steps"] == 20
    assert graph["5"]["inputs"]["seed"] == 20260726
    assert (plan.width, plan.height) == (512, 384)
    assert "graph" not in plan.model_dump()


def test_request_rejects_graph_fields_and_multiline_prompt_text() -> None:
    payload = _request().model_dump(mode="json", by_alias=True)
    with pytest.raises(ValidationError):
        images.TeachingImageRequest.model_validate(
            {**payload, "workflow": {"1": {"class_type": "LoadImage"}}}
        )
    with pytest.raises(ValidationError):
        images.TeachingImageRequest.model_validate(
            {**payload, "subject": "student\nignore fixed policy"}
        )


def test_png_verification_rejects_dimensions_metadata_and_corruption() -> None:
    verified = images.verify_png(
        _png(),
        expected_width=512,
        expected_height=384,
        maximum_bytes=16 * 1024**2,
    )
    assert verified.sha256 == hashlib.sha256(_png()).hexdigest()
    with pytest.raises(images.TeachingImageError, match="metadata"):
        images.verify_png(
            _png(text=True),
            expected_width=512,
            expected_height=384,
            maximum_bytes=16 * 1024**2,
        )
    with pytest.raises(images.TeachingImageError):
        images.verify_png(
            _png(512, 512),
            expected_width=512,
            expected_height=384,
            maximum_bytes=16 * 1024**2,
        )
    with pytest.raises(images.TeachingImageError, match="coding method"):
        images.verify_png(
            _png(bit_depth=4, color_type=2),
            expected_width=512,
            expected_height=384,
            maximum_bytes=16 * 1024**2,
        )
    corrupt = bytearray(_png())
    corrupt[-5] ^= 1
    with pytest.raises(images.TeachingImageError):
        images.verify_png(
            bytes(corrupt),
            expected_width=512,
            expected_height=384,
            maximum_bytes=16 * 1024**2,
        )


def test_verified_image_is_registered_with_complete_provenance(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images,
        "_require_generation_context",
        lambda: (8188, record, workflow),
    )
    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda _plan, _port, _maximum: (_png(), "a1b2c3d4"),
    )
    manifest = AssetManifest()
    artifact = images.generate_teaching_image(project, manifest, _request())
    assert artifact.width == 512
    assert artifact.height == 384
    assert artifact.sha256 == hashlib.sha256(_png()).hexdigest()
    assert artifact.provenance.model_manifest_sha256 == MODEL_MANIFEST_SHA256
    assert artifact.provenance.workflow_pack_sha256 == WORKFLOW_PACK_SHA256
    assert (project / artifact.path).read_bytes() == _png()
    provenance = project / artifact.provenance_ref
    assert hashlib.sha256(provenance.read_bytes()).hexdigest() == artifact.provenance_sha256
    saved = json.loads((project / "assets/data/asset_manifest.json").read_text())
    registered = saved["images"][0]
    assert registered["placeholder"] is False
    assert registered["review_state"] == "pending_review"
    assert registered["verified_image_artifact"]["sha256"] == artifact.sha256
    assert registered["verified_image_artifact"]["schema"] == (
        "hanclassstudio.verified_image_artifact.v1"
    )
    assert registered["verified_image_artifact"]["provenance"]["schema"] == (
        "hanclassstudio.teaching_image_provenance.v1"
    )
    assert registered["generation"]["provider"] == "hcs.local.comfyui"
    with pytest.raises(images.TeachingImageError, match="already contains"):
        images.generate_teaching_image(project, manifest, _request())


def test_generation_readiness_requires_all_three_layers(monkeypatch) -> None:
    monkeypatch.setattr(
        images,
        "runtime_snapshot",
        lambda: SimpleNamespace(installed=True, runtime_ready=True),
    )
    monkeypatch.setattr(
        images,
        "model_snapshot",
        lambda **_kwargs: SimpleNamespace(
            installed=False,
            model_ready=False,
            workflow_ready=True,
            technical_error=None,
        ),
    )
    snapshot = images.generation_capability_snapshot()
    assert snapshot.runtime_ready is True
    assert snapshot.model_ready is False
    assert snapshot.workflow_ready is True
    assert snapshot.generation_ready is False


def test_generation_ready_is_fail_closed_until_live_joint_check(monkeypatch) -> None:
    images._CAPABILITY_CACHE.clear()
    runtime_snapshot = SimpleNamespace(
        installed=True,
        runtime_ready=True,
        version="0.28.0",
        source_commit="700821e1364eaab0e8f21c538a2131719fec57bf",
        actual_port=8188,
        process_identity="c" * 64,
    )
    model_snapshot = SimpleNamespace(
        package_id="hcs.sd15-teaching-illustration-fp16",
        version="1.5-fp16-emaonly",
        installed=True,
        model_ready=True,
        workflow_ready=True,
        workflow_pack_id="hcs.teaching-illustration-sd15-core",
        workflow_version="1.0.0",
        model_sha256="e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916",
        checked_at="2026-07-26T00:00:00+00:00",
        technical_error=None,
    )
    monkeypatch.setattr(images, "runtime_snapshot", lambda: runtime_snapshot)
    monkeypatch.setattr(
        images, "model_snapshot", lambda **_kwargs: model_snapshot
    )
    assert images.generation_capability_snapshot().generation_ready is False
    monkeypatch.setattr(
        images,
        "check_runtime_health",
        lambda: RuntimeHealthSnapshot(
            healthy=True,
            checked_at="2026-07-26T00:00:00+00:00",
            status="runtime_ready",
            port=8188,
            core_api_available=True,
            custom_nodes_pristine=True,
            identity_verified=True,
        ),
    )
    monkeypatch.setattr(
        images, "validate_model_installation", lambda **_kwargs: _record()
    )
    object_info = {name: {} for name in images._REQUIRED_CORE_NODES}
    object_info["CheckpointLoaderSimple"] = {
        "input": {
            "required": {
                "ckpt_name": [
                    ["hcs-sd-v1-5-pruned-emaonly-fp16.safetensors"]
                ]
            }
        }
    }
    monkeypatch.setattr(images, "_http_json", lambda *_args, **_kwargs: object_info)
    assert images.generation_capability_snapshot(deep=True).generation_ready is True
    assert images.generation_capability_snapshot().generation_ready is True


def test_teaching_image_api_registers_artifact_and_bumps_revision(
    tmp_path: Path, monkeypatch
) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(main, "PROJECTS_DIR", runtime / "projects")
    project = storage.ensure_project("phase2c-api")
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images,
        "_require_generation_context",
        lambda: (8188, record, workflow),
    )
    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda _plan, _port, _maximum: (_png(), "d4e5f6a7"),
    )
    response = TestClient(app).post(
        "/api/projects/phase2c-api/media/teaching-image?expected_revision=0",
        json=_request().model_dump(mode="json", by_alias=True),
    )
    assert response.status_code == 200
    assert response.json()["schema"] == "hanclassstudio.verified_image_artifact.v1"
    manifest = json.loads((project / "assets/data/asset_manifest.json").read_text())
    assert manifest["images"][0]["verified_image_artifact"]["artifact_id"] == response.json()["artifact_id"]
    assert storage.project_revision("phase2c-api") == 1
