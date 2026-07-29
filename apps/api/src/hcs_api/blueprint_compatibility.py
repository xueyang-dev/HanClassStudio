"""Deterministic adapter from canonical presentation to legacy render inputs."""

from __future__ import annotations

import hashlib
import json

from .models import (
    CanonicalPresentationBlueprint,
    ContentBlock,
    LegacyBlueprintProvenance,
    LegacyComponentMapping,
    LegacyComponentMappingPlan,
    LessonBlueprint,
    LessonSlide,
    PresentationContentPlan,
    PresentationMediaRequestPlan,
    SlideComponent,
)
from .presentation_content import content_item_is_complete


CANONICAL_BLUEPRINT_PATH = "presentation/presentation_blueprint.json"
LEGACY_BLUEPRINT_PATH = "blueprints/lesson_blueprint.json"
MAPPING_PATH = "presentation/legacy_component_mapping.json"
PROVENANCE_PATH = "presentation/legacy_blueprint_provenance.json"


def adapt_canonical_presentation_blueprint(
    blueprint: CanonicalPresentationBlueprint,
    content_plan: PresentationContentPlan | None = None,
    media_request_plan: PresentationMediaRequestPlan | None = None,
    *,
    allow_planned_media: bool = False,
    include_diagnostic_trace: bool = False,
) -> LessonBlueprint:
    """Project canonical units into the existing renderer contract.

    This function does not read source material and does not select activities,
    evidence, layout, or pedagogy.  It only serializes already-approved units
    into the legacy shape.  Trace is emitted by
    :func:`build_legacy_component_mapping`, never embedded in learner payload.
    """
    learner_units = [unit for unit in blueprint.presentation_units if not unit.teacher_channel_reference]
    content_by_id = {item.id: item for item in (content_plan.content_items if content_plan else [])}
    request_by_content = {
        request.content_item_id: request
        for request in (media_request_plan.requests if media_request_plan else [])
    }
    slides = [
        _slide_for_unit(
            index,
            unit,
            content_by_id.get(unit.content_item_id or ""),
            request_by_content.get(unit.content_item_id or ""),
            content_plan is not None,
            allow_planned_media=allow_planned_media,
            include_diagnostic_trace=include_diagnostic_trace,
        )
        for index, unit in enumerate(learner_units, start=1)
    ]
    vocabulary = list(dict.fromkeys(
        block.text
        for slide in slides
        for block in slide.content_blocks
        if block.text
    ))
    return LessonBlueprint(
        lesson_title=blueprint.lesson_title,
        key_vocabulary=[{"word": item} for item in vocabulary],
        slides=slides,
        artifact_role="legacy_compatibility",
        canonical_source_artifact=CANONICAL_BLUEPRINT_PATH,
        provenance_artifact=PROVENANCE_PATH,
    )


def build_legacy_component_mapping(
    canonical: CanonicalPresentationBlueprint,
    legacy: LessonBlueprint,
    content_plan: PresentationContentPlan | None = None,
) -> LegacyComponentMappingPlan:
    """Create the non-learner-facing unit/slide/component trace."""
    learner_slides = iter(legacy.slides)
    content_by_id = {item.id: item for item in (content_plan.content_items if content_plan else [])}
    mappings: list[LegacyComponentMapping] = []
    blocking: list[str] = []
    for unit in canonical.presentation_units:
        content_item = content_by_id.get(unit.content_item_id or "")
        if unit.teacher_channel_reference:
            mappings.append(_mapping_for_unit(unit, content_item, None, None, learner_visible=False))
            continue
        slide = next(learner_slides, None)
        if slide is None:
            blocking.append(f"Canonical presentation unit '{unit.presentation_unit_id}' has no legacy slide mapping.")
            mappings.append(_mapping_for_unit(unit, content_item, None, None, learner_visible=True))
            continue
        component = slide.components[0] if slide.components else None
        mappings.append(_mapping_for_unit(unit, content_item, slide, component, learner_visible=True))
    return LegacyComponentMappingPlan(
        state="blocked" if blocking else "pass",
        mappings=mappings,
        canonical_blueprint_fingerprint=_fingerprint(canonical),
        legacy_blueprint_fingerprint=_fingerprint(legacy),
        warnings=[],
        blocking=blocking,
    )


