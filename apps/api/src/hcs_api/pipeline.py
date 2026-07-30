from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agents import build_blueprint, build_legacy_diagnostic_blueprint
from .analysis import extract_candidates
from .blueprint_utils import normalize_component_ids
from .learner_comprehension import (
    build_language_items,
    build_learner_model,
    check_comprehensibility,
    plan_comprehensible_input,
)
from .media import generate_configured_media
from .models import (
    ActivityPlan,
    AssetManifest,
    ClassroomQualityReport,
    EvidenceAlignmentReport,
    EvidencePlan,
    LessonBlueprint,
    LessonProfile,
    LearningStatePlan,
    PresentationBinding,
    PresentationBindingPlan,
    PresentationContentPlan,
    PresentationMediaRequestPlan,
    PresentationTeacherPlan,
    ProductionPresentationEligibilityReport,
    ProjectState,
    ProviderSettings,
    QualityReport,
    SourceMaterial,
    TeachingCandidates,
)
from .providers import ProviderError
from .quality import check_classroom_quality, check_quality
from .renderer import render_lesson
from .storage import (
    artifact_fingerprint,
    clear_stale_state,
    get_project_state,
    read_json,
    read_model,
    read_provider_settings,
    release_quality_gate_blockers,
    write_json,
    write_model,
    write_text,
    zip_output,
)
from .strategist import build_interaction_plan, build_lesson_spec, build_media_plan, build_spec_lock
from .syllabus_engine import (
    build_allowed_text_plan,
    build_difficulty_profile,
    build_language_inventory,
    build_source_lesson_profile,
    check_off_level,
)


PRODUCTION_PRESENTATION_ARTIFACTS = (
    "presentation/abstract_activity_bindings.json",
    "presentation/presentation_blueprint.json",
    "presentation/presentation_content_plan.json",
    "presentation/presentation_content_plan.reconciled.json",
    "presentation/presentation_media_request_plan.json",
    "presentation/legacy_component_mapping.json",
    "presentation/legacy_blueprint_provenance.json",
    "presentation/presentation_teacher_plan.json",
    "quality/presentation_content_report.json",
    "quality/presentation_media_request_report.json",
    "quality/presentation_asset_reconciliation_report.json",
    "quality/presentation_shadow_report.json",
    "quality/presentation_readiness_report.json",
    "quality/production_presentation_eligibility_report.json",
    "presentation/activity_bindings.json",
    "presentation/binding_quality_report.json",
)

DIAGNOSTIC_PRESENTATION_ARTIFACTS = (
    "presentation/presentation_media_asset_links.shadow.json",
    "presentation/presentation_media_projection_links.shadow.json",
    "presentation/legacy_blueprint_from_v2.shadow.json",
    "presentation/legacy_component_mapping.shadow.json",
    "quality/presentation_content_report.json",
    "quality/presentation_media_request_report.json",
    "quality/presentation_media_projection_report.json",
    "quality/presentation_asset_reconciliation_report.json",
    "quality/presentation_parity_report.json",
    "quality/presentation_adapter_assessment_report.json",
)

# Historical name retained for diagnostic callers.  The abstract binding plan
# is intentionally excluded: even a blocked diagnostic compile records the
# kernel's attempted binding contract, while canonical/legacy outputs are
# removed.
SHADOW_PRESENTATION_ARTIFACTS = (
    "presentation/presentation_blueprint.json",
    "presentation/presentation_content_plan.json",
    "presentation/presentation_content_plan.reconciled.json",
    "presentation/presentation_media_request_plan.json",
    *DIAGNOSTIC_PRESENTATION_ARTIFACTS,
)
CONTENT_DOWNSTREAM_ARTIFACTS = (
    "presentation/presentation_content_plan.json",
    "presentation/presentation_content_plan.reconciled.json",
    "presentation/presentation_media_request_plan.json",
    "presentation/legacy_component_mapping.json",
    "presentation/legacy_blueprint_provenance.json",
    "quality/presentation_content_report.json",
    "quality/presentation_media_request_report.json",
    "quality/presentation_readiness_report.json",
    "presentation/activity_bindings.json",
    "presentation/binding_quality_report.json",
    *DIAGNOSTIC_PRESENTATION_ARTIFACTS,
)
V2_INTERNAL_CUTOVER_ARTIFACTS = (
    "quality/v2_cutover_readiness_report.json",
    "quality/v2_rendered_output_review.json",
    "courseware/lesson_v2_internal.html",
    "courseware/render_manifest_v2_internal.json",
    "diagnostics/v2_rendered_output",
)

UPSTREAM_PRESENTATION_ARTIFACTS = (
    "sources/source_material.json",
    "assets/data/lesson_profile.json",
    "learning/learning_state_plan.json",
    "learning/evidence_plan.json",
    "learning/activity_plan.json",
    "quality/evidence_alignment_report.json",
    "presentation/abstract_activity_bindings.json",
    "presentation/presentation_content_plan.json",
    "presentation/presentation_content_plan.reconciled.json",
    "presentation/presentation_media_request_plan.json",
    "presentation/presentation_teacher_plan.json",
    "quality/production_presentation_eligibility_report.json",
    "quality/presentation_asset_reconciliation_report.json",
)

PRODUCTION_RESET_ARTIFACTS = (
    *PRODUCTION_PRESENTATION_ARTIFACTS,
    "blueprints/lesson_blueprint.json",
    "blueprints/interaction_plan.json",
    "blueprints/media_plan.json",
    "assets/data/asset_manifest.json",
    "assets/data/attribution.json",
    "courseware/lesson.html",
    "courseware/lesson_classroom.html",
    "courseware/render_manifest.json",
    "quality/quality_report.json",
    "quality/quality_summary.md",
    "quality/classroom_quality_report.json",
    "quality/comprehensibility_report.json",
    "quality/off_level_report.json",
    "quality/realization_report.json",
    "quality/courseware_review_report.json",
    "quality/presentation_revision_plan.json",
    "quality/kernel_revision_plan.json",
)


