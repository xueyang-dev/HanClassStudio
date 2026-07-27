from __future__ import annotations

import json
from pathlib import Path

import pytest
from hcs_api import teaching_image_ablation as ablation
from hcs_api.comfyui_teaching_image import TeachingImageError
from hcs_api.models import TeachingImageProvenance, VerifiedImageArtifact

ROOT = Path(__file__).resolve().parents[3]
SPEC_PATH = ROOT / "benchmarks/phase2c1/sd15-ablation.v1.json"


def _identity(checked_at: str = "2026-07-27T00:00:00+00:00") -> ablation.BenchmarkObservedIdentity:
    fixed = ablation._expected_fixed_identity()
    return ablation.BenchmarkObservedIdentity(
        **fixed.model_dump(),
        runtime_installation_identity="a" * 64,
        runtime_process_identity="b" * 64,
        runtime_port=8188,
        model_installation_identity="c" * 64,
        checked_at=checked_at,
    )


def _artifact(asset_id: str, seed: int) -> VerifiedImageArtifact:
    provenance = TeachingImageProvenance(
        runtime_version="0.28.0",
        runtime_source_commit="700821e1364eaab0e8f21c538a2131719fec57bf",
        runtime_installation_identity="a" * 64,
        runtime_process_identity="b" * 64,
        runtime_port=8188,
        model_package_id="hcs.sd15-teaching-illustration-fp16",
        model_version="1.5-fp16-emaonly",
        model_manifest_sha256="1" * 64,
        model_sha256="e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916",
        model_installation_identity="c" * 64,
        workflow_pack_id="hcs.teaching-illustration-sd15-core",
        workflow_version="1.0.0",
        workflow_pack_sha256="e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e",
        request_sha256="2" * 64,
        execution_plan_sha256="3" * 64,
        prompt_profile_id="soft-flat-educational-v1",
        positive_prompt="fixed positive prompt",
        negative_prompt="text, letters, words",
        seed=seed,
        steps=20,
        cfg=7.0,
        sampler_name="euler",
        scheduler="normal",
        denoise=1.0,
        output_prefix="hcs_" + "4" * 20 + "_" + "5" * 12,
        prompt_id="11111111-1111-4111-8111-111111111111",
        source_trace=["ablation:phase2c1-sd15-ablation"],
    )
    return VerifiedImageArtifact(
        artifact_id="img-" + "6" * 24,
        asset_id=asset_id,
        path=f"assets/images/{asset_id}.png",
        width=512,
        height=384,
        size_bytes=100,
        sha256="7" * 64,
        provenance_ref=f"assets/data/image-provenance/{asset_id}.json",
        provenance_sha256="8" * 64,
        provenance=provenance,
    )


def _checks(artifact: VerifiedImageArtifact) -> ablation.AblationTechnicalCheck:
    return ablation.AblationTechnicalCheck(
        image_path=artifact.path,
        provenance_path=artifact.provenance_ref,
        width=artifact.width,
        height=artifact.height,
        image_size_bytes=artifact.size_bytes,
        image_sha256=artifact.sha256,
        provenance_sha256=artifact.provenance_sha256,
        manifest_asset_id=artifact.asset_id,
        request_sha256="2" * 64,
        execution_plan_sha256="3" * 64,
        duration_seconds=0.1,
        visual_precheck=ablation.AblationVisualPrecheck(
            status="passed", blank_like=False, near_solid=False, distinct_colors=10, sampled_pixels=10
        ),
        checks=["fixture"],
    )


def test_spec_has_exactly_54_fixed_jobs_and_three_named_configs() -> None:
    spec = ablation.load_ablation_spec(SPEC_PATH)
    assert len(spec.cases) == 6
    assert [config.config_id for config in spec.configurations] == ["A", "B", "C"]
    assert sum(len(case.seeds) for case in spec.cases) * len(spec.configurations) == 54
    assert spec.configurations[1].sampler_name == "dpmpp_2m"
    assert spec.configurations[2].prompt_profile_id == "ablation-clean-modern-v1"


def test_visual_precheck_flags_uniform_png(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeImage:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def convert(self, _mode):
            return self

        def thumbnail(self, _size):
            return None

        def getdata(self):
            return [(1, 1, 1)] * 4

    monkeypatch.setattr(ablation.Image, "open", lambda *_args: FakeImage())
    result = ablation._visual_precheck(b"fixture")
    assert result.blank_like is True
    assert result.near_solid is True
    assert result.status == "warning"


def test_runner_continues_and_retries_completed_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed = _identity()
    monkeypatch.setattr(ablation, "_capture_identity", lambda: observed)
    calls: list[str] = []
    fail_once = True

    def fake_generate(_project_dir: Path, request):
        nonlocal fail_once
        calls.append(request.asset_id)
        if request.asset_id.startswith("abl-obj_apple_01-A") and fail_once:
            raise TeachingImageError("generation_failed", "fixture failure")
        return _artifact(request.asset_id, request.seed)

    monkeypatch.setattr(ablation, "generate_teaching_image", fake_generate)
    monkeypatch.setattr(ablation, "_technical_check", lambda *_args: _checks(_args[4]))
    output = tmp_path / "run"
    state = ablation.run_ablation(
        SPEC_PATH,
        output,
        case_ids=["obj_apple_01"],
        config_ids=["A", "B", "C"],
        max_attempts=1,
    )
    assert len(state.results) == 9
    assert state.results["obj_apple_01@A@260101"].status == "failed"
    assert state.results["obj_apple_01@B@260101"].status == "succeeded"
    fail_once = False
    resumed = ablation.run_ablation(
        SPEC_PATH,
        output,
        case_ids=["obj_apple_01"],
        config_ids=["A", "B", "C"],
        max_attempts=1,
    )
    assert all(result.status == "succeeded" for result in resumed.results.values())
    assert len(calls) == 12
    again = ablation.run_ablation(
        SPEC_PATH,
        output,
        case_ids=["obj_apple_01"],
        config_ids=["A", "B", "C"],
        max_attempts=1,
    )
    assert again.status == "completed"
    assert len(calls) == 12


def test_identity_change_blocks_existing_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _identity()
    second = _identity()
    second.runtime_process_identity = "d" * 64
    captures = iter([first, second])
    monkeypatch.setattr(ablation, "_capture_identity", lambda: next(captures))
    with pytest.raises(ablation.BenchmarkBlockedError, match="identity"):
        ablation.run_ablation(SPEC_PATH, tmp_path / "run", case_ids=["obj_apple_01"], config_ids=["A"], max_attempts=1)
    state = json.loads((tmp_path / "run/run-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "blocked"
    assert state["block"]["code"] == "ablation_identity_changed"


def test_review_record_stays_pending_until_all_scores_and_decision_exist() -> None:
    pending = ablation.AblationReviewRecord(
        review_key="obj_apple_01@A@260101",
        case_id="obj_apple_01",
        config_id="A",
        seed=260101,
        artifact_id="img-" + "6" * 24,
    )
    assert pending.review_state == "pending_review"
    payload = pending.model_dump()
    payload["review_state"] = "reviewed"
    with pytest.raises(ValueError, match="every rating"):
        ablation.AblationReviewRecord.model_validate(payload)
