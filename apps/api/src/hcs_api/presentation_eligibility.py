"""Mandatory production eligibility checks for State-Evidence presentation output."""

from __future__ import annotations

from .blueprint_compatibility import MODE_ADAPTER_MATRIX
from .models import (
    ActivityPlan,
    CanonicalPresentationBlueprint,
    EvidencePlan,
    LearningStatePlan,
    PresentationTeacherPlan,
    ProductionPresentationEligibilityReport,
    TeachingCandidates,
)


REQUIRED_STRUCTURAL_ROLES = (
    "lesson_opening",
    "route_preview",
    "input_modeling",
    "learner_activity",
    "consolidation_summary",
)

SUPPORTED_ROUTES = {
    "greeting_lesson",
    "vocabulary_lesson",
    "dialogue_lesson",
    "character_lesson",
    "grammar_pattern_lesson",
    "mixed_lesson",
}

# CharacterFormation remains a compatibility projection, but its current
# ``parts=list(character)`` payload is not a source-grounded formation
# contract. Keep it out of production eligibility until stroke/structure
# provenance is modeled upstream.
SUPPORTED_PRESENTATION_MODES = frozenset(MODE_ADAPTER_MATRIX) - {"character_formation"}

ROUTE_MARKERS = {
    "greeting_lesson": ("greeting", "问候", "你好", "您好"),
    "vocabulary_lesson": ("vocabulary", "词汇", "词语", "生词"),
    "dialogue_lesson": ("dialogue", "对话", "角色", "role_play"),
    "character_lesson": ("character", "汉字", "笔画", "笔顺", "书写"),
    "grammar_pattern_lesson": ("grammar", "语法", "句型", "pattern", "句式"),
}

ROUTE_REQUIRED_MODES = {
    "greeting_lesson": {"choice_response"},
    "vocabulary_lesson": {"choice_response"},
    "dialogue_lesson": {"role_play_response"},
    "character_lesson": {"character_formation"},
    "grammar_pattern_lesson": {"guided_response"},
}
ROUTE_MODE_ALTERNATIVES = {
    "vocabulary_lesson": ({"guided_response", "listening_choice"},),
}