@dataclass(frozen=True)
class _BlueprintStage:
    source: SourceMaterial
    profile: LessonProfile
    candidates: TeachingCandidates
    language_items: list[Any]
    learner_model: Any
    difficulty: Any
    state_plan: LearningStatePlan
    evidence_plan: EvidencePlan
    activity_plan: ActivityPlan
    alignment: EvidenceAlignmentReport
    abstract_bindings: Any | None = None
    canonical: Any | None = None
    content_plan: PresentationContentPlan | None = None
    media_request_plan: PresentationMediaRequestPlan | None = None
    legacy: LessonBlueprint | None = None
    mapping: Any | None = None
    provenance: Any | None = None
    binding_plan: PresentationBindingPlan | None = None
    readiness: Any | None = None
    teacher_plan: PresentationTeacherPlan | None = None
    eligibility: ProductionPresentationEligibilityReport | None = None
    blocked: bool = False


def _remove_project_artifacts(project_id: str, relative_paths: tuple[str, ...]) -> None:
    import shutil

    from .storage import project_dir

    root = project_dir(project_id)
    for relative_path in relative_paths:
        path = root / relative_path
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def production_blueprint_stage_is_current(project_id: str) -> bool:
    """Return whether the current canonical/adapter stage can be reused.

    Media, render, quality, and delivery may be stale while this stage remains
    current.  Any upstream or presentation staleness, blocked gate, malformed
    provenance, or fingerprint mismatch requires deterministic regeneration.
    """
    state = get_project_state(project_id)
    if set(state.stale_state.stale_stages).intersection({"source", "ocr", "profile", "learning", "design", "presentation"}):
        return False
    required = (
        "learning/learning_state_plan.json",
        "learning/evidence_plan.json",
        "learning/activity_plan.json",
        "quality/evidence_alignment_report.json",
        "presentation/abstract_activity_bindings.json",
        "presentation/presentation_blueprint.json",
        "presentation/presentation_content_plan.json",
        "presentation/presentation_media_request_plan.json",
        "presentation/legacy_component_mapping.json",
        "presentation/legacy_blueprint_provenance.json",
        "presentation/presentation_teacher_plan.json",
        "presentation/activity_bindings.json",
        "presentation/binding_quality_report.json",
        "quality/presentation_content_report.json",
        "quality/presentation_media_request_report.json",
        "quality/presentation_shadow_report.json",
        "quality/presentation_readiness_report.json",
        "quality/production_presentation_eligibility_report.json",
    )
    if any(read_json(project_id, path) is None for path in required):
        return False
    if any(
        isinstance(read_json(project_id, path), dict)
        and read_json(project_id, path).get("state") == "blocked"
        for path in (
            "quality/evidence_alignment_report.json",
            "quality/presentation_content_report.json",
            "quality/presentation_media_request_report.json",
            "quality/presentation_shadow_report.json",
            "quality/presentation_readiness_report.json",
            "quality/production_presentation_eligibility_report.json",
            "quality/presentation_revision_plan.json",
        )
    ):
        return False
    blueprint = read_model(project_id, "lesson_blueprint.json", LessonBlueprint)
    canonical_payload = read_json(project_id, "presentation/presentation_blueprint.json")
    provenance_payload = read_json(project_id, "presentation/legacy_blueprint_provenance.json")
    if blueprint is None or not isinstance(canonical_payload, dict) or not isinstance(provenance_payload, dict):
        return False
    try:
        from .blueprint_compatibility import _fingerprint
        from .models import CanonicalPresentationBlueprint, LegacyBlueprintProvenance

        canonical = CanonicalPresentationBlueprint.model_validate(canonical_payload)
        provenance = LegacyBlueprintProvenance.model_validate(provenance_payload)
    except Exception:
        return False
    return (
        provenance.artifact_role == "legacy_compatibility"
        and bool(provenance.legacy_blueprint_fingerprint)
        and bool(provenance.canonical_blueprint_fingerprint)
        and bool(provenance.upstream_artifact_fingerprints)
        and all(
            artifact_fingerprint(project_id, path) == expected
            for path, expected in provenance.upstream_artifact_fingerprints.items()
        )
        and _fingerprint(blueprint) == provenance.legacy_blueprint_fingerprint
        and _fingerprint(canonical) == provenance.canonical_blueprint_fingerprint
    )


def generate_legacy_diagnostic_blueprint(
    source: SourceMaterial,
    profile: LessonProfile,
    settings: ProviderSettings,
    candidates: TeachingCandidates | None = None,
    language_items: list | None = None,
    project_id: str | None = None,
) -> tuple[LessonBlueprint, TeachingCandidates]:
    """Explicit legacy diagnostic generator retained for fixtures only.

    ``run_full_pipeline`` and the Blueprint API never call this function.
    """
    # Always extract teaching candidates from source
    candidates = candidates or extract_candidates(source)
    from .learner_comprehension import build_language_items, build_learner_model
    if language_items is None:
        learner_model = build_learner_model(profile)
        language_items = build_language_items(candidates, learner_model)
    if settings.llm.provider == "deterministic":
        blueprint = build_legacy_diagnostic_blueprint(source, profile, candidates, language_items)
    else:
        from .providers import generate_legacy_diagnostic_blueprint_with_llm

        blueprint = generate_legacy_diagnostic_blueprint_with_llm(source, profile, settings.llm, project_id)
        if blueprint is None:
            raise ProviderError("Selected LLM provider is not configured for execution")
    return blueprint, candidates


# Compatibility import for fixtures and migration comparisons.  Production
# routes intentionally import only the canonical blueprint-stage entry point.
generate_lesson_blueprint = generate_legacy_diagnostic_blueprint


def generate_project_media(
    project_root: Path,
    blueprint: LessonBlueprint,
    settings: ProviderSettings,
    preserve_media_origin_trace: bool = False,
    force_regenerate: bool = False,
    strict_provider: bool = False,
) -> AssetManifest:
    return generate_configured_media(
        project_root, blueprint, settings, preserve_media_origin_trace, force_regenerate, strict_provider,
    )


def write_spec_artifacts(
    project_id: str,
    source: SourceMaterial,
    profile: LessonProfile,
) -> dict:
    spec_lock = build_spec_lock(project_id, source, profile)
    lesson_spec = build_lesson_spec(source, profile, spec_lock)
    write_text(project_id, "specs/lesson_spec.md", lesson_spec)
    write_json(project_id, "specs/spec_lock.json", spec_lock)
    return spec_lock


