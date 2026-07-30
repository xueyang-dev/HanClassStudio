from __future__ import annotations

import json
from pathlib import Path

import pytest
from pptx import Presentation
from fastapi.testclient import TestClient

import hcs_api.main as main
import hcs_api.pipeline as pipeline
import hcs_api.storage as storage
from hcs_api.blueprint_compatibility import (
    MODE_ADAPTER_MATRIX,
    PresentationAdapterError,
    adapt_canonical_presentation_blueprint,
    build_legacy_blueprint_provenance,
    build_legacy_component_mapping,
)
from hcs_api.evidence_alignment import check_evidence_alignment
from hcs_api.state_evidence_kernel import build_full_kernel
from hcs_api.models import (
    ActivityPlan,
    AssetManifest,
    EvidencePlan,
    EvidenceSpec,
    LearningActivity,
    LearningGoal,
    LearningStatePlan,
    LessonProfile,
    PresentationBindingPlan,
    QualityReport,
    SourceMaterial,
    SourcePage,
    TextBlock,
    TeachingCandidates,
    ProviderSettings,
)
from hcs_api.media import generate_placeholder_media
from hcs_api.pipeline import write_json, write_model
from hcs_api.presentation_blueprint import compile_canonical_presentation
from hcs_api.presentation_content import attach_content_references, build_presentation_content_plan
from hcs_api.presentation_eligibility import evaluate_production_presentation_eligibility
from hcs_api.presentation_teacher import build_presentation_teacher_plan
from hcs_api.pptx_exporter import export_editable_pptx
from hcs_api.pptx_deck import build_pptx_deck_plan
from hcs_api.renderer import render_lesson


ROUTE_FIXTURES = {
    "greeting_lesson": TeachingCandidates(
        route_hint="greeting_lesson", core_vocabulary=[{"word": "你好"}, {"word": "您好"}],
    ),
    "vocabulary_lesson": TeachingCandidates(
        route_hint="vocabulary_lesson", core_vocabulary=[{"word": "苹果"}, {"word": "香蕉"}],
    ),
    "dialogue_lesson": TeachingCandidates(
        route_hint="dialogue_lesson",
        core_vocabulary=[{"word": "你好"}, {"word": "再见"}],
        dialogue_candidates=[{"speaker": "A", "text": "你好！"}, {"speaker": "B", "text": "再见！"}],
    ),
    "character_lesson": TeachingCandidates(
        route_hint="character_lesson", core_vocabulary=[{"word": "你"}, {"word": "好"}],
        character_candidates=["你", "好"],
    ),
    "grammar_pattern_lesson": TeachingCandidates(
        route_hint="grammar_pattern_lesson", core_vocabulary=[{"word": "学习"}],
        grammar_candidates=[{"pattern": "我在学习中文呢"}],
    ),
    "mixed_lesson": TeachingCandidates(
        route_hint="mixed_lesson", core_vocabulary=[{"word": "你好"}, {"word": "谢谢"}],
        dialogue_candidates=[{"speaker": "A", "text": "你好！"}, {"speaker": "B", "text": "谢谢！"}],
    ),
}


def _compile_route(route: str):
    profile = LessonProfile(lesson_title=f"fixture:{route}")
    state, evidence, activities, alignment = build_full_kernel(
        profile, ROUTE_FIXTURES[route], [], "beginner", "English",
    )
    abstract, canonical, _shadow = compile_canonical_presentation(state, evidence, activities, alignment)
    assert canonical is not None
    content, content_report = build_presentation_content_plan(
        state, evidence, activities, abstract, canonical, [], allow_planned_audio=True,
    )
    canonical = attach_content_references(canonical, content)
    teacher_plan = build_presentation_teacher_plan(canonical, evidence, activities)
    eligibility = evaluate_production_presentation_eligibility(
        state, evidence, activities, canonical, teacher_plan, ROUTE_FIXTURES[route],
    )
    return state, evidence, activities, alignment, canonical, content, content_report, eligibility


