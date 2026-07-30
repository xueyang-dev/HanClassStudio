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


class PresentationAdapterError(ValueError):
    """Raised when a canonical mode has no explicit legacy projection."""


# This is the production adapter contract.  Every learner mode has an explicit
# projection; ``None`` means a deterministic static page, never an implicit
# fallback for an unknown mode.
MODE_ADAPTER_MATRIX = {
    "choice_response": {"slide_type": "PracticeSlide", "component_type": "VocabularyFlipCard", "title": "选择练习"},
    "listening_choice": {"slide_type": "PracticeSlide", "component_type": "ListenAndChoose", "title": "听音选择"},
    "matching_response": {"slide_type": "PracticeSlide", "component_type": "MatchGame", "title": "匹配练习"},
    "guided_response": {"slide_type": "PracticeSlide", "component_type": None, "title": "引导回应"},
    "role_play_response": {"slide_type": "DialogueSlide", "component_type": None, "title": "角色练习"},
    "character_formation": {"slide_type": "ReadingSlide", "component_type": "CharacterFormation", "title": "汉字练习"},
    "teacher_observation": {"slide_type": "PracticeSlide", "component_type": None, "title": "教师支持"},
}
STRUCTURAL_SLIDE_TYPES = {
    "lesson_opening": "CoverSlide",
    "route_preview": "ObjectiveSlide",
    "input_modeling": "ReadingSlide",
    "consolidation_summary": "SummarySlide",
}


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
    teacher_units = [unit for unit in blueprint.presentation_units if unit.teacher_channel_reference]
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
    teacher_start = len(slides) + 1
    slides.extend(
        _teacher_support_slide(index, unit)
        for index, unit in enumerate(teacher_units, start=teacher_start)
    )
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
    content_by_id = {item.id: item for item in (content_plan.content_items if content_plan else [])}
    mappings: list[LegacyComponentMapping] = []
    blocking: list[str] = []
    unit_to_slide: dict[str, LessonSlide] = {}
    learner_units = [unit for unit in canonical.presentation_units if not unit.teacher_channel_reference]
    teacher_units = [unit for unit in canonical.presentation_units if unit.teacher_channel_reference]
    learner_slides = [slide for slide in legacy.slides if not slide.teacher_only]
    teacher_slides = [slide for slide in legacy.slides if slide.teacher_only]
    unit_to_slide.update({unit.presentation_unit_id: slide for unit, slide in zip(learner_units, learner_slides)})
    unit_to_slide.update({unit.presentation_unit_id: slide for unit, slide in zip(teacher_units, teacher_slides)})
    for unit in canonical.presentation_units:
        content_item = content_by_id.get(unit.content_item_id or "")
        slide = unit_to_slide.get(unit.presentation_unit_id)
        if slide is None:
            blocking.append(f"Canonical presentation unit '{unit.presentation_unit_id}' has no legacy slide mapping.")
            mappings.append(_mapping_for_unit(unit, content_item, None, None, learner_visible=not unit.teacher_channel_reference))
            continue
        component = slide.components[0] if slide.components else None
        mappings.append(_mapping_for_unit(unit, content_item, slide, component, learner_visible=not unit.teacher_channel_reference))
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
    reconciled_content_fingerprint: str = "",
) -> LegacyBlueprintProvenance:
    """Summarize the deterministic adapter contract for audits and staleness."""
    return LegacyBlueprintProvenance(
        state=mapping.state,
        source_artifacts=[*canonical.source_artifacts, CANONICAL_BLUEPRINT_PATH, MAPPING_PATH],
        canonical_blueprint_fingerprint=_fingerprint(canonical),
        legacy_blueprint_fingerprint=_fingerprint(legacy),
        reconciled_content_fingerprint=reconciled_content_fingerprint,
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
    mode = unit.presentation_mode
    if mode not in MODE_ADAPTER_MATRIX:
        raise PresentationAdapterError(
            f"Unsupported canonical presentation mode '{mode}' for unit '{unit.presentation_unit_id}'."
        )
    if content_item is not None and content_item.presentation_mode != mode:
        raise PresentationAdapterError(
            f"Canonical/content presentation mode mismatch for unit '{unit.presentation_unit_id}': "
            f"canonical={mode}, content={content_item.presentation_mode}."
        )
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
        slide_type=STRUCTURAL_SLIDE_TYPES.get(unit.structural_role, MODE_ADAPTER_MATRIX.get(mode, {}).get("slide_type", "PracticeSlide")),
        layout_variant="canonical_compatibility",
        title=unit.title or MODE_ADAPTER_MATRIX.get(mode, {}).get("title", "课堂活动"),
        content_blocks=[
            ContentBlock(id=f"unit_{index}_content_{content_index}", text=content)
            for content_index, content in enumerate(_display_content(unit, content_item), start=1)
        ],
        components=components,
    )