def write_blueprint_artifacts(project_id: str, blueprint: LessonBlueprint) -> None:
    """Write a legacy fixture/diagnostic blueprint.

    Production code must call ``write_legacy_compatibility_artifacts``.  This
    compatibility facade remains for agent handoff and regression fixtures and
    is intentionally not used by ``run_full_pipeline``.
    """
    _remove_project_artifacts(project_id, V2_INTERNAL_CUTOVER_ARTIFACTS)
    blueprint.artifact_role = "legacy_diagnostic"
    blueprint.canonical_source_artifact = ""
    blueprint.provenance_artifact = ""
    normalize_component_ids(blueprint)
    write_model(project_id, "lesson_blueprint.json", blueprint)
    write_json(project_id, "blueprints/interaction_plan.json", build_interaction_plan(blueprint))
    write_json(project_id, "blueprints/media_plan.json", build_media_plan(blueprint))


def write_presentation_bindings(
    project_id: str,
    blueprint: LessonBlueprint,
    evidence_plan,
    activity_plan,
    state_plan,
    learner_level: str,
    mapping_plan=None,
):
    if mapping_plan is None:
        from .presentation_bindings import build_activity_bindings

        binding_plan = build_activity_bindings(blueprint, evidence_plan, activity_plan, state_plan, learner_level)
    else:
        binding_plan = _build_bindings_from_canonical_mapping(
            blueprint, evidence_plan, activity_plan, state_plan, learner_level, mapping_plan,
        )
    payload = binding_plan.model_dump(mode="json", by_alias=True)
    write_json(project_id, "presentation/activity_bindings.json", payload)
    write_json(project_id, "presentation/binding_quality_report.json", payload)
    if binding_plan.state == "blocked":
        write_json(project_id, "presentation/binding_revision_recommendation.json", {
            "schema": "hanclassstudio.binding_revision_recommendation.v1",
            "state": "blocked",
            "blocking_issues": binding_plan.blocking[:10],
            "message": "Presentation binding blocked. Classroom-ready render/export stopped.",
        })
    return binding_plan


def write_presentation_readiness(
    project_id: str,
    blueprint: LessonBlueprint,
    evidence_plan,
    activity_plan,
    binding_plan,
    alignment_report,
    *,
    binding_strategy: str = "legacy_resolved",
):
    from .presentation_readiness import check_presentation_readiness

    report = check_presentation_readiness(
        blueprint,
        evidence_plan,
        activity_plan,
        binding_plan,
        alignment_report,
        binding_strategy=binding_strategy,
    )
    write_json(project_id, "quality/presentation_readiness_report.json", report.model_dump(mode="json", by_alias=True))
    return report


def write_presentation_shadow_artifacts(
    project_id: str,
    state_plan,
    evidence_plan,
    activity_plan,
    alignment_report,
):
    """Backward-compatible diagnostic wrapper for canonical compilation."""
    bindings, canonical, report = write_presentation_canonical_artifacts(
        project_id, state_plan, evidence_plan, activity_plan, alignment_report,
    )
    if canonical is not None:
        from .blueprint_compatibility import adapt_canonical_presentation_blueprint

        try:
            adapt_canonical_presentation_blueprint(canonical)
            report.compatibility_contract_valid = True
        except Exception as exc:  # pragma: no cover - defensive diagnostic isolation
            report.state = "blocked"
            report.blocking.append(f"Compatibility adapter rejected canonical presentation: {exc}")
            report.compatibility_contract_valid = False
        from .presentation_blueprint import SHADOW_REPORT_PATH

        write_json(project_id, SHADOW_REPORT_PATH, report.model_dump(mode="json", by_alias=True))
    return bindings, canonical, report


def write_presentation_canonical_artifacts(
    project_id: str,
    state_plan,
    evidence_plan,
    activity_plan,
    alignment_report,
    *,
    defer_canonical: bool = False,
):
    """Write the production canonical presentation stage from kernel artifacts."""
    _remove_project_artifacts(project_id, DIAGNOSTIC_PRESENTATION_ARTIFACTS)
    _remove_project_artifacts(project_id, SHADOW_PRESENTATION_ARTIFACTS)
    from .presentation_blueprint import (
        ABSTRACT_BINDING_PATH,
        CANONICAL_BLUEPRINT_PATH,
        SHADOW_REPORT_PATH,
        compile_canonical_presentation,
    )

    bindings, canonical, report = compile_canonical_presentation(
        state_plan, evidence_plan, activity_plan, alignment_report,
    )
    write_json(project_id, ABSTRACT_BINDING_PATH, bindings.model_dump(mode="json", by_alias=True))
    if canonical is not None and not defer_canonical:
        write_json(project_id, CANONICAL_BLUEPRINT_PATH, canonical.model_dump(mode="json", by_alias=True))
    write_json(project_id, SHADOW_REPORT_PATH, report.model_dump(mode="json", by_alias=True))
    return bindings, canonical, report


def write_presentation_content_shadow_artifacts(
    project_id: str,
    state_plan,
    evidence_plan,
    activity_plan,
    binding_plan,
    canonical_blueprint,
    language_items,
    asset_manifest=None,
):
    """Backward-compatible diagnostic wrapper for content compilation."""
    return write_presentation_content_artifacts(
        project_id, state_plan, evidence_plan, activity_plan, binding_plan,
        canonical_blueprint, language_items, asset_manifest, allow_planned_audio=False,
    )


def write_presentation_content_artifacts(
    project_id: str,
    state_plan,
    evidence_plan,
    activity_plan,
    binding_plan,
    canonical_blueprint,
    language_items,
    asset_manifest=None,
    *,
    allow_planned_audio: bool = False,
    write_canonical: bool = True,
):
    """Write the production content plan and its canonical references."""
    _remove_project_artifacts(project_id, CONTENT_DOWNSTREAM_ARTIFACTS)
    from .presentation_content import (
        CONTENT_PLAN_PATH,
        CONTENT_REPORT_PATH,
        attach_content_references,
        build_presentation_content_plan,
    )

    plan, report = build_presentation_content_plan(
        state_plan,
        evidence_plan,
        activity_plan,
        binding_plan,
        canonical_blueprint,
        language_items,
        asset_manifest,
        allow_planned_audio=allow_planned_audio,
    )
    enriched = attach_content_references(canonical_blueprint, plan)
    write_json(project_id, CONTENT_PLAN_PATH, plan.model_dump(mode="json", by_alias=True))
    write_json(project_id, CONTENT_REPORT_PATH, report.model_dump(mode="json", by_alias=True))
    if write_canonical:
        write_json(project_id, "presentation/presentation_blueprint.json", enriched.model_dump(mode="json", by_alias=True))
    return plan, report, enriched


