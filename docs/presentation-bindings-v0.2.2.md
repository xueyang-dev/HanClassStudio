# Presentation Contracts And Bindings

**Status**: State–Evidence production cutover contract

**Production**: canonical presentation → deterministic legacy adapter → v1 renderer binding path

**Diagnostic path**: parity and internal rendered-output reports

## Why This Layer Exists

The State-Evidence Kernel is presentation-independent. It defines learner states, goals, evidence, and activities, but it must not know about slide IDs, component IDs, DOM nodes, PPTX layouts, fonts, colors, or renderer coordinates.

The presentation layer translates already-approved activities and evidence into renderer-neutral content and presentation units. It does not create goals, evidence, or activities and does not judge pedagogical validity.

## Two Binding Models During Migration

### v1 renderer binding

`presentation/activity_bindings.json` maps activity/evidence trace to an existing legacy slide and component:

```text
Canonical Presentation Blueprint
→ deterministic legacy LessonBlueprint adapter
→ v1 PresentationBinding with slide_id/component_id
→ existing HTML/PPTX renderers
```

It remains necessary for the existing renderer contract. It is a compatibility projection, not an authoring surface and not pedagogical authority.

### v2 abstract binding

`presentation/abstract_activity_bindings.json` maps approved activities and evidence to abstract presentation modes:

```text
LearningActivity + EvidenceSpec
→ AbstractPresentationBinding
→ Canonical Presentation Blueprint
→ compatibility adapter
```

The abstract model uses stable activity, evidence, content, and presentation-unit references. It has no `slide_id`, `component_id`, layout coordinates, font/color data, or exact renderer component identity.

## Canonical Production Presentation Flow

```text
Learning State / Evidence / Activity / Language artifacts
→ presentation/presentation_content_plan.json
→ presentation/presentation_media_request_plan.json
→ presentation/abstract_activity_bindings.json
→ presentation/presentation_blueprint.json
→ media finalization and reconciled content
→ deterministic LegacyLessonBlueprint compatibility artifact
→ existing HTML/PPTX renderers
→ quality gates and export
```

Presentation Content owns component-neutral prompts, options, accepted-response projections, matching pairs, media references, learner-safe hints, and provenance. Evidence owns acceptance semantics; Activity owns interaction flow; the Binding owns presentation-mode mapping; the Canonical Blueprint owns ordered renderer-neutral units.

## Artifact Boundaries

The following must remain presentation-independent:

- `learning/learning_state_plan.json`
- `learning/evidence_plan.json`
- `learning/activity_plan.json`
- `quality/evidence_alignment_report.json`

Canonical v2 artifacts must not contain:

- new `LearningGoal`, `EvidenceSpec`, or `LearningActivity` objects;
- learner-state assumptions;
- `slide_id` or `component_id`;
- layout coordinates, font sizes, colors, or renderer styling;
- teacher-only observation notes in learner-facing content;
- quality verdict authority.

Legacy presentation IDs are allowed only in compatibility artifacts such as:

- `presentation/activity_bindings.json`;
- `blueprints/lesson_blueprint.json`;
- renderer-specific plans and manifests;
- shadow adapter output used only to validate compatibility.

`presentation/presentation_teacher_plan.json` is the production teacher-channel
artifact. `presentation/legacy_component_mapping.json` and
`presentation/legacy_blueprint_provenance.json` are the production trace and
fingerprint artifacts; they keep renderer IDs out of canonical learner content.

## Teacher Channel Boundary

Teacher-only evidence may route to speaker notes, teacher observation, teacher HTML, or diagnostic export. It must not receive a learner-facing mode or appear in learner prompts, options, answers, hints, or embedded learner data.

## Current Execution Status

Implementation note: the production orchestrator materializes content and media-request contracts, abstract bindings, and the canonical blueprint after evidence alignment, then enriches the canonical blueprint with reconciled asset references. The compiler and adapter remain deterministic; bindings do not generate content or pedagogy.

### Production

```text
State-Evidence kernel
→ canonical content/media/binding/presentation artifacts
→ presentation/legacy_component_mapping.json
→ presentation/legacy_blueprint_provenance.json
→ adapter-generated blueprints/lesson_blueprint.json
→ presentation/activity_bindings.json
→ media finalization and reconciliation
→ presentation readiness
→ existing HTML/PPTX renderers
→ export
```

### Diagnostic/internal

```text
Kernel
→ content/media contracts
→ abstract bindings
→ canonical blueprint
→ in-memory compatibility adapter
→ courseware/lesson_v2_internal.html
→ v2 rendered-output review
```

The internal route is disabled by default and uses whole-lesson routing. Its current learner-facing allowlist is:

- `listening_choice`
- `matching_response`

The production adapter matrix is explicit: `choice_response` uses the registered
`ChoiceQuestion`, listening/matching use `ListenAndChoose`/`MatchGame`,
`guided_response` is a static guided page, `role_play_response` is a dialogue
page, and `teacher_observation` is emitted through
`presentation_teacher_plan.json` to speaker notes or a teacher support slide.
`character_formation` has a compatibility projection to `CharacterFormation`
but is not production-eligible until source-grounded stroke/structure
provenance exists. Unknown modes are blocked; they are
not absorbed by a generic VocabularyFlipCard.

## Quality And Report Dependency

```text
Evidence Alignment
→ Presentation Content
→ Media Request
→ Abstract Binding / Canonical Blueprint
→ Presentation Readiness
→ Legacy Adapter
→ Media generation and asset reconciliation
→ deterministic adapter refresh from reconciled content
→ Render / Quality
→ Export

Parity, adapter assessment, projection, and internal rendered-output review are
diagnostic reports. They can explain a production run but do not replace the
authoritative artifacts or gates above.
```

A downstream warning cannot override an upstream blocked state. Shadow/parity
reports are diagnostic and must not authorize public export.

## Migration Rules

- Do not replace production renderers in the current phase.
- Do not read `lesson_blueprint.json` as pedagogical input for the v2 compiler.
- Do not route a partially supported lesson through mixed pedagogical authority; current internal routing is whole-lesson only.
- Do not use approximate text matching as authoritative media trace.
- Do not treat schema validity, structural parity, or DOM completeness as visual or pedagogical equivalence.
- Do not add another narrow metadata layer without a demonstrated product need.

## Next Milestone

The first production cutover is complete. The next milestone is upstream migration of non-deterministic LLM providers, followed by a teacher-led three-lesson pilot using the production canonical path. See [roadmap.md](roadmap.md).
