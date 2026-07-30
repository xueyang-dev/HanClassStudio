"""Production-cutover contracts for the State-Evidence presentation path."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import hcs_api.pipeline as pipeline
import hcs_api.state_evidence_kernel as kernel
import hcs_api.storage as storage
from hcs_api.blueprint_compatibility import (
    _fingerprint,
    adapt_canonical_presentation_blueprint,
    build_legacy_blueprint_provenance,
    build_legacy_component_mapping,
)
from hcs_api.evidence_alignment import check_evidence_alignment
from hcs_api.main import app
from hcs_api.models import (
    ActivityPlan,
    AssetManifest,
    EvidenceAlignmentReport,
    EvidencePlan,
    EvidenceSpec,
    LearningActivity,
    LearningGoal,
    LearningStatePlan,
    LanguageItem,
    LessonProfile,
    ProviderSettings,
    QualityReport,
    SourceMaterial,
    SourcePage,
    TextBlock,
)
from hcs_api.presentation_blueprint import compile_canonical_presentation
from hcs_api.presentation_content import attach_content_references, build_presentation_content_plan
from hcs_api.renderer import render_lesson


def _configure_runtime(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(storage, "PROVIDER_SETTINGS_PATH", runtime / "config" / "provider_settings.json")


def _seed_project(project_id: str) -> Path:
    root = storage.ensure_project(project_id)
    storage.write_model(
        project_id,
        "source_material.json",
        SourceMaterial(
            source_type="pdf",
            original_filename=f"{project_id}.pdf",
            pages=[SourcePage(
                page_number=1,
                title="混合课：词汇与对话",
                text_blocks=[TextBlock(id="fixture", text="词汇 你好 谢谢\nA：你好！\nB：谢谢！")],
            )],
        ),
    )
    storage.write_model(project_id, "lesson_profile.json", LessonProfile(lesson_title="你好"))
    storage.set_profile_state(project_id, "confirmed")
    storage.bump_project_revision(project_id)
    return root


def test_full_pipeline_uses_canonical_production_and_never_direct_source_to_slides(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    project_id = "production-cutover"
    root = _seed_project(project_id)

    def direct_source_to_slides_forbidden(*_args, **_kwargs):
        raise AssertionError("direct Source-to-Slides generator was called")

    monkeypatch.setattr(pipeline, "generate_lesson_blueprint", direct_source_to_slides_forbidden)
    monkeypatch.setattr(pipeline, "build_blueprint", direct_source_to_slides_forbidden)
    monkeypatch.setattr(pipeline, "build_legacy_diagnostic_blueprint", direct_source_to_slides_forbidden)

    state = pipeline.run_full_pipeline(project_id, root, ProviderSettings())

    assert state.status == "rendered"
    required = (
        "learning/learning_state_plan.json",
        "learning/evidence_plan.json",
        "learning/activity_plan.json",
        "quality/evidence_alignment_report.json",
        "presentation/presentation_content_plan.json",
        "presentation/presentation_media_request_plan.json",
        "presentation/abstract_activity_bindings.json",
        "presentation/presentation_blueprint.json",
        "quality/presentation_content_report.json",
        "quality/presentation_media_request_report.json",
        "quality/presentation_shadow_report.json",
        "quality/production_presentation_eligibility_report.json",
        "presentation/presentation_teacher_plan.json",
        "presentation/legacy_component_mapping.json",
        "presentation/legacy_blueprint_provenance.json",
        "quality/presentation_asset_reconciliation_report.json",
        "blueprints/lesson_blueprint.json",
        "courseware/lesson.html",
    )
    assert all((root / path).is_file() for path in required)
    assert state.lesson_blueprint is not None
    assert state.lesson_blueprint.artifact_role == "legacy_compatibility"
    assert storage.latest_export_path(project_id) is not None
    media_plan = storage.read_json(project_id, "presentation/presentation_media_request_plan.json")
    assert media_plan["generation_strategy"] == "production_request_identity"

    learning_payload = storage.read_json(project_id, "learning/learning_state_plan.json")
    assert isinstance(learning_payload, dict)
    learning_payload["cutover_test_revision"] = "changed-upstream"
    storage.write_json(project_id, "learning/learning_state_plan.json", learning_payload)
    stale = storage.get_project_state(project_id).stale_state
    assert {"presentation", "media", "render", "quality", "delivery"}.issubset(stale.stale_stages)
    assert not pipeline.production_blueprint_stage_is_current(project_id)


def test_full_pipeline_honors_optional_release_quality_blockers(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    project_id = "blocked-optional-full-pipeline"
    root = _seed_project(project_id)
    render_and_check = pipeline.render_and_check

    def render_with_blocked_review(*args, **kwargs):
        report = render_and_check(*args, **kwargs)
        storage.write_json(
            project_id,
            "quality/courseware_review_report.json",
            {"state": "blocked", "blocking": ["teacher-channel review failed"]},
        )
        return report

    monkeypatch.setattr(pipeline, "render_and_check", render_with_blocked_review)

    state = pipeline.run_full_pipeline(project_id, root, ProviderSettings())

    assert state.gate_summary.overall_state == "blocked"
    assert "teacher-channel review failed" in " ".join(state.gate_summary.blocking_reasons)
    assert storage.latest_export_path(project_id) is None


def test_alignment_blocked_stops_legacy_media_render_and_export(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    project_id = "blocked-alignment-cutover"
    root = _seed_project(project_id)
    original_build_kernel = kernel.build_full_kernel

    def blocked_kernel(*args, **kwargs):
        state_plan, evidence_plan, activity_plan, _ = original_build_kernel(*args, **kwargs)
        return (
            state_plan,
            evidence_plan,
            activity_plan,
            EvidenceAlignmentReport(state="blocked", blocking=["fixture alignment block"]),
        )

    monkeypatch.setattr(kernel, "build_full_kernel", blocked_kernel)
    pipeline.run_full_pipeline(project_id, root, ProviderSettings())

    assert storage.read_json(project_id, "quality/evidence_alignment_report.json")["state"] == "blocked"
    assert storage.read_json(project_id, "quality/kernel_revision_plan.json")["state"] == "blocked"
    assert not (root / "blueprints/lesson_blueprint.json").exists()
    assert not (root / "assets/data/asset_manifest.json").exists()
    assert not (root / "courseware/lesson.html").exists()
    assert storage.latest_export_path(project_id) is None


def test_adapter_provenance_is_deterministic_and_student_payload_is_trace_free(tmp_path: Path) -> None:
    goal = LearningGoal(
        id="goal_greeting",
        description="Recognize the approved greeting.",
        skill_focus="recognition",
        target_language=["你好"],
    )
    evidence = EvidenceSpec(
        id="evidence_greeting",
        goal_id=goal.id,
        evidence_type="deterministic_choice",
        collection_method="learner_response",
        target_items=["你好"],
    )
    activity = LearningActivity(
        id="activity_greeting",
        evidence_ids=[evidence.id],
        activity_type="scene_choice",
        output_type="selection",
        learner_action="Choose the approved greeting.",
    )
    state = LearningStatePlan(lesson_title="你好", learning_goals=[goal])
    evidence_plan = EvidencePlan(evidence_specs=[evidence])
    activity_plan = ActivityPlan(activities=[activity])
    alignment = check_evidence_alignment(state, evidence_plan, activity_plan)
    bindings, canonical, _ = compile_canonical_presentation(state, evidence_plan, activity_plan, alignment)
    assert canonical is not None
    content, content_report = build_presentation_content_plan(
        state,
        evidence_plan,
        activity_plan,
        bindings,
        canonical,
        [
            LanguageItem(id="lang_nihao", target_form="你好", scaffold_meaning="hello"),
            LanguageItem(id="lang_ninhao", target_form="您好", scaffold_meaning="hello (polite)"),
        ],
    )
    assert content_report.state != "blocked"
    canonical = attach_content_references(canonical, content)

    production_legacy = adapt_canonical_presentation_blueprint(canonical, content)
    repeated_legacy = adapt_canonical_presentation_blueprint(canonical, content)
    mapping = build_legacy_component_mapping(canonical, production_legacy, content)
    provenance = build_legacy_blueprint_provenance(canonical, production_legacy, mapping)

    assert production_legacy.model_dump(mode="json") == repeated_legacy.model_dump(mode="json")
    assert mapping.state == "pass"
    trace = mapping.mappings[0]
    assert trace.presentation_unit_id and trace.binding_id and trace.activity_id
    assert trace.evidence_ids == [evidence.id]
    assert trace.legacy_slide_id and trace.legacy_component_id
    assert provenance.legacy_blueprint_fingerprint == _fingerprint(production_legacy)
    assert provenance.canonical_blueprint_fingerprint == _fingerprint(canonical)

    diagnostic_legacy = adapt_canonical_presentation_blueprint(
        canonical,
        content,
        include_diagnostic_trace=True,
    )
    assert "_shadow_trace" in diagnostic_legacy.slides[0].components[0].data
    html_path = render_lesson(
        tmp_path,
        LessonProfile(lesson_title="你好"),
        production_legacy,
        AssetManifest(),
        QualityReport(),
        render_mode="classroom",
    )
    html = html_path.read_text(encoding="utf-8")
    assert "_shadow_trace" not in html
    assert "data-shadow-" not in html
    lesson_data = json.loads(html.split('id="lesson-data">', 1)[1].split("</script>", 1)[0])
    serialized_components = json.dumps(lesson_data["blueprint"]["slides"], ensure_ascii=False)
    assert "evidence_id" not in serialized_components
    assert "binding_id" not in serialized_components

    debug_html = render_lesson(
        tmp_path / "debug",
        LessonProfile(lesson_title="你好"),
        diagnostic_legacy,
        AssetManifest(),
        QualityReport(),
        render_mode="debug",
    ).read_text(encoding="utf-8")
    assert "_shadow_trace" not in debug_html
    assert "data-shadow-" not in debug_html


def test_blueprint_api_runs_kernel_and_rejects_legacy_write_path(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(__import__("hcs_api.main", fromlist=["PROJECTS_DIR"]), "PROJECTS_DIR", tmp_path / "runtime" / "projects")
    project_id = "blueprint-api-cutover"
    _seed_project(project_id)
    calls = {"kernel": 0}
    original_build_kernel = kernel.build_full_kernel

    def spy_kernel(*args, **kwargs):
        calls["kernel"] += 1
        return original_build_kernel(*args, **kwargs)

    monkeypatch.setattr(kernel, "build_full_kernel", spy_kernel)
    monkeypatch.setattr(pipeline, "generate_lesson_blueprint", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("legacy generator called")))
    monkeypatch.setattr(pipeline, "build_legacy_diagnostic_blueprint", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("legacy builder called")))
    client = TestClient(app)

    response = client.post(f"/api/projects/{project_id}/blueprint")
    assert response.status_code == 200, response.text
    assert calls["kernel"] == 1
    assert response.json()["lesson_blueprint"]["artifact_role"] == "legacy_compatibility"
    assert client.put(
        f"/api/projects/{project_id}/blueprint",
        json={"lesson_title": "手改", "slides": []},
    ).json()["detail"]["code"] == "legacy_blueprint_read_only"


def test_blueprint_api_blocks_ineligible_source_without_shrinkage_or_fallback(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(__import__("hcs_api.main", fromlist=["PROJECTS_DIR"]), "PROJECTS_DIR", tmp_path / "runtime" / "projects")
    project_id = "ineligible-blueprint-api"
    storage.ensure_project(project_id)
    storage.write_model(
        project_id,
        "source_material.json",
        SourceMaterial(
            source_type="pdf",
            original_filename="unreadable.pdf",
            pages=[SourcePage(
                page_number=1,
                title="普通资料",
                text_blocks=[TextBlock(id="fixture", text="OCR noise 123 !!!")],
            )],
        ),
    )
    storage.write_model(project_id, "lesson_profile.json", LessonProfile(lesson_title="普通资料"))
    storage.set_profile_state(project_id, "confirmed")

    response = TestClient(app).post(f"/api/projects/{project_id}/blueprint")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "production_presentation_eligibility_blocked"
    assert "PRODUCTION_GOAL_COVERAGE_INCOMPLETE" in detail["error_codes"]
    root = storage.project_dir(project_id)
    assert not (root / "blueprints/lesson_blueprint.json").exists()
    assert storage.read_json(project_id, "quality/production_presentation_eligibility_report.json")["state"] == "blocked"


def test_stale_state_matrix_invalidates_canonical_and_delivery_downstream(tmp_path, monkeypatch) -> None:
    _configure_runtime(tmp_path, monkeypatch)
    project_id = "stale-cutover"
    storage.ensure_project(project_id)
    all_stages = {"profile", "learning", "design", "presentation", "media", "render", "quality", "delivery"}
    expected = {
        "source": {"profile", "learning", "design", "presentation", "media", "render", "quality", "delivery"},
        "profile": {"learning", "design", "presentation", "media", "render", "quality", "delivery"},
        "learning": {"presentation", "media", "render", "quality", "delivery"},
        "design": {"presentation", "media", "render", "quality", "delivery"},
    }
    for dependency, stages in expected.items():
        storage.clear_stale_state(project_id, stages=all_stages)
        storage.invalidate_downstream(project_id, dependency, f"{dependency} changed")
        stale = storage.read_json(project_id, "assets/data/stale_state.json")
        assert set(stale["stale_stages"]) == stages