def write_presentation_media_request_artifacts(project_id: str):
    """Write the deterministic media-request plan used by production media."""
    from .presentation_media_requests import run_presentation_media_request_plan

    return run_presentation_media_request_plan(project_id)


def write_presentation_teacher_plan(
    project_id: str,
    canonical_blueprint,
    evidence_plan,
    activity_plan,
    mapping_plan=None,
):
    from .presentation_teacher import build_presentation_teacher_plan

    plan = build_presentation_teacher_plan(canonical_blueprint, evidence_plan, activity_plan, mapping_plan)
    write_json(project_id, "presentation/presentation_teacher_plan.json", plan.model_dump(mode="json", by_alias=True))
    return plan


def write_legacy_compatibility_artifacts(
    project_id: str,
    canonical_blueprint,
    content_plan=None,
    media_request_plan=None,
    *,
    allow_planned_media: bool = False,
    evidence_plan=None,
    activity_plan=None,
):
    """Adapt canonical presentation into the existing HTML/PPTX input shape."""
    from .blueprint_compatibility import (
        build_legacy_blueprint_provenance,
        build_legacy_component_mapping,
        adapt_canonical_presentation_blueprint,
    )

    legacy = adapt_canonical_presentation_blueprint(
        canonical_blueprint,
        content_plan,
        media_request_plan,
        allow_planned_media=allow_planned_media,
    )
    normalize_component_ids(legacy)
    mapping = build_legacy_component_mapping(canonical_blueprint, legacy, content_plan)
    teacher_plan = None
    if evidence_plan is not None and activity_plan is not None:
        teacher_plan = write_presentation_teacher_plan(
            project_id, canonical_blueprint, evidence_plan, activity_plan, mapping,
        )
    upstream_fingerprints = {
        path: fingerprint
        for path in UPSTREAM_PRESENTATION_ARTIFACTS
        if (fingerprint := artifact_fingerprint(project_id, path)) is not None
    }
    provenance = build_legacy_blueprint_provenance(
        canonical_blueprint,
        legacy,
        mapping,
        upstream_artifact_fingerprints=upstream_fingerprints,
        reconciled_content_fingerprint=artifact_fingerprint(
            project_id, "presentation/presentation_content_plan.reconciled.json"
        ) or "",
    )
    write_json(project_id, "presentation/legacy_component_mapping.json", mapping.model_dump(mode="json", by_alias=True))
    write_json(project_id, "presentation/legacy_blueprint_provenance.json", provenance.model_dump(mode="json", by_alias=True))
    if mapping.state == "blocked":
        return None, mapping, provenance
    write_model(project_id, "lesson_blueprint.json", legacy)
    write_json(project_id, "blueprints/interaction_plan.json", build_interaction_plan(legacy))
    write_json(project_id, "blueprints/media_plan.json", build_media_plan(legacy))
    return legacy, mapping, provenance


@dataclass(frozen=True)
class _ProductionMediaFinalization:
    state: str
    reconciliation: Any | None = None
    legacy: LessonBlueprint | None = None
    mapping: Any | None = None
    provenance: Any | None = None
    teacher_plan: PresentationTeacherPlan | None = None
    binding_plan: PresentationBindingPlan | None = None
    readiness: Any | None = None
    blocking: tuple[str, ...] = ()