def _teacher_support_slide(index: int, unit) -> LessonSlide:
    return LessonSlide(
        id=index,
        slide_type="PracticeSlide",
        layout_variant="teacher_support",
        title="教师支持",
        content_blocks=[
            ContentBlock(id=f"teacher_{index}_instruction", text="教师观察并记录学习证据。"),
            ContentBlock(id=f"teacher_{index}_remediation", text="根据学生表现进行示范、支架或再次练习。"),
        ],
        components=[],
        teacher_only=True,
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
            *(option.text for option in content_item.options),
            *(f"{pair.left} ↔ {pair.right}" for pair in content_item.matching_pairs),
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
    mode = content_item.presentation_mode if content_item else unit.presentation_mode
    if mode not in MODE_ADAPTER_MATRIX:
        raise PresentationAdapterError(
            f"Unsupported canonical presentation mode '{mode}' for unit '{unit.presentation_unit_id}'."
        )
    if unit.unit_role == "structural":
        return []
    def diagnostic_data(data: dict) -> dict:
        if include_diagnostic_trace:
            return {**data, "_shadow_trace": {
                **unit.trace.model_dump(mode="json"),
                "content_item_id": content_item.id if content_item else "",
            }}
        return data

    if content_item and mode == "listening_choice":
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
    if content_item and mode == "matching_response":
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
    if content_item and mode == "choice_response":
        display_items = [option.text for option in content_item.options]
    if mode == "character_formation":
        character = display_items[0] if display_items else ""
        if not character:
            return []
        return [SlideComponent(
            id=f"unit_{index}_character",
            component_type="CharacterFormation",
            title="汉字结构",
            data=diagnostic_data({
                "character": character,
                "parts": list(character),
                "explanation": content_item.prompt if content_item else "观察目标汉字的结构。",
            }),
        )]
    if mode == "choice_response" and display_items:
        return [SlideComponent(
            id=f"unit_{index}_choice",
            component_type="VocabularyFlipCard",
            data=diagnostic_data({
                "items": [
                    {
                        "word": content,
                        "audio_key": f"unit_{index}_choice_{item_index}",
                        "audio_text": content,
                    }
                    for item_index, content in enumerate(display_items, start=1)
                ],
            }),
        )]
    if mode == "guided_response" and include_diagnostic_trace and display_items:
        # Diagnostic parity retains a registered trace carrier for historical
        # fixtures. Production guided units remain explicit static pages.
        return [SlideComponent(
            id=f"unit_{index}_diagnostic_guided",
            component_type="VocabularyFlipCard",
            data=diagnostic_data({
                "items": [{"word": content} for content in display_items],
            }),
        )]
    # guided_response and role_play_response are explicit static pages. Their
    # approved prompt/options remain content blocks; no other mode is guessed.
    return []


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
        structural_role=unit.structural_role or unit.unit_role,
        learner_visible=learner_visible,
        trace=unit.trace,
    )