@pytest.mark.parametrize("route", tuple(ROUTE_FIXTURES))
def test_supported_routes_preserve_teaching_semantics(route: str) -> None:
    state, evidence, activities, alignment, canonical, content, content_report, eligibility = _compile_route(route)

    assert alignment.state != "blocked"
    assert content_report.state != "blocked"
    assert eligibility.state == "pass"
    assert eligibility.route == route
    assert eligibility.goals_covered is True
    assert eligibility.structural_roles_complete is True
    assert {
        "lesson_opening", "route_preview", "input_modeling", "learner_activity", "consolidation_summary",
    }.issubset({unit.structural_role for unit in canonical.presentation_units})

    learner_units = [unit for unit in canonical.presentation_units if unit.unit_role == "learner_interaction"]
    assert learner_units
    assert all(unit.evidence_ids for unit in learner_units)
    assert all(unit.trace.activity_id == unit.activity_id for unit in learner_units)
    assert all(unit.trace.evidence_ids == unit.evidence_ids for unit in learner_units)

    legacy = adapt_canonical_presentation_blueprint(canonical, content, allow_planned_media=True)
    mapping = build_legacy_component_mapping(canonical, legacy, content)
    assert mapping.state == "pass"
    assert {item.structural_role for item in mapping.mappings}.issuperset({
        "lesson_opening", "route_preview", "input_modeling", "learner_activity", "consolidation_summary",
    })
    internal_titles = {"Listening Choice", "Matching Response", "Guided Response", "Role Play Response"}
    assert not {slide.title for slide in legacy.slides}.intersection(internal_titles)
    deck = build_pptx_deck_plan(legacy)
    assert [slide.traditional_layout for slide in deck.slides[:3]] == [
        "cover_title", "objectives_cards", "single_item_focus",
    ]
    assert deck.slides[-1].traditional_layout == "summary_cards"
    assert all(slide.main_focus or slide.target_text for slide in deck.slides)

    if route == "greeting_lesson":
        assert any("greeting" in goal.description.lower() for goal in state.learning_goals)
        assert {"你好", "您好"}.issubset({item for goal in state.learning_goals for item in goal.target_items})
    elif route == "vocabulary_lesson":
        assert any("vocabulary" in goal.description.lower() for goal in state.learning_goals)
        assert {"苹果", "香蕉"}.issubset(set(content.content_items[0].display_items))
    elif route == "dialogue_lesson":
        assert any(unit.presentation_mode == "role_play_response" for unit in learner_units)
        assert any("A：你好" in text or "B：再见" in text for unit in canonical.presentation_units for text in unit.learner_facing_content)
        assert any(slide.traditional_layout == "dialogue_bubbles" for slide in deck.slides)
    elif route == "character_lesson":
        assert any(unit.presentation_mode == "character_formation" for unit in learner_units)
        assert any("你" in unit.learner_facing_content for unit in learner_units)
        assert any(slide.main_focus in {"你", "好"} for slide in deck.slides)
    elif route == "grammar_pattern_lesson":
        assert any("我在学习中文呢" in goal.description for goal in state.learning_goals)
        assert all(unit.presentation_mode == "guided_response" for unit in learner_units)
        assert any("我在学习中文呢" in slide.target_text for slide in deck.slides)
    else:
        assert len(learner_units) >= 2
        assert len({unit.presentation_mode for unit in learner_units}) >= 2


def test_eligibility_blocks_missing_route_semantics() -> None:
    state, evidence, activities, _alignment, canonical, _content, _report, _eligibility = _compile_route("vocabulary_lesson")
    teacher_plan = build_presentation_teacher_plan(canonical, evidence, activities)
    unsupported_state = state.model_copy(update={"route_hint": "unsupported_lesson"})
    report = evaluate_production_presentation_eligibility(
        unsupported_state, evidence, activities, canonical, teacher_plan,
    )

    assert report.state == "blocked"
    assert "PRODUCTION_ROUTE_UNSUPPORTED" in report.error_codes
    assert not report.route_supported


def test_eligibility_blocks_placeholder_route_content() -> None:
    state, evidence, activities, _alignment, canonical, _content, _report, _eligibility = _compile_route("grammar_pattern_lesson")
    teacher_plan = build_presentation_teacher_plan(canonical, evidence, activities)
    report = evaluate_production_presentation_eligibility(
        state, evidence, activities, canonical, teacher_plan,
        TeachingCandidates(route_hint="grammar_pattern_lesson", core_vocabulary=[{"word": "学习"}]),
    )

    assert report.state == "blocked"
    assert "PRODUCTION_GOAL_COVERAGE_INCOMPLETE" in report.error_codes
    assert any("placeholder content" in finding for finding in report.blocking)