def evaluate_production_presentation_eligibility(
    state_plan: LearningStatePlan,
    evidence_plan: EvidencePlan,
    activity_plan: ActivityPlan,
    canonical: CanonicalPresentationBlueprint,
    teacher_plan: PresentationTeacherPlan,
    candidates: TeachingCandidates | None = None,
) -> ProductionPresentationEligibilityReport:
    """Block a route before production output if its semantics cannot be preserved."""
    route = state_plan.route_hint or ""
    report = ProductionPresentationEligibilityReport(
        route=route,
        required_structural_roles=list(REQUIRED_STRUCTURAL_ROLES),
        source_artifacts=[
            "learning/learning_state_plan.json",
            "learning/evidence_plan.json",
            "learning/activity_plan.json",
            "quality/evidence_alignment_report.json",
            "presentation/presentation_blueprint.json",
            "presentation/presentation_teacher_plan.json",
        ],
    )
    report.route_supported = route in SUPPORTED_ROUTES
    if not report.route_supported:
        _block(report, "PRODUCTION_ROUTE_UNSUPPORTED", f"Route '{route or 'unknown'}' has no production State-Evidence compiler support.")
    if route == "character_lesson":
        _block(
            report,
            "PRODUCTION_CHARACTER_FORMATION_CONTRACT_UNAVAILABLE",
            "Character lessons require a source-grounded stroke/formation contract before production export.",
        )

    text = " ".join(
        value
        for goal in state_plan.learning_goals
        for value in [goal.goal_id, goal.description, goal.expected_behavior, *goal.target_items]
        if value
    )
    normalized = text.lower()
    goals_have_refs = bool(state_plan.learning_goals) and all(
        any(spec.goal_id == goal.goal_id for spec in evidence_plan.evidence_specs)
        and any(set(spec.evidence_id for spec in evidence_plan.evidence_specs if spec.goal_id == goal.goal_id) & set(activity.evidence_ids)
                for activity in activity_plan.activities)
        for goal in state_plan.learning_goals
    )
    route_goals_covered = True
    if route in ROUTE_MARKERS:
        route_goals_covered = any(marker.lower() in normalized for marker in ROUTE_MARKERS[route])
    elif route == "mixed_lesson":
        route_goals_covered = len(state_plan.learning_goals) >= 2 and len(
            {category for category in ("vocabulary", "dialogue", "character", "grammar", "guided") if category in normalized}
        ) >= 2
    report.goals_covered = goals_have_refs and route_goals_covered
    if not goals_have_refs:
        report.goal_findings.append("Every learning goal must have evidence and an activity reference.")
    if not route_goals_covered:
        report.goal_findings.append(f"Goals do not cover the core semantic content for route '{route}'.")
    if not report.goals_covered:
        _block(report, "PRODUCTION_GOAL_COVERAGE_INCOMPLETE", *report.goal_findings)
    if candidates is not None:
        missing_source_semantics = {
            "greeting_lesson": not candidates.core_vocabulary,
            "vocabulary_lesson": not candidates.core_vocabulary,
            "dialogue_lesson": not candidates.dialogue_candidates,
            "character_lesson": not candidates.character_candidates,
            "grammar_pattern_lesson": not candidates.grammar_candidates,
            "mixed_lesson": not (
                candidates.core_vocabulary
                or candidates.dialogue_candidates
                or candidates.grammar_candidates
                or candidates.character_candidates
            ),
        }.get(route, False)
        if missing_source_semantics:
            _block(
                report,
                "PRODUCTION_GOAL_COVERAGE_INCOMPLETE",
                f"Route '{route}' has no source-grounded core teaching candidates; placeholder content is not production-eligible.",
            )

    learner_modes = {
        unit.presentation_mode
        for unit in canonical.presentation_units
        if unit.unit_role == "learner_interaction"
    }
    report.supported_presentation_modes = sorted(learner_modes & SUPPORTED_PRESENTATION_MODES)
    report.unsupported_presentation_modes = sorted(learner_modes - SUPPORTED_PRESENTATION_MODES)
    report.required_presentation_modes = sorted(ROUTE_REQUIRED_MODES.get(route, set()))
    report.missing_required_presentation_modes = sorted(
        set(report.required_presentation_modes) - learner_modes
    )
    if route in ROUTE_MODE_ALTERNATIVES:
        report.missing_required_presentation_modes.extend(
            f"one of {{{', '.join(sorted(alternative))}}}"
            for alternative in ROUTE_MODE_ALTERNATIVES[route]
            if not learner_modes.intersection(alternative)
        )
    if route == "mixed_lesson" and len(learner_modes) < 2:
        report.missing_required_presentation_modes = ["at least two route-preserving learner modes"]
    report.presentation_modes_supported = (
        not report.unsupported_presentation_modes
        and not report.missing_required_presentation_modes
        and bool(learner_modes)
    )
    if not report.presentation_modes_supported:
        _block(
            report,
            "PRODUCTION_PRESENTATION_MODE_UNSUPPORTED",
            "Canonical learner modes are not all implemented by the production adapter: "
            f"unsupported={report.unsupported_presentation_modes or ['none']}, "
            f"missing_required={report.missing_required_presentation_modes or ['none']}",
        )

    report.present_structural_roles = sorted({unit.structural_role for unit in canonical.presentation_units if unit.structural_role})
    report.missing_structural_roles = sorted(set(REQUIRED_STRUCTURAL_ROLES) - set(report.present_structural_roles))
    report.structural_roles_complete = not report.missing_structural_roles
    if not report.structural_roles_complete:
        _block(
            report,
            "PRODUCTION_STRUCTURAL_ROLE_MISSING",
            f"Canonical presentation is missing structural roles: {', '.join(report.missing_structural_roles)}.",
        )

    teacher_units = [unit for unit in canonical.presentation_units if unit.teacher_channel_reference]
    plan_by_unit = {item.target_presentation_unit_id: item for item in teacher_plan.items}
    report.teacher_channel_resolved = True
    for unit in teacher_units:
        item = plan_by_unit.get(unit.presentation_unit_id)
        if not item or not item.activity_id or not item.evidence_ids or not item.observation_instructions or not item.success_criteria or not item.fallback_remediation:
            report.teacher_channel_resolved = False
            report.teacher_channel_findings.append(
                f"Teacher-only unit '{unit.presentation_unit_id}' has no complete teacher-channel output target."
            )
    if teacher_plan.state == "blocked" or not report.teacher_channel_resolved:
        _block(
            report,
            "PRODUCTION_TEACHER_CHANNEL_UNRESOLVED",
            *report.teacher_channel_findings,
        )

    report.state = "blocked" if report.blocking else "warning" if report.warnings else "pass"
    return report


def _block(report: ProductionPresentationEligibilityReport, code: str, *messages: str) -> None:
    if code not in report.error_codes:
        report.error_codes.append(code)
    for message in messages:
        if message and message not in report.blocking:
            report.blocking.append(message)
