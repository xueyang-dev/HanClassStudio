from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import hcs_api.comfyui_teaching_image as images
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from hcs_api import main, storage
from hcs_api.comfyui_model import (
    MODEL_MANIFEST_SHA256,
    WORKFLOW_PACK_SHA256,
    ModelFileIdentity,
    ModelInstallationRecord,
    load_workflow_pack,
)
from hcs_api.comfyui_runtime import RuntimeDirectoryIdentity, RuntimeHealthSnapshot
from hcs_api.main import app
from pydantic import ValidationError


@pytest.fixture(autouse=True)
def _compatible_machine(monkeypatch) -> None:
    snapshot = SimpleNamespace(
        status="compatible_limited",
        model_compatible=True,
        contract_sha256="493723bacabef0edf3b1fef69862c8fb1a9635cbf1729bbfe96cfe4e2a4662b8",
        reasons=[],
    )
    monkeypatch.setattr(
        images,
        "MACHINE_COMPATIBILITY_SNAPSHOT",
        lambda **_kwargs: snapshot,
    )
    monkeypatch.setattr(images, "COMPATIBILITY_GUARD", lambda _action: snapshot)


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
            actual_port=8188,
            process_identity="c" * 64,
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
    assert plan.runtime_port == 8188
    assert plan.runtime_process_identity == "c" * 64
    retry = images.compile_teaching_image_request(
        _request(),
        model_record=_record(),
        workflow=load_workflow_pack(),
    )
    assert retry.output_prefix != plan.output_prefix
    assert retry.execution_plan_sha256 != plan.execution_plan_sha256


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


def test_executor_binds_history_to_exact_job_graph_client_and_output(
    monkeypatch,
) -> None:
    _ready_runtime(monkeypatch)
    plan = images.compile_teaching_image_request(
        _request(), model_record=_record(), workflow=load_workflow_pack()
    )
    submitted: dict[str, object] = {}
    viewed: list[str] = []

    def fake_json(_port, method, path, **kwargs):
        if path == "/prompt":
            submitted.update(kwargs["payload"])
            return {"prompt_id": submitted["prompt_id"], "node_errors": {}}
        prompt_id = submitted["prompt_id"]
        assert method == "GET"
        assert path == f"/history/{prompt_id}"
        return {
            prompt_id: {
                "status": {"status_str": "success", "completed": True},
                "prompt": [
                    1,
                    prompt_id,
                    submitted["prompt"],
                    {"client_id": submitted["client_id"]},
                    ["7"],
                ],
                "outputs": {
                    "7": {
                        "images": [
                            {
                                "filename": f"{plan.output_prefix}_00001_.png",
                                "subfolder": "",
                                "type": "output",
                            }
                        ]
                    }
                },
            }
        }

    monkeypatch.setattr(images, "_http_json", fake_json)
    monkeypatch.setattr(
        images,
        "_http_image",
        lambda _port, query, _maximum: viewed.append(query) or _png(),
    )
    payload, prompt_id = images._execute_fixed_plan(
        plan, 8188, 16 * 1024**2
    )
    assert payload == _png()
    assert prompt_id == submitted["prompt_id"]
    assert submitted["prompt"] == images._fixed_graph(plan)
    assert len(viewed) == 1


@pytest.mark.parametrize(
    "mismatch",
    ["client", "graph", "prior_output", "path_traversal"],
)
def test_executor_rejects_mismatched_history_and_cancels_only_its_job(
    monkeypatch, mismatch: str
) -> None:
    _ready_runtime(monkeypatch)
    plan = images.compile_teaching_image_request(
        _request(), model_record=_record(), workflow=load_workflow_pack()
    )
    submitted: dict[str, object] = {}
    cancelled: list[str] = []
    fetched: list[str] = []

    def fake_json(_port, method, path, **kwargs):
        if path == "/prompt":
            submitted.update(kwargs["payload"])
            return {"prompt_id": submitted["prompt_id"], "node_errors": {}}
        prompt_id = submitted["prompt_id"]
        if method == "POST":
            cancelled.append(path)
            return {"cancelled": False}
        filename = f"{plan.output_prefix}_00001_.png"
        if mismatch == "prior_output":
            filename = "hcs_00000000000000000000_000000000000_00001_.png"
        elif mismatch == "path_traversal":
            filename = f"../{filename}"
        return {
            prompt_id: {
                "status": {"status_str": "success", "completed": True},
                "prompt": [
                    1,
                    prompt_id,
                    (
                        {"1": {"class_type": "prior-graph", "inputs": {}}}
                        if mismatch == "graph"
                        else submitted["prompt"]
                    ),
                    {
                        "client_id": (
                            "prior-client"
                            if mismatch == "client"
                            else submitted["client_id"]
                        )
                    },
                    ["7"],
                ],
                "outputs": {
                    "7": {
                        "images": [
                            {
                                "filename": filename,
                                "subfolder": "",
                                "type": "output",
                            }
                        ]
                    }
                },
            }
        }

    monkeypatch.setattr(images, "_http_json", fake_json)
    monkeypatch.setattr(
        images,
        "_http_image",
        lambda *_args: fetched.append("called") or _png(),
    )
    with pytest.raises(images.TeachingImageError) as error:
        images._execute_fixed_plan(plan, 8188, 16 * 1024**2)
    assert error.value.code == "generation_failed"
    assert cancelled == [f"/api/jobs/{submitted['prompt_id']}/cancel"]
    assert fetched == []