def test_adapter_matrix_is_explicit_and_unknown_mode_blocks() -> None:
    assert MODE_ADAPTER_MATRIX["listening_choice"]["component_type"] == "ListenAndChoose"
    assert MODE_ADAPTER_MATRIX["matching_response"]["component_type"] == "MatchGame"
    assert MODE_ADAPTER_MATRIX["choice_response"]["component_type"] == "VocabularyFlipCard"
    assert MODE_ADAPTER_MATRIX["guided_response"]["component_type"] is None
    assert MODE_ADAPTER_MATRIX["role_play_response"]["slide_type"] == "DialogueSlide"
    assert MODE_ADAPTER_MATRIX["character_formation"]["component_type"] == "CharacterFormation"

    _state, _evidence, _activities, _alignment, canonical, content, _report, _eligibility = _compile_route("grammar_pattern_lesson")
    unit = next(unit for unit in canonical.presentation_units if unit.unit_role == "learner_interaction")
    unit.presentation_mode = "unsupported_mode"
    with pytest.raises(PresentationAdapterError, match="Unsupported canonical presentation mode"):
        adapt_canonical_presentation_blueprint(canonical)
    with pytest.raises(PresentationAdapterError, match="Unsupported canonical presentation mode"):
        adapt_canonical_presentation_blueprint(canonical, content)


def _teacher_contract():
    goal = LearningGoal(
        id="goal_teacher_vocab", description="Observe vocabulary use.", skill_focus="communicative",
        target_language=["你好"], expected_behavior="Learner uses 你好.", required_state_to_reach="controlled",
    )
    state = LearningStatePlan(
        lesson_title="教师通道", route_hint="vocabulary_lesson", learner_level="beginner", learning_goals=[goal],
    )
    evidence = EvidenceSpec(
        id="ev_teacher_vocab", goal_id=goal.id, evidence_type="teacher_observation",
        collection_method="teacher_observation", observable_behavior="Learner uses 你好.",
        teacher_observation_notes="记录学生是否主动使用你好。", target_items=["你好"],
        failure_action={"remediation_type": "rescaffold"},
    )
    activity = LearningActivity(
        id="act_teacher_vocab", evidence_ids=[evidence.id], activity_type="teacher_observation",
        teacher_action="观察并记录。", learner_facing=False, output_type="teacher_notes",
        fallback_activity="再次示范你好。",
    )
    evidence_plan = EvidencePlan(evidence_specs=[evidence])
    activity_plan = ActivityPlan(activities=[activity])
    alignment = check_evidence_alignment(state, evidence_plan, activity_plan, "beginner")
    abstract, canonical, _shadow = compile_canonical_presentation(state, evidence_plan, activity_plan, alignment)
    assert canonical is not None
    content, _report = build_presentation_content_plan(
        state, evidence_plan, activity_plan, abstract, canonical, [], allow_planned_audio=True,
    )
    canonical = attach_content_references(canonical, content)
    legacy = adapt_canonical_presentation_blueprint(canonical, content)
    mapping = build_legacy_component_mapping(canonical, legacy, content)
    teacher_plan = build_presentation_teacher_plan(canonical, evidence_plan, activity_plan, mapping)
    return state, evidence_plan, activity_plan, alignment, canonical, content, legacy, mapping, teacher_plan