def finalize_production_media_contract(
    project_id: str,
    manifest: AssetManifest,
    *,
    stage: _BlueprintStage | None = None,
) -> _ProductionMediaFinalization:
    """Close the same reconciled production contract for every media entrypoint."""
    from .models import CanonicalPresentationBlueprint
    from .presentation_asset_reconciliation import run_post_media_presentation_reconciliation
    from .presentation_media_requests import run_presentation_media_asset_linkage

    write_model(project_id, "asset_manifest.json", manifest)
    run_presentation_media_asset_linkage(project_id, manifest)
    reconciliation = run_post_media_presentation_reconciliation(project_id, manifest)
    if reconciliation.state == "blocked":
        blocking = tuple(reconciliation.blocking or ("Post-media presentation reconciliation is blocked.",))
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(
            project_id, blocking=blocking, stage="presentation_asset_reconciliation",
        )
        return _ProductionMediaFinalization(state="blocked", reconciliation=reconciliation, blocking=blocking)

    canonical_payload = read_json(project_id, "presentation/presentation_blueprint.json")
    content_payload = read_json(project_id, "presentation/presentation_content_plan.reconciled.json")
    request_payload = read_json(project_id, "presentation/presentation_media_request_plan.json")
    if not canonical_payload or not content_payload:
        blocking = ("Reconciled canonical presentation inputs are missing.",)
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="presentation_asset_reconciliation")
        return _ProductionMediaFinalization(state="blocked", reconciliation=reconciliation, blocking=blocking)

    state_plan = stage.state_plan if stage else _read_artifact_model(project_id, "learning/learning_state_plan.json", LearningStatePlan)
    evidence_plan = stage.evidence_plan if stage else _read_artifact_model(project_id, "learning/evidence_plan.json", EvidencePlan)
    activity_plan = stage.activity_plan if stage else _read_artifact_model(project_id, "learning/activity_plan.json", ActivityPlan)
    profile = stage.profile if stage else read_model(project_id, "lesson_profile.json", LessonProfile)
    if not state_plan or not evidence_plan or not activity_plan:
        blocking = ("Kernel artifacts are missing; media finalization cannot rerun the compatibility contract.",)
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="presentation_asset_reconciliation")
        return _ProductionMediaFinalization(state="blocked", reconciliation=reconciliation, blocking=blocking)

    canonical = CanonicalPresentationBlueprint.model_validate(canonical_payload)
    content_plan = PresentationContentPlan.model_validate(content_payload)
    media_request_plan = PresentationMediaRequestPlan.model_validate(request_payload) if request_payload else None
    try:
        legacy, mapping, provenance = write_legacy_compatibility_artifacts(
            project_id,
            canonical,
            content_plan,
            media_request_plan,
            allow_planned_media=False,
            evidence_plan=evidence_plan,
            activity_plan=activity_plan,
        )
    except Exception as exc:
        from .blueprint_compatibility import PresentationAdapterError

        if not isinstance(exc, PresentationAdapterError):
            raise
        blocking = (f"Canonical presentation adapter rejected production mode: {exc}",)
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(project_id, blocking=list(blocking), stage="legacy_adapter")
        return _ProductionMediaFinalization(state="blocked", reconciliation=reconciliation, blocking=blocking)
    teacher_payload = read_json(project_id, "presentation/presentation_teacher_plan.json")
    teacher_plan = PresentationTeacherPlan.model_validate(teacher_payload) if teacher_payload else None
    if legacy is None or mapping.state == "blocked" or not teacher_plan or teacher_plan.state == "blocked":
        blocking = tuple(
            [*mapping.blocking, *(teacher_plan.blocking if teacher_plan else ["Teacher channel plan is missing."])]
            or ["Canonical presentation could not be finalized through the legacy adapter."]
        )
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="legacy_adapter")
        return _ProductionMediaFinalization(
            state="blocked", reconciliation=reconciliation, mapping=mapping, provenance=provenance,
            teacher_plan=teacher_plan, blocking=blocking,
        )

    learner_level = (
        str(stage.difficulty.estimated_level)
        if stage and hasattr(stage.difficulty, "estimated_level")
        else str(getattr(profile, "learner_level", "zero_beginner") if profile else state_plan.learner_level)
    )
    binding_plan = write_presentation_bindings(
        project_id, legacy, evidence_plan, activity_plan, state_plan, learner_level, mapping,
    )
    alignment = stage.alignment if stage else EvidenceAlignmentReport.model_validate(
        read_json(project_id, "quality/evidence_alignment_report.json") or {}
    )
    readiness = write_presentation_readiness(
        project_id, legacy, evidence_plan, activity_plan, binding_plan, alignment,
        binding_strategy="abstract",
    )
    if binding_plan.state == "blocked" or readiness.state == "blocked":
        blocking = tuple([*binding_plan.blocking, *readiness.blocking])
        _remove_media_blocked_artifacts(project_id)
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="presentation_readiness")
        return _ProductionMediaFinalization(
            state="blocked", reconciliation=reconciliation, mapping=mapping, provenance=provenance,
            teacher_plan=teacher_plan, binding_plan=binding_plan, readiness=readiness, blocking=blocking,
        )
    return _ProductionMediaFinalization(
        state="pass", reconciliation=reconciliation, legacy=legacy, mapping=mapping,
        provenance=provenance, teacher_plan=teacher_plan, binding_plan=binding_plan,
        readiness=readiness,
    )


def _remove_media_blocked_artifacts(project_id: str) -> None:
    _remove_project_artifacts(project_id, (
        "blueprints/lesson_blueprint.json",
        "blueprints/interaction_plan.json",
        "blueprints/media_plan.json",
        "presentation/legacy_component_mapping.json",
        "presentation/legacy_blueprint_provenance.json",
        "presentation/presentation_teacher_plan.json",
        "presentation/activity_bindings.json",
        "presentation/binding_quality_report.json",
        "quality/presentation_readiness_report.json",
    ))


def _read_artifact_model(project_id: str, path: str, model_type):
    payload = read_json(project_id, path)
    return model_type.model_validate(payload) if isinstance(payload, dict) else None


def _build_bindings_from_canonical_mapping(
    blueprint,
    evidence_plan,
    activity_plan,
    state_plan,
    learner_level: str,
    mapping_plan,
) -> PresentationBindingPlan:
    """Resolve renderer targets only from the adapter's deterministic mapping."""
    from .presentation_bindings import check_activity_bindings

    activities = {activity.activity_id: activity for activity in activity_plan.activities}
    evidence = {item.evidence_id: item for item in evidence_plan.evidence_specs}
    bindings: list[PresentationBinding] = []
    blocking: list[str] = []
    for mapping in mapping_plan.mappings:
        activity = activities.get(mapping.activity_id)
        if activity is None:
            continue
        if mapping.legacy_slide_id is None:
            blocking.append(
                f"Canonical mapping '{mapping.binding_id}' has no legacy slide target; no final slide_id=0 placeholder is allowed."
            )
            continue
        teacher_only = not mapping.learner_visible
        modes = set(activity.allowed_presentation_modes or [])
        if teacher_only:
            modes.update({"speaker_notes", "teacher_observation"})
        else:
            if "html_interactive" in modes:
                modes.add("html_classroom")
            if "pptx_classroom" in modes:
                modes.add("speaker_notes")
            modes.update({"html_interactive", "html_classroom", "pptx_classroom", "speaker_notes"})
        for evidence_id in mapping.evidence_ids:
            if evidence_id not in evidence:
                continue
            bindings.append(PresentationBinding(
                binding_id=f"{mapping.binding_id}_{evidence_id}",
                activity_id=mapping.activity_id,
                evidence_id=evidence_id,
                slide_id=mapping.legacy_slide_id,
                component_id=mapping.legacy_component_id,
                presentation_modes=sorted(modes),
                binding_confidence=1.0,
                binding_reason="canonical_presentation_adapter_mapping",
                teacher_note_policy="include_evidence_claim_pass_fail",
            ))
    return check_activity_bindings(
        blueprint, evidence_plan, activity_plan, state_plan,
        PresentationBindingPlan(bindings=bindings, blocking=blocking), learner_level,
    )