def test_timeout_cancels_target_and_never_publishes_late_result(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(images, "_GENERATION_TIMEOUT_SECONDS", 0)
    submitted: dict[str, object] = {}
    cancelled: list[str] = []

    def fake_json(_port, method, path, **kwargs):
        if path == "/prompt":
            submitted.update(kwargs["payload"])
            return {"prompt_id": submitted["prompt_id"], "node_errors": {}}
        if method == "POST":
            cancelled.append(path)
            return {"cancelled": True}
        return {}

    monkeypatch.setattr(images, "_http_json", fake_json)
    with pytest.raises(images.TeachingImageError) as error:
        images.generate_teaching_image(project, _request())
    assert error.value.code == "generation_timeout"
    assert cancelled == [f"/api/jobs/{submitted['prompt_id']}/cancel"]
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert not (project / "assets/images").exists()


def test_runtime_process_change_rejects_valid_png_before_publication(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    process = {"identity": "c" * 64}
    monkeypatch.setattr(
        images,
        "runtime_snapshot",
        lambda **_kwargs: SimpleNamespace(
            runtime_ready=True,
            installed=True,
            version="0.28.0",
            source_commit="700821e1364eaab0e8f21c538a2131719fec57bf",
            actual_port=8188,
            process_identity=process["identity"],
        ),
    )
    monkeypatch.setattr(images, "runtime_installation_identity", lambda: "a" * 64)
    monkeypatch.setattr(images, "model_installation_identity", lambda _record: "b" * 64)
    monkeypatch.setattr(
        images, "validate_model_installation", lambda **_kwargs: record
    )
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )

    def replace_runtime(_plan, _port, _maximum):
        process["identity"] = "d" * 64
        return _png(), "current-job"

    monkeypatch.setattr(images, "IMAGE_EXECUTOR", replace_runtime)
    with pytest.raises(images.TeachingImageError) as error:
        images.generate_teaching_image(project, _request())
    assert error.value.code == "generation_identity_mismatch"
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert not (project / "assets/images").exists()


def test_machine_change_rejects_valid_png_before_publication(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    allowed = {"value": True}
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )

    def compatibility_guard(_action):
        if not allowed["value"]:
            raise images.LocalImageCompatibilityError(
                "machine_incompatible", "fixture compatibility changed"
            )

    def finish_after_machine_change(_plan, _port, _maximum):
        allowed["value"] = False
        return _png(), "current-job"

    monkeypatch.setattr(images, "COMPATIBILITY_GUARD", compatibility_guard)
    monkeypatch.setattr(
        images, "IMAGE_EXECUTOR", finish_after_machine_change
    )
    with pytest.raises(images.TeachingImageError) as error:
        images.generate_teaching_image(project, _request())
    assert error.value.code == "machine_incompatible"
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert not (project / "assets/images").exists()


def test_machine_change_at_final_manifest_boundary_rolls_back_files(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    allowed = {"value": True}
    callbacks = 0
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(
        images, "validate_model_installation", lambda **_kwargs: record
    )
    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda _plan, _port, _maximum: (
            _png(),
            "123e4567-e89b-12d3-a456-426614174000",
        ),
    )

    def compatibility_guard(_action):
        if not allowed["value"]:
            raise images.LocalImageCompatibilityError(
                "machine_incompatible", "fixture changed before manifest publish"
            )

    def before_publication() -> None:
        nonlocal callbacks
        callbacks += 1
        if callbacks == 3:
            allowed["value"] = False

    monkeypatch.setattr(images, "COMPATIBILITY_GUARD", compatibility_guard)

    with pytest.raises(images.TeachingImageError) as error:
        images.generate_teaching_image(
            project,
            _request(),
            before_publication=before_publication,
        )

    assert error.value.code == "machine_incompatible"
    assert callbacks == 3
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert list(project.rglob("*.png")) == []
    assert list(project.rglob("*.provenance.json")) == []


def test_invalid_png_and_manifest_failure_leave_no_partial_artifact_then_retry(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
    )
    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda _plan, _port, _maximum: (b"not a png", "bad-image-job"),
    )
    with pytest.raises(images.TeachingImageError) as invalid:
        images.generate_teaching_image(project, _request())
    assert invalid.value.code == "image_format_invalid"
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert not (project / "assets/images").exists()

    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda _plan, _port, _maximum: (
            _png(),
            "22222222-2222-4222-8222-222222222222",
        ),
    )
    original_write_manifest = images._write_manifest

    def fail_manifest(_path, _manifest):
        raise images.TeachingImageError(
            "manifest_registration_failed", "simulated manifest failure"
        )

    monkeypatch.setattr(images, "_write_manifest", fail_manifest)
    with pytest.raises(images.TeachingImageError) as failed:
        images.generate_teaching_image(project, _request())
    assert failed.value.code == "manifest_registration_failed"
    assert list(project.rglob("*.png")) == []
    assert list(project.rglob("*.provenance.json")) == []
    assert not (project / "assets/data/asset_manifest.json").exists()

    monkeypatch.setattr(images, "_write_manifest", original_write_manifest)
    artifact = images.generate_teaching_image(project, _request())
    assert (project / artifact.path).is_file()
    assert (project / artifact.provenance_ref).is_file()