def test_teacher_channel_reaches_pptx_notes_and_not_classroom_html(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    project_id = "teacher-channel-contract"
    root = storage.ensure_project(project_id)
    state, evidence, activities, alignment, canonical, content, legacy, mapping, teacher_plan = _teacher_contract()

    write_model(project_id, "lesson_profile.json", LessonProfile(lesson_title="教师通道"))
    write_model(project_id, "lesson_blueprint.json", legacy)
    write_model(project_id, "asset_manifest.json", AssetManifest())
    write_model(project_id, "quality_report.json", QualityReport(state="pass"))
    for path, model in (
        ("learning/learning_state_plan.json", state),
        ("learning/evidence_plan.json", evidence),
        ("learning/activity_plan.json", activities),
        ("quality/evidence_alignment_report.json", alignment),
        ("presentation/presentation_blueprint.json", canonical),
        ("presentation/presentation_content_plan.json", content),
        ("presentation/presentation_content_plan.reconciled.json", content),
        ("presentation/presentation_teacher_plan.json", teacher_plan),
        ("presentation/legacy_component_mapping.json", mapping),
        ("presentation/activity_bindings.json", PresentationBindingPlan()),
    ):
        write_json(project_id, path, model.model_dump(mode="json", by_alias=True))
    write_json(project_id, "quality/presentation_asset_reconciliation_report.json", {"state": "pass"})
    write_json(project_id, "quality/evidence_alignment_report.json", alignment.model_dump(mode="json", by_alias=True))
    provenance = build_legacy_blueprint_provenance(
        canonical, legacy, mapping,
        reconciled_content_fingerprint=storage.artifact_fingerprint(
            project_id, "presentation/presentation_content_plan.reconciled.json",
        ) or "",
    )
    write_json(project_id, "presentation/legacy_blueprint_provenance.json", provenance.model_dump(mode="json", by_alias=True))

    pptx_path = export_editable_pptx(project_id)
    notes = "\n".join(
        slide.notes_slide.notes_text_frame.text
        for slide in Presentation(pptx_path).slides
    )
    assert "记录学生是否主动使用你好" in notes
    assert teacher_plan.items[0].target_legacy_slide_id is not None
    assert teacher_plan.items[0].target_legacy_slide_id > 0

    html_path = render_lesson(root, LessonProfile(lesson_title="教师通道"), legacy, AssetManifest(), QualityReport(), render_mode="classroom")
    html = html_path.read_text(encoding="utf-8")
    assert "记录学生是否主动使用你好" not in html
    payload = json.loads(html.split('id="lesson-data">', 1)[1].split("</script>", 1)[0])
    assert all(not slide.get("teacher_only") for slide in payload["blueprint"]["slides"])
    assert all(slide_id != 0 for slide_id in [item.get("target_legacy_slide_id") for item in teacher_plan.model_dump()["items"]])


def _seed_api_project(project_id: str) -> None:
    storage.ensure_project(project_id)
    storage.write_model(
        project_id, "source_material.json",
        SourceMaterial(
            source_type="pdf",
            original_filename=f"{project_id}.pdf",
            pages=[SourcePage(
                page_number=1,
                title="生词 词语 词汇 词卡",
                text_blocks=[TextBlock(id="fixture", text="你好 你好 nǐ hǎo hello 谢谢 谢谢 xièxie thanks")],
            )],
        ),
    )
    storage.write_model(project_id, "lesson_profile.json", LessonProfile(lesson_title="一致性"))


def test_stepwise_and_full_pipeline_share_the_same_authoritative_contract(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(main, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(storage, "PROVIDER_SETTINGS_PATH", runtime / "config" / "provider_settings.json")
    _seed_api_project("stepwise")
    _seed_api_project("full")
    client = TestClient(main.app)

    def placeholder_media(root, blueprint, *_args, **_kwargs):
        return generate_placeholder_media(root, blueprint)

    monkeypatch.setattr(main, "generate_project_media", placeholder_media)
    assert client.post("/api/projects/stepwise/blueprint").status_code == 200
    assert client.post("/api/projects/stepwise/media").status_code == 200
    assert client.post("/api/projects/stepwise/render").status_code == 200

    monkeypatch.setattr(pipeline, "generate_project_media", placeholder_media)
    full_state = pipeline.run_full_pipeline("full", storage.project_dir("full"), ProviderSettings())
    assert full_state.status == "rendered"

    for path in (
        "presentation/presentation_blueprint.json",
        "presentation/presentation_content_plan.reconciled.json",
        "presentation/presentation_media_request_plan.json",
        "blueprints/lesson_blueprint.json",
        "presentation/legacy_component_mapping.json",
        "presentation/presentation_teacher_plan.json",
    ):
        assert storage.read_json("stepwise", path) == storage.read_json("full", path), path


def test_reconciliation_block_stops_stepwise_and_full_pipeline(tmp_path: Path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(storage, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(storage, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(main, "PROJECTS_DIR", runtime / "projects")
    monkeypatch.setattr(storage, "CONFIG_DIR", runtime / "config")
    monkeypatch.setattr(storage, "PROVIDER_SETTINGS_PATH", runtime / "config" / "provider_settings.json")
    _seed_api_project("stepwise-blocked")
    _seed_api_project("full-blocked")
    client = TestClient(main.app)

    monkeypatch.setattr(main, "generate_project_media", lambda *_args, **_kwargs: AssetManifest())
    assert client.post("/api/projects/stepwise-blocked/blueprint").status_code == 200
    media_response = client.post("/api/projects/stepwise-blocked/media")
    assert media_response.status_code == 409
    assert media_response.json()["detail"]["code"] == "presentation_media_contract_blocked"
    step_root = storage.project_dir("stepwise-blocked")
    assert not (step_root / "blueprints/lesson_blueprint.json").exists()
    assert not (step_root / "courseware/lesson.html").exists()
    assert storage.read_json("stepwise-blocked", "quality/presentation_revision_plan.json")["state"] == "blocked"

    monkeypatch.setattr(pipeline, "generate_project_media", lambda *_args, **_kwargs: AssetManifest())
    pipeline.run_full_pipeline("full-blocked", storage.project_dir("full-blocked"), ProviderSettings())
    full_root = storage.project_dir("full-blocked")
    assert not (full_root / "blueprints/lesson_blueprint.json").exists()
    assert not (full_root / "courseware/lesson.html").exists()
    assert storage.read_json("full-blocked", "quality/presentation_revision_plan.json")["state"] == "blocked"