def _write_presentation_revision_artifact(project_id: str, *, blocking: list[str], stage: str) -> None:
    write_json(project_id, "quality/presentation_revision_plan.json", {
        "schema": "hanclassstudio.presentation_revision_plan.v1",
        "state": "blocked",
        "blocked_stage": stage,
        "blocking_issues": list(dict.fromkeys(str(item) for item in blocking))[:20],
        "message": "Presentation production is blocked. Revise the authoritative upstream artifact and rerun; no legacy fallback is permitted.",
        "authoritative_inputs": [
            "learning/learning_state_plan.json",
            "learning/evidence_plan.json",
            "learning/activity_plan.json",
            "quality/evidence_alignment_report.json",
            "presentation/presentation_blueprint.json",
        ],
    })


def _prepare_design_and_kernel(project_id: str) -> tuple[SourceMaterial, LessonProfile, TeachingCandidates, list[Any], Any, Any, LearningStatePlan, EvidencePlan, ActivityPlan, EvidenceAlignmentReport]:
    source = read_model(project_id, "source_material.json", SourceMaterial)
    profile = read_model(project_id, "lesson_profile.json", LessonProfile)
    if not source or not profile:
        raise ValueError("Project needs source material and lesson profile")

    write_spec_artifacts(project_id, source, profile)
    candidates = extract_candidates(source)
    write_json(project_id, "analysis/teaching_candidates.json", candidates.model_dump(mode="json"))
    learner_model = build_learner_model(profile)
    write_json(project_id, "analysis/learner_model.json", learner_model.model_dump(mode="json"))
    language_items = build_language_items(candidates, learner_model)
    write_json(project_id, "analysis/language_items.json", [item.model_dump(mode="json") for item in language_items])

    source_lesson = build_source_lesson_profile(source)
    write_json(project_id, "analysis/source_lesson_profile.json", source_lesson.model_dump(mode="json"))
    difficulty = build_difficulty_profile(source, profile, source_lesson)
    write_json(project_id, "analysis/difficulty_profile.json", difficulty.model_dump(mode="json"))
    inventory = build_language_inventory(source_lesson, difficulty, learner_model)
    for item in language_items:
        if item.item_type != "word" or not item.target_form or item.target_form in inventory.known_items:
            continue
        if item.target_form not in inventory.lesson_target_items:
            inventory.lesson_target_items.append(item.target_form)
        if item.target_form in inventory.off_level_items:
            inventory.off_level_items.remove(item.target_form)
    write_json(project_id, "analysis/language_inventory.json", inventory.model_dump(mode="json"))

    from .state_evidence_kernel import build_full_kernel

    state_plan, evidence_plan, activity_plan, alignment = build_full_kernel(
        profile,
        candidates,
        language_items,
        str(difficulty.estimated_level) if hasattr(difficulty, "estimated_level") else "zero_beginner",
        profile.scaffolding_language or "English",
    )
    write_json(project_id, "learning/learning_state_plan.json", state_plan.model_dump(mode="json", by_alias=True))
    write_json(project_id, "learning/evidence_plan.json", evidence_plan.model_dump(mode="json", by_alias=True))
    write_json(project_id, "learning/activity_plan.json", activity_plan.model_dump(mode="json", by_alias=True))
    write_json(project_id, "quality/evidence_alignment_report.json", alignment.model_dump(mode="json", by_alias=True))
    return source, profile, candidates, language_items, learner_model, difficulty, state_plan, evidence_plan, activity_plan, alignment