def test_generation_rejects_malformed_or_linked_manifest_before_execution(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        images,
        "IMAGE_EXECUTOR",
        lambda *_args: pytest.fail("executor must not run for an unsafe Manifest"),
    )
    malformed = tmp_path / "malformed"
    (malformed / "assets/data").mkdir(parents=True)
    (malformed / "assets/data/asset_manifest.json").write_text("{")
    with pytest.raises(images.TeachingImageError) as invalid:
        images.generate_teaching_image(malformed, _request())
    assert invalid.value.code == "manifest_invalid"

    linked = tmp_path / "linked"
    (linked / "assets/data").mkdir(parents=True)
    outside = tmp_path / "outside-manifest.json"
    outside.write_text("{}")
    (linked / "assets/data/asset_manifest.json").symlink_to(outside)
    with pytest.raises(images.TeachingImageError) as unsafe:
        images.generate_teaching_image(linked, _request())
    assert unsafe.value.code == "project_identity_mismatch"
    assert outside.read_text() == "{}"


def test_concurrent_generations_preserve_both_manifest_entries_and_block_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
    )
    first_running = threading.Event()
    release_first = threading.Event()
    mutation_entered = threading.Event()
    call_lock = threading.Lock()
    calls = 0

    def controlled_executor(plan, _port, _maximum):
        nonlocal calls
        with call_lock:
            calls += 1
            call_number = calls
        if call_number == 1:
            first_running.set()
            assert release_first.wait(timeout=2)
        return (
            _png(),
            (
                "33333333-3333-4333-8333-333333333333"
                if call_number == 1
                else "44444444-4444-4444-8444-444444444444"
            ),
        )

    monkeypatch.setattr(images, "IMAGE_EXECUTOR", controlled_executor)
    second_request = _request().model_copy(
        update={"asset_id": "classroom-farewell", "action": "the students wave goodbye"}
    )

    def mutation() -> None:
        with images.model_generation_guard():
            mutation_entered.set()

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(images.generate_teaching_image, project, _request())
        assert first_running.wait(timeout=2)
        second = pool.submit(
            images.generate_teaching_image, project, second_request
        )
        mutation_future = pool.submit(mutation)
        time.sleep(0.05)
        assert calls == 1
        assert not mutation_entered.is_set()
        release_first.set()
        first.result(timeout=3)
        second.result(timeout=3)
        mutation_future.result(timeout=3)

    saved = json.loads((project / "assets/data/asset_manifest.json").read_text())
    assert {asset["id"] for asset in saved["images"]} == {
        "classroom-greeting",
        "classroom-farewell",
    }
    assert mutation_entered.is_set()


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
        lambda _plan, _port, _maximum: (
            _png(),
            "11111111-1111-4111-8111-111111111111",
        ),
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
    )
    artifact = images.generate_teaching_image(project, _request())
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
        images.generate_teaching_image(project, _request())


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
    assert snapshot.model_compatible is True
    assert snapshot.model_ready is False
    assert snapshot.workflow_ready is True
    assert snapshot.generation_ready is False


