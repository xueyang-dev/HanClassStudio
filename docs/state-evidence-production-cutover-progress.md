# State–Evidence Production Cutover Progress

> Working branch: `codex/state-evidence-production-cutover`
> Baseline: `origin/main` at `51dcac8` (2026-07-29 Asia/Bangkok)

## Audit snapshot before implementation

### Real current production call graph

```text
POST /api/projects/{project_id}/pipeline
  → main.run_project_pipeline
  → pipeline.run_full_pipeline
  → source/profile/spec + candidate/learner/language analysis
  → state_evidence_kernel.build_full_kernel
  → learning state/evidence/activity + evidence alignment
  → write_presentation_shadow_artifacts
  → optional content/media shadow artifacts (feature flags default false)
  → generate_lesson_blueprint(source, profile, settings, candidates, language_items, project_id)
       ├─ deterministic: agents.build_blueprint(source, profile, ...)
       └─ other LLM provider: providers.generate_blueprint_with_llm(source, profile, ...)
  → write blueprints/lesson_blueprint.json
  → heuristic v1 presentation/activity bindings + readiness
  → media from legacy blueprint
  → HTML renderer / quality / classroom HTML / ZIP export
```

The State–Evidence kernel is therefore a gate before, but not the source of,
the production slide structure.

### Every current LessonBlueprint generation or mutation entry point

- `pipeline.generate_lesson_blueprint()` is the direct source/profile-to-slides
  dispatcher used by `run_full_pipeline()` and the standalone Blueprint API.
- `agents.build_blueprint()` is the deterministic direct Source → Slides builder.
- `providers.generate_blueprint_with_llm()` and `_blueprint_prompt()` ask an LLM
  for a complete `LessonBlueprint` including `slides[]`.
- `main.generate_blueprint()` (`POST .../blueprint`) calls the dispatcher directly.
- `main.save_blueprint()` (`PUT .../blueprint`) writes a caller-supplied legacy
  blueprint directly.
- Agent handoff permits edits to `blueprints/lesson_blueprint.json`; validation
  and render then consume those edits.
- `pipeline.render_and_check()` can auto-apply a review revision plan and write a
  revised legacy blueprint directly.
- `review_agent.apply_revision_plan()` can construct an in-memory revised legacy
  blueprint for explicit review/diagnostic callers; it is not part of production
  rendering and has no production write path.
- `blueprint_compatibility.adapt_canonical_presentation_blueprint()` exists, but
  before cutover is only used for in-memory shadow validation and diagnostics.

### Paths that can bypass the State–Evidence kernel

- `POST /api/projects/{project_id}/blueprint` bypasses kernel construction and
  alignment because it calls `generate_lesson_blueprint()` directly.
- `PUT /api/projects/{project_id}/blueprint` accepts a legacy blueprint without
  requiring current kernel artifacts.
- Agent handoff can edit the legacy blueprint after an earlier run; the artifact
  remains a renderer input rather than a compiler output.
- `pipeline.generate_lesson_blueprint()` itself remains callable by tests and
  compatibility code and can produce slides from source/profile only.

### Current shadow v2 / production legacy boundary

```text
Shadow/internal:
  Kernel → abstract bindings → canonical skeleton
  → optional content plan → optional media request plan
  → in-memory legacy adapter → shadow/diagnostic reports

Production:
  independently generated blueprints/lesson_blueprint.json
  → v1 activity bindings → existing HTML/PPTX renderers → quality/export
```

The flags `enable_presentation_content_shadow`,
`enable_presentation_media_request_shadow`, and related flags decide whether
canonical artifacts exist at all. The canonical blueprint does not own the
legacy production file.

### Minimum legacy Renderer / PPTX dependencies

- HTML `render_lesson()` reads `LessonProfile`, `LessonBlueprint`,
  `AssetManifest`, `QualityReport`, and optional v1 `PresentationBindingPlan`.
  It consumes slide IDs/types/layout variants/titles/content blocks/components/
  media requirements and registered component payloads.
- Classroom HTML redacts some data, but the existing binding injection and
  `_shadow_trace` component payload can expose internal IDs; trace must move to
  a non-learner mapping artifact during cutover.
- `export_editable_pptx()` reads the legacy blueprint, media/interaction plans,
  quality reports, kernel plans, and v1 activity bindings. It adds Goal/Evidence/
  Activity provenance to speaker notes, not learner-facing slide text.
- Media generation reads legacy slide media requirements and component payloads;
  it does not read canonical media request artifacts.

## Target implementation direction

The production compiler will write canonical artifacts after a passing alignment
gate, adapt them deterministically into the legacy Renderer contract, persist a
legacy-to-canonical mapping/provenance artifact, and only then run media/render/
quality/export. Direct Source → Slides generation remains diagnostic-only; an
unmigrated non-deterministic LLM Provider returns an explicit unsupported
migration status instead of falling back.

## Implementation completed

The production call graph is now:

```text
SourceMaterial
→ source / learner / language analysis
→ LearningStatePlan
→ EvidencePlan
→ ActivityPlan
→ EvidenceAlignmentGate
→ PresentationContentPlan
→ PresentationMediaRequestPlan
→ AbstractPresentationBindings
→ CanonicalPresentationBlueprint
→ deterministic LegacyLessonBlueprintAdapter
→ v1 renderer bindings / interaction plan / media plan
→ media generation
→ HTML / PPTX renderers
→ quality gates
→ ZIP / PPTX export
```

`run_full_pipeline()` now calls the canonical presentation stage before any
media or renderer work. `POST /api/projects/{project_id}/blueprint` uses the
same stage, reuses it when upstream and presentation artifacts are current,
and recompiles it when stale. `PUT .../blueprint` is read-only and returns a
structured `legacy_blueprint_read_only` 409.

Production authority is explicit:

- State–Evidence artifacts are authoritative for teaching design.
- Content, media-request, abstract-binding, and canonical presentation plans
  are authoritative for renderer-neutral presentation.
- `blueprints/lesson_blueprint.json` is marked `artifact_role=legacy_compatibility`
  and is written only by `adapt_canonical_presentation_blueprint()` through
  `write_legacy_compatibility_artifacts()`.
- `presentation/legacy_component_mapping.json` and
  `presentation/legacy_blueprint_provenance.json` preserve the deterministic
  `presentation_unit_id → binding_id → activity_id → evidence_ids →
  legacy slide/component` trace outside learner payloads. Provenance also stores
  stable fingerprints for source/profile, State–Evidence, abstract binding,
  content, and media-request artifacts; direct Agent edits to those upstream
  artifacts therefore stale the canonical/legacy/media/render/export chain.

Alignment, canonical compilation, adapter mapping, and readiness blockers stop
legacy generation, media, render, and normal export. A blocked run writes a
kernel or presentation revision artifact and cannot fall back to the former
Source → Slides generator.

The old complete-Slides LLM contract remains available only for explicit
diagnostic/migration fixtures. Non-deterministic LLM providers are marked
`production_ready=false` and the normal Blueprint/pipeline routes return
`llm_production_contract_unsupported`; no silent fallback is allowed.

The internal v2 HTML route remains experimental. Its parity, projection,
assessment, and rendered-output reports are diagnostics; canonical production
artifact creation no longer depends on experimental flags.

## Verification

- Backend: `652 passed, 3 skipped` with the State–Evidence production-cutover
  tests included.
- Frontend state contract: passed.
- Frontend TypeScript/Vite build: passed.
- Playwright: `14 passed`.
- Existing HTML, classroom HTML, PPTX, speaker-note, interaction, quality, and
  ZIP regression tests remain green.