def _compile_blueprint_stage(project_id: str, settings: ProviderSettings) -> _BlueprintStage:
    """Run design through canonical presentation and the compatibility adapter."""
    if settings.llm.provider != "deterministic":
        raise ProviderError(
            f"LLM provider '{settings.llm.provider}' is not migrated to the State-Evidence production contract; "
            "complete upstream analysis migration before using it. No direct Source-to-Slides fallback is available."
        )

    _remove_project_artifacts(project_id, PRODUCTION_RESET_ARTIFACTS)
    values = _prepare_design_and_kernel(project_id)
    (
        source, profile, candidates, language_items, learner_model, difficulty,
        state_plan, evidence_plan, activity_plan, alignment,
    ) = values
    base = dict(
        source=source,
        profile=profile,
        candidates=candidates,
        language_items=language_items,
        learner_model=learner_model,
        difficulty=difficulty,
        state_plan=state_plan,
        evidence_plan=evidence_plan,
        activity_plan=activity_plan,
        alignment=alignment,
    )

    abstract_bindings, canonical, shadow_report = write_presentation_canonical_artifacts(
        project_id, state_plan, evidence_plan, activity_plan, alignment,
        defer_canonical=True,
    )
    if alignment.state == "blocked":
        write_json(project_id, "quality/kernel_revision_plan.json", {
            "schema": "hanclassstudio.kernel_revision_plan.v1",
            "state": "blocked",
            "blocking_issues": alignment.blocking[:10],
            "message": "Evidence alignment blocked. Canonical presentation, legacy compatibility, media, render, and export are stopped.",
        })
        return _BlueprintStage(**base, abstract_bindings=abstract_bindings, blocked=True)
    if canonical is None or abstract_bindings.state == "blocked":
        blocking = list(abstract_bindings.blocking) or ["Canonical presentation compiler produced no blueprint."]
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="canonical_presentation")
        return _BlueprintStage(**base, abstract_bindings=abstract_bindings, blocked=True)

    teacher_plan = write_presentation_teacher_plan(
        project_id, canonical, evidence_plan, activity_plan,
    )
    from .presentation_eligibility import evaluate_production_presentation_eligibility

    eligibility = evaluate_production_presentation_eligibility(
        state_plan, evidence_plan, activity_plan, canonical, teacher_plan, candidates,
    )
    write_json(
        project_id,
        "quality/production_presentation_eligibility_report.json",
        eligibility.model_dump(mode="json", by_alias=True),
    )
    if eligibility.state == "blocked":
        _write_presentation_revision_artifact(
            project_id, blocking=eligibility.blocking, stage="production_presentation_eligibility",
        )
        return _BlueprintStage(
            **base,
            abstract_bindings=abstract_bindings,
            canonical=canonical,
            teacher_plan=teacher_plan,
            eligibility=eligibility,
            blocked=True,
        )

    content_plan, content_report, canonical = write_presentation_content_artifacts(
        project_id,
        state_plan,
        evidence_plan,
        activity_plan,
        abstract_bindings,
        canonical,
        language_items,
        allow_planned_audio=True,
        write_canonical=False,
    )
    if content_report.state == "blocked":
        _write_presentation_revision_artifact(project_id, blocking=content_report.blocking, stage="presentation_content")
        return _BlueprintStage(**base, abstract_bindings=abstract_bindings, canonical=canonical, content_plan=content_plan, blocked=True)

    media_request_report = write_presentation_media_request_artifacts(project_id)
    media_request_payload = read_json(project_id, "presentation/presentation_media_request_plan.json")
    media_request_plan = PresentationMediaRequestPlan.model_validate(media_request_payload) if media_request_payload else None
    if media_request_report.state == "blocked" or media_request_plan is None:
        blocking = media_request_report.blocking or ["Presentation media request plan is missing."]
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="presentation_media_requests")
        return _BlueprintStage(**base, abstract_bindings=abstract_bindings, canonical=canonical, content_plan=content_plan, media_request_plan=media_request_plan, blocked=True)

    # The final canonical artifact is materialized only after its content and
    # media-request contracts exist.  The in-memory skeleton above is never a
    # production source of truth.
    write_json(
        project_id,
        "presentation/presentation_blueprint.json",
        canonical.model_dump(mode="json", by_alias=True),
    )

    try:
        legacy, mapping, provenance = write_legacy_compatibility_artifacts(
            project_id,
            canonical,
            content_plan,
            media_request_plan,
            allow_planned_media=True,
            evidence_plan=evidence_plan,
            activity_plan=activity_plan,
        )
    except Exception as exc:
        from .blueprint_compatibility import PresentationAdapterError

        if not isinstance(exc, PresentationAdapterError):
            raise
        blocking = (f"Canonical presentation adapter rejected production mode: {exc}",)
        eligibility.state = "blocked"
        if "PRODUCTION_PRESENTATION_MODE_UNSUPPORTED" not in eligibility.error_codes:
            eligibility.error_codes.append("PRODUCTION_PRESENTATION_MODE_UNSUPPORTED")
        eligibility.blocking.extend(item for item in blocking if item not in eligibility.blocking)
        write_json(
            project_id,
            "quality/production_presentation_eligibility_report.json",
            eligibility.model_dump(mode="json", by_alias=True),
        )
        _write_presentation_revision_artifact(project_id, blocking=list(blocking), stage="legacy_adapter")
        return _BlueprintStage(
            **base,
            abstract_bindings=abstract_bindings,
            canonical=canonical,
            content_plan=content_plan,
            media_request_plan=media_request_plan,
            teacher_plan=teacher_plan,
            eligibility=eligibility,
            blocked=True,
        )
    teacher_payload = read_json(project_id, "presentation/presentation_teacher_plan.json")
    resolved_teacher_plan = (
        PresentationTeacherPlan.model_validate(teacher_payload)
        if teacher_payload else teacher_plan
    )
    if legacy is None or mapping.state == "blocked":
        blocking = mapping.blocking or ["Canonical presentation could not be mapped to the legacy renderer contract."]
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="legacy_adapter")
        return _BlueprintStage(
            **base,
            abstract_bindings=abstract_bindings,
            canonical=canonical,
            content_plan=content_plan,
            media_request_plan=media_request_plan,
            mapping=mapping,
            provenance=provenance,
            teacher_plan=resolved_teacher_plan,
            eligibility=eligibility,
            blocked=True,
        )

    learner_level = str(difficulty.estimated_level) if hasattr(difficulty, "estimated_level") else "zero_beginner"
    binding_plan = write_presentation_bindings(
        project_id, legacy, evidence_plan, activity_plan, state_plan, learner_level, mapping,
    )
    readiness = write_presentation_readiness(
        project_id, legacy, evidence_plan, activity_plan, binding_plan, alignment,
        binding_strategy="abstract",
    )
    if binding_plan.state == "blocked" or readiness.state == "blocked":
        blocking = [*binding_plan.blocking, *readiness.blocking]
        _write_presentation_revision_artifact(project_id, blocking=blocking, stage="presentation_readiness")
        return _BlueprintStage(
            **base,
            abstract_bindings=abstract_bindings,
            canonical=canonical,
            content_plan=content_plan,
            media_request_plan=media_request_plan,
            legacy=legacy,
            mapping=mapping,
            provenance=provenance,
            binding_plan=binding_plan,
            readiness=readiness,
            teacher_plan=resolved_teacher_plan,
            eligibility=eligibility,
            blocked=True,
        )

    _mark_presentation_shadow_compatible(project_id, shadow_report)
    return _BlueprintStage(
        **base,
        abstract_bindings=abstract_bindings,
        canonical=canonical,
        content_plan=content_plan,
        media_request_plan=media_request_plan,
        legacy=legacy,
        mapping=mapping,
        provenance=provenance,
        binding_plan=binding_plan,
        readiness=readiness,
        teacher_plan=resolved_teacher_plan,
        eligibility=eligibility,
    )


def _mark_presentation_shadow_compatible(project_id: str, report) -> None:
    """Keep the historical report path while recording a production contract."""
    from .presentation_blueprint import SHADOW_REPORT_PATH

    report.compatibility_contract_valid = True
    if "production canonical presentation" not in report.warnings:
        report.warnings.append("Canonical presentation and legacy compatibility artifacts are production-owned.")
    write_json(project_id, SHADOW_REPORT_PATH, report.model_dump(mode="json", by_alias=True))


def run_blueprint_stage(project_id: str, settings: ProviderSettings) -> ProjectState:
    """Run State-Evidence through canonical presentation and stop before media."""
    if production_blueprint_stage_is_current(project_id):
        return get_project_state(project_id)
    _compile_blueprint_stage(project_id, settings)
    return get_project_state(project_id)


