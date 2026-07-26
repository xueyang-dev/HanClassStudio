from __future__ import annotations

import json
from pathlib import Path

import pytest
from hcs_api import teaching_image_benchmark as benchmark
from hcs_api.comfyui_teaching_image import TeachingImageError
from hcs_api.models import TeachingImageProvenance, VerifiedImageArtifact

ROOT = Path(__file__).resolve().parents[3]
SPEC_PATH = ROOT / "benchmarks/phase2c1/cases.v1.json"


def _identity(checked_at: str = "2026-07-27T00:00:00+00:00") -> benchmark.BenchmarkObservedIdentity:
    fixed = benchmark._expected_fixed_identity()
    return benchmark.BenchmarkObservedIdentity(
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
        source_trace=[f"case:{asset_id}"],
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


def _checks(artifact: VerifiedImageArtifact) -> benchmark.BenchmarkTechnicalCheck:
    return benchmark.BenchmarkTechnicalCheck(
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
        checks=["fixture"],
    )


def test_benchmark_spec_has_fixed_identity_and_all_required_categories() -> None:
    spec = benchmark.load_benchmark_spec(SPEC_PATH)
    assert len(spec.cases) == 25
    assert {case.category for case in spec.cases} == benchmark._REQUIRED_CATEGORIES
    assert all(case.prompt.startswith("subject: ") for case in spec.cases)
    assert all(case.negative_prompt == spec.negative_prompt for case in spec.cases)


def test_execution_identity_ignores_check_timestamp_but_not_runtime_process() -> None:
    assert benchmark._same_execution_identity(_identity(), _identity("later"))
    changed = _identity()
    changed.runtime_process_identity = "d" * 64
    assert not benchmark._same_execution_identity(_identity(), changed)


def test_run_continues_after_one_case_failure_and_resumes_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = benchmark.load_benchmark_spec(SPEC_PATH)
    selected = [spec.cases[0].case_id, spec.cases[1].case_id]
    observed = _identity()
    monkeypatch.setattr(benchmark, "_capture_identity", lambda: observed)
    calls: list[str] = []
    fail_apple = True

    def fake_generate(project_dir: Path, request):
        nonlocal fail_apple
        calls.append(request.asset_id)
        if request.asset_id.startswith("bmk-obj_apple") and fail_apple:
            raise TeachingImageError("generation_failed", "fixture failure")
        return _artifact(request.asset_id, request.seed)

    monkeypatch.setattr(benchmark, "generate_teaching_image", fake_generate)
    monkeypatch.setattr(benchmark, "_technical_check", lambda *_args: _checks(_args[3]))
    output = tmp_path / "run"
    state = benchmark.run_benchmark(SPEC_PATH, output, case_ids=selected, max_attempts=1)
    assert state.status == "completed"
    assert state.results[f"{selected[0]}@260101"].status == "failed"
    assert state.results[f"{selected[1]}@260102"].status == "succeeded"
    assert len(calls) == 2

    fail_apple = False
    resumed = benchmark.run_benchmark(SPEC_PATH, output, case_ids=selected, max_attempts=1)
    assert resumed.status == "completed"
    assert resumed.results[f"{selected[0]}@260101"].status == "succeeded"
    assert len(calls) == 3

    idempotent = benchmark.run_benchmark(SPEC_PATH, output, case_ids=selected, max_attempts=1)
    assert idempotent.status == "completed"
    assert len(calls) == 3


def test_identity_change_blocks_unfinished_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    observed = _identity()
    changed = _identity()
    changed.runtime_process_identity = "d" * 64
    captures = iter([observed, changed])
    monkeypatch.setattr(benchmark, "_capture_identity", lambda: next(captures))
    with pytest.raises(benchmark.BenchmarkBlockedError, match="identity"):
        benchmark.run_benchmark(
            SPEC_PATH,
            tmp_path / "run",
            case_ids=["obj_apple_01"],
            max_attempts=1,
        )
    state = benchmark.BenchmarkRunState.model_validate(
        json.loads((tmp_path / "run/run-state.json").read_text(encoding="utf-8"))
    )
    assert state.status == "blocked"
    assert state.block and state.block.code == "benchmark_identity_changed"


def test_teacher_review_defaults_are_empty_and_reviewed_requires_all_fields() -> None:
    pending = benchmark.TeacherReviewRecord(
        case_key="obj_apple_01@260101",
        case_id="obj_apple_01",
        seed=260101,
        artifact_id="img-" + "6" * 24,
    )
    assert pending.review_state == "pending_review"
    assert pending.goal_relevance is None
    with pytest.raises(ValueError, match="all teacher ratings"):
        reviewed_payload = pending.model_dump()
        reviewed_payload["review_state"] = "reviewed"
        benchmark.TeacherReviewRecord.model_validate(reviewed_payload)


def test_report_does_not_infer_teacher_conclusions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    observed = _identity()
    monkeypatch.setattr(benchmark, "_capture_identity", lambda: observed)
    artifact = _artifact("bmk-obj_apple_01-260101", 260101)
    monkeypatch.setattr(benchmark, "generate_teaching_image", lambda *_args: artifact)
    monkeypatch.setattr(benchmark, "_technical_check", lambda *_args: _checks(artifact))
    state = benchmark.run_benchmark(
        SPEC_PATH,
        tmp_path / "run",
        case_ids=["obj_apple_01"],
        max_attempts=1,
    )
    assert state.status == "completed"
    report = benchmark.aggregate_benchmark(SPEC_PATH, tmp_path / "run")
    assert report["technical_success_rate"] == 1.0
    assert report["teacher_review"]["conclusion"] is None
    assert report["teacher_review"]["records_pending_without_teacher"] == 1
    assert report["teacher_review"]["failure_label_frequency"] == {}