def build_legacy_blueprint_provenance(
    canonical: CanonicalPresentationBlueprint,
    legacy: LessonBlueprint,
    mapping: LegacyComponentMappingPlan,
    upstream_artifact_fingerprints: dict[str, str] | None = None,
) -> LegacyBlueprintProvenance:
    """Summarize the deterministic adapter contract for audits and staleness."""
    return LegacyBlueprintProvenance(
        state=mapping.state,
        source_artifacts=[*canonical.source_artifacts, CANONICAL_BLUEPRINT_PATH, MAPPING_PATH],
        canonical_blueprint_fingerprint=_fingerprint(canonical),
        legacy_blueprint_fingerprint=_fingerprint(legacy),
        presentation_unit_count=len(canonical.presentation_units),
        legacy_slide_count=len(legacy.slides),
        legacy_component_count=sum(len(slide.components) for slide in legacy.slides),
        learner_visible_mapping_count=sum(item.learner_visible for item in mapping.mappings),
        upstream_artifact_fingerprints=dict(upstream_artifact_fingerprints or {}),
        warnings=list(mapping.warnings),
        blocking=list(mapping.blocking),
    )


def _fingerprint(model) -> str:
    payload = json.dumps(
        model.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _slide_for_unit(
    index: int,
    unit,
    content_item,
    media_request,
    content_supplied: bool,
    *,
    allow_planned_media: bool,
    include_diagnostic_trace: bool,
) -> LessonSlide:
    if content_supplied and (
        content_item is None
        or not content_item_is_complete(content_item, allow_planned_audio=allow_planned_media)
    ):
        components: list[SlideComponent] = []
    else:
        components = _components_for_unit(
            index,
            unit,
            content_item,
            media_request,
            allow_planned_media=allow_planned_media,
            include_diagnostic_trace=include_diagnostic_trace,
        )
    return LessonSlide(
        id=index,
        slide_type="PracticeSlide",
        layout_variant="canonical_compatibility",
        title=unit.presentation_mode.replace("_", " ").title(),
        content_blocks=[
            ContentBlock(id=f"unit_{index}_content_{content_index}", text=content)
            for content_index, content in enumerate(_display_content(unit, content_item), start=1)
        ],
        components=components,
    )


def _display_content(unit, content_item) -> list[str]:
    if content_item is None:
        return list(unit.learner_facing_content)
    return list(dict.fromkeys(
        value
        for value in [
            content_item.prompt,
            *content_item.learner_instructions,
            *content_item.display_items,
            content_item.learner_safe_hint,
        ]
        if value
    ))


def _components_for_unit(
    index: int,
    unit,
    content_item,
    media_request,
    *,
    allow_planned_media: bool,
    include_diagnostic_trace: bool,
) -> list[SlideComponent]:
    def diagnostic_data(data: dict) -> dict:
        if include_diagnostic_trace:
            return {**data, "_shadow_trace": {
                **unit.trace.model_dump(mode="json"),
                "content_item_id": content_item.id if content_item else "",
            }}
        return data

    if content_item and content_item.presentation_mode == "listening_choice":
        audio = next(
            (
                item for item in content_item.audio_asset_refs
                if item.availability == "available"
                or (allow_planned_media and item.availability == "planned")
            ),
            None,
        )
        if audio and content_item.options and content_item.accepted_responses:
            return [SlideComponent(
                id=f"unit_{index}_listen",
                component_type="ListenAndChoose",
                data=diagnostic_data({
                    "choices": [option.text for option in content_item.options],
                    "answer": content_item.accepted_responses[0].normalized_value,
                    "audio_key": audio.asset_id,
                    "audio_text": content_item.accepted_responses[0].normalized_value,
                }),
            )]
        return []
    if content_item and content_item.presentation_mode == "matching_response":
        if content_item.matching_pairs:
            return [SlideComponent(
                id=f"unit_{index}_match",
                component_type="MatchGame",
                data=diagnostic_data({
                    "pairs": [{"left": pair.left, "right": pair.right} for pair in content_item.matching_pairs],
                }),
            )]
        return []
    display_items = content_item.display_items if content_item else unit.learner_facing_content
    if content_item and content_item.presentation_mode == "choice_response":
        display_items = [option.text for option in content_item.options]
    return [SlideComponent(
        id=f"unit_{index}_content",
        component_type="VocabularyFlipCard",
        data=diagnostic_data({"items": [{"word": content} for content in display_items]}),
    )]


def _mapping_for_unit(unit, content_item, slide, component, *, learner_visible: bool) -> LegacyComponentMapping:
    return LegacyComponentMapping(
        mapping_id=f"map_{unit.presentation_unit_id}",
        presentation_unit_id=unit.presentation_unit_id,
        binding_id=unit.binding_id,
        activity_id=unit.activity_id,
        evidence_ids=list(unit.evidence_ids),
        content_item_id=content_item.id if content_item else None,
        legacy_slide_id=slide.id if slide else None,
        legacy_component_id=component.id if component else None,
        structural_role=unit.unit_role,
        learner_visible=learner_visible,
        trace=unit.trace,
    )