def render_and_check(
    project_id: str,
    project_root: Path,
    profile: LessonProfile,
    blueprint: LessonBlueprint,
    manifest: AssetManifest,
    candidates: TeachingCandidates | None = None,
    language_items: list | None = None,
    learner_model=None,
    render_mode: str = "debug",
) -> QualityReport:
    preliminary = QualityReport(suggestions=["Rendering in progress; final quality gate runs after HTML output."])
    from .models import PresentationBindingPlan as _PBP
    binding_data = read_json(project_id, "presentation/activity_bindings.json")
    activity_bindings = _PBP(**binding_data) if binding_data else None
    render_lesson(project_root, profile, blueprint, manifest, preliminary, render_mode=render_mode, activity_bindings=activity_bindings)
    report = check_quality(project_root, blueprint, manifest)
    render_lesson(project_root, profile, blueprint, manifest, report, render_mode=render_mode, activity_bindings=activity_bindings)
    write_model(project_id, "quality_report.json", report)
    write_text(project_id, "quality/quality_summary.md", "\n".join(["# Quality Summary", "", f"State: {report.state}", *report.blocking, *report.warnings, *report.passed]))

    # Generate classroom HTML separately
    render_lesson(project_root, profile, blueprint, manifest, report, render_mode="classroom", activity_bindings=activity_bindings)

    # Learner comprehension artifacts
    if learner_model is not None and language_items is not None:
        seq_plan = plan_comprehensible_input(language_items, learner_model)
        write_json(project_id, "analysis/input_sequence_plan.json", seq_plan.model_dump(mode="json"))
        comp_report = check_comprehensibility(blueprint, language_items, learner_model)
        write_json(project_id, "quality/comprehensibility_report.json", comp_report.model_dump(mode="json"))

    # Classroom quality gate
    classroom_report = check_classroom_quality(blueprint, candidates)
    write_json(project_id, "quality/classroom_quality_report.json", classroom_report.model_dump(mode="json"))

    # Syllabus-aware allowed text plan and off-level check
    if blueprint and profile:
        from .models import DifficultyProfile as _DP, LanguageInventory as _LI, LearnerModel as _LM
        from .realization_engine import build_presentation_plan, check_realization as _check_real
        diff_data = read_json(project_id, "analysis/difficulty_profile.json")
        inv_data = read_json(project_id, "analysis/language_inventory.json")
        diff = _DP.model_validate(diff_data) if diff_data else _DP()
        inv = _LI.model_validate(inv_data) if inv_data else _LI()
        atp = build_allowed_text_plan(blueprint, inv, diff)
        write_json(project_id, "analysis/allowed_text_plan.json", atp.model_dump(mode="json"))
        off_report = check_off_level(blueprint, atp, inv, diff)
        write_json(project_id, "quality/off_level_report.json", off_report.model_dump(mode="json"))
        # Pedagogical realization check
        zblevel = "zero_beginner" if getattr(diff, "estimated_level", "zero_beginner") in ("zero_beginner", "beginner") else "beginner"
        pp = build_presentation_plan(blueprint, zblevel)
        write_json(project_id, "analysis/presentation_plan.json", pp.model_dump(mode="json"))
        real_report = _check_real(blueprint, zblevel)
        write_json(project_id, "quality/realization_report.json", real_report.model_dump(mode="json"))

        # Courseware Review Agent
        from .review_agent import review_blueprint, build_revision_plan
        from .storage import read_json as _rj
        language_items = _rj(project_id, "analysis/language_items.json") or []
        alignment_data = _rj(project_id, "quality/evidence_alignment_report.json") if _rj(project_id, "quality/evidence_alignment_report.json") else None
        review_report = review_blueprint(blueprint, zblevel, profile.scaffolding_language if profile else "English", language_items, alignment_data)
        write_json(project_id, "quality/courseware_review_report.json", review_report.model_dump(mode="json"))
        if review_report.state == "blocked":
            rev_plan = build_revision_plan(review_report, blueprint)
            write_json(project_id, "blueprints/revision_plan.json", rev_plan.model_dump(mode="json"))

    return report


def run_full_pipeline(
    project_id: str,
    project_root: Path,
    settings: ProviderSettings,
    force_export: bool = False,
    enable_presentation_parity_shadow: bool = False,
    enable_presentation_adapter_assessment: bool = False,
    enable_presentation_content_shadow: bool = False,
    enable_presentation_asset_reconciliation_shadow: bool = False,
    enable_presentation_media_request_shadow: bool = False,
    enable_presentation_media_projection_shadow: bool = False,
    enable_v2_internal_html_cutover: bool = False,
) -> ProjectState:
    stage = _compile_blueprint_stage(project_id, settings)
    if stage.blocked or stage.legacy is None:
        return get_project_state(project_id)

    # Canonical media requests are production-owned.  Existing media providers
    # remain renderer-facing for this phase, but receive only the adapted
    # compatibility blueprint.
    manifest = generate_project_media(
        project_root,
        stage.legacy,
        settings,
        preserve_media_origin_trace=True,
        strict_provider=True,
    )
    finalization = finalize_production_media_contract(project_id, manifest, stage=stage)
    if finalization.state == "blocked" or finalization.legacy is None:
        return get_project_state(project_id)
    legacy = finalization.legacy

    if enable_presentation_media_projection_shadow or enable_v2_internal_html_cutover:
        from .presentation_media_projection import run_presentation_media_projection_audit

        run_presentation_media_projection_audit(project_id, manifest)
    if enable_presentation_parity_shadow:
        from .presentation_parity import run_presentation_parity_harness

        run_presentation_parity_harness(project_id)
    if enable_presentation_adapter_assessment:
        from .presentation_adapter_assessment import run_presentation_adapter_assessment

        run_presentation_adapter_assessment(project_id)

    write_json(project_id, "assets/data/attribution.json", {"schema": "hanclassstudio.attribution.v1", "items": []})
    report = render_and_check(
        project_id,
        project_root,
        stage.profile,
        legacy,
        manifest,
        stage.candidates,
        stage.language_items,
        stage.learner_model,
    )

    if enable_v2_internal_html_cutover:
        from .v2_cutover_readiness import run_v2_internal_html_cutover

        run_v2_internal_html_cutover(
            project_id, project_root, stage.profile, manifest, report,
            enabled=True, require_courseware_review=True,
        )

    # A blocked quality report produces review/revision artifacts only.  It may
    # never mutate the adapter output or silently fall back to a legacy author.
    if report.state != "blocked":
        clear_stale_state(
            project_id,
            stages={"profile", "learning", "design", "presentation", "media", "render", "quality", "delivery"},
        )
        if not release_quality_gate_blockers(project_id):
            zip_output(project_id, force=force_export)
    return get_project_state(project_id)
