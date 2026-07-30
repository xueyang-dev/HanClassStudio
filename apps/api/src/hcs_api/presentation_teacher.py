"""Build the non-learner-facing teacher delivery contract."""

from __future__ import annotations

from .models import (
    ActivityPlan,
    CanonicalPresentationBlueprint,
    EvidencePlan,
    PresentationTeacherPlan,
    PresentationTeacherPlanItem,
)


def build_presentation_teacher_plan(
    canonical: CanonicalPresentationBlueprint,
    evidence_plan: EvidencePlan,
    activity_plan: ActivityPlan,
    mapping_plan=None,
) -> PresentationTeacherPlan:
    evidence_by_id = {item.evidence_id: item for item in evidence_plan.evidence_specs}
    activity_by_id = {item.activity_id: item for item in activity_plan.activities}
    mapping_by_unit = {item.presentation_unit_id: item for item in (mapping_plan.mappings if mapping_plan else [])}
    items: list[PresentationTeacherPlanItem] = []
    blocking: list[str] = []

    for unit in canonical.presentation_units:
        if not unit.teacher_channel_reference:
            continue
        activity = activity_by_id.get(unit.activity_id)
        evidence = [evidence_by_id.get(item) for item in unit.evidence_ids]
        evidence = [item for item in evidence if item is not None]
        mapping = mapping_by_unit.get(unit.presentation_unit_id)
        if activity is None or len(evidence) != len(unit.evidence_ids):
            blocking.append(f"Teacher-only unit '{unit.presentation_unit_id}' is missing its approved activity/evidence source.")
            continue
        observation = [
            item.teacher_observation_notes
            for item in evidence
            if item.teacher_observation_notes
        ] or [activity.teacher_action or "观察学生回应并记录证据。"]
        success = [
            f"观察到：{item.observable_behavior or item.expected_behavior.get('target_language', item.target_items)}"
            for item in evidence
        ]
        fallback = [activity.fallback_activity] if activity.fallback_activity else []
        for item in evidence:
            action = item.failure_action.get("remediation_type") if isinstance(item.failure_action, dict) else ""
            if action:
                fallback.append(f"根据失败动作进行：{action}。")
        if not success:
            blocking.append(f"Teacher-only unit '{unit.presentation_unit_id}' has no success criteria.")
        if not fallback:
            blocking.append(f"Teacher-only unit '{unit.presentation_unit_id}' has no fallback/remediation instruction.")
        items.append(
            PresentationTeacherPlanItem(
                id=f"teacher_plan_{unit.activity_id}",
                activity_id=unit.activity_id,
                evidence_ids=list(unit.evidence_ids),
                observation_instructions=list(dict.fromkeys(observation)),
                success_criteria=list(dict.fromkeys(success)),
                fallback_remediation=list(dict.fromkeys(fallback)),
                target_presentation_unit_id=unit.presentation_unit_id,
                target_legacy_slide_id=mapping.legacy_slide_id if mapping else None,
                target_legacy_component_id=mapping.legacy_component_id if mapping else None,
                trace=unit.trace,
            )
        )

    return PresentationTeacherPlan(
        state="blocked" if blocking else "pass",
        items=items,
        source_artifacts=[
            "learning/evidence_plan.json",
            "learning/activity_plan.json",
            "presentation/presentation_blueprint.json",
            "presentation/legacy_component_mapping.json",
        ],
        blocking=blocking,
    )