def test_generation_readiness_fails_closed_when_machine_is_unknown(
    monkeypatch,
) -> None:
    unknown = SimpleNamespace(
        status="unknown",
        model_compatible=False,
        contract_sha256="493723bacabef0edf3b1fef69862c8fb1a9635cbf1729bbfe96cfe4e2a4662b8",
        reasons=[
            SimpleNamespace(
                blocking=True,
                message="The MPS backend could not be verified",
            )
        ],
    )
    monkeypatch.setattr(
        images,
        "MACHINE_COMPATIBILITY_SNAPSHOT",
        lambda **_kwargs: unknown,
    )
    monkeypatch.setattr(
        images,
        "runtime_snapshot",
        lambda: SimpleNamespace(installed=True, runtime_ready=True),
    )
    monkeypatch.setattr(
        images,
        "model_snapshot",
        lambda **_kwargs: SimpleNamespace(
            installed=True,
            model_ready=True,
            workflow_ready=True,
            technical_error=None,
        ),
    )
    snapshot = images.generation_capability_snapshot(deep=True)
    assert snapshot.model_compatible is False
    assert snapshot.generation_ready is False
    assert snapshot.technical_error is not None
    assert snapshot.technical_error["code"] == "machine_compatibility_unknown"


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
        lambda _plan, _port, _maximum: (
            _png(),
            "55555555-5555-4555-8555-555555555555",
        ),
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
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


def test_teaching_image_api_serializes_expected_revision_with_generation(
    tmp_path: Path, monkeypatch
) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(main, "PROJECTS_DIR", runtime / "projects")
    storage.ensure_project("phase2c-revision")
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
    )
    first_running = threading.Event()
    release_first = threading.Event()
    calls = 0
    call_lock = threading.Lock()

    def controlled_executor(_plan, _port, _maximum):
        nonlocal calls
        with call_lock:
            calls += 1
            call_number = calls
        if call_number == 1:
            first_running.set()
            assert release_first.wait(timeout=2)
        return _png(), "66666666-6666-4666-8666-666666666666"

    monkeypatch.setattr(images, "IMAGE_EXECUTOR", controlled_executor)
    second_request = _request().model_copy(
        update={"asset_id": "stale-second-request"}
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            main.create_teaching_image,
            "phase2c-revision",
            _request(),
            expected_revision=0,
        )
        assert first_running.wait(timeout=2)
        second = pool.submit(
            main.create_teaching_image,
            "phase2c-revision",
            second_request,
            expected_revision=0,
        )
        release_first.set()
        first.result(timeout=3)
        with pytest.raises(HTTPException) as stale:
            second.result(timeout=3)
    assert stale.value.status_code == 409
    assert stale.value.detail["code"] == "project_revision_conflict"
    assert calls == 1
    assert storage.project_revision("phase2c-revision") == 1


def test_teaching_image_api_rechecks_revision_after_long_execution(
    tmp_path: Path, monkeypatch
) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(main, "PROJECTS_DIR", runtime / "projects")
    project = storage.ensure_project("phase2c-late-revision")
    workflow = load_workflow_pack()
    record = _record()
    _ready_runtime(monkeypatch)
    monkeypatch.setattr(
        images, "_require_generation_context", lambda: (8188, record, workflow)
    )
    monkeypatch.setattr(
        images, "_revalidate_generation_context", lambda _plan: None
    )

    def concurrent_project_mutation(_plan, _port, _maximum):
        storage.bump_project_revision("phase2c-late-revision")
        return _png(), "77777777-7777-4777-8777-777777777777"

    monkeypatch.setattr(images, "IMAGE_EXECUTOR", concurrent_project_mutation)
    response = TestClient(app).post(
        "/api/projects/phase2c-late-revision/media/teaching-image?expected_revision=0",
        json=_request().model_dump(mode="json", by_alias=True),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "project_revision_conflict"
    assert storage.project_revision("phase2c-late-revision") == 1
    assert not (project / "assets/data/asset_manifest.json").exists()
    assert list((project / "assets/images").glob("*.png")) == []
