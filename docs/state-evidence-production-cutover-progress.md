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
→ AbstractPresentationBindings
→ canonical presentation skeleton
→ PresentationTeacherPlan / ProductionPresentationEligibilityGate
→ PresentationContentPlan
→ PresentationMediaRequestPlan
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

## Review-blocker remediation

The production eligibility gate is now explicit at
`quality/production_presentation_eligibility_report.json`. It checks route
support, Goal → Evidence → Activity coverage, adapter mode support, the five
required structural roles, and whether every teacher-only unit has a concrete
teacher-channel target. A blocked report writes
`quality/presentation_revision_plan.json` and removes the production legacy
blueprint and downstream media/render/export outputs; it never invokes the
legacy Source → Slides generator.

### Production route fixtures

The semantic fixture matrix in
`apps/api/tests/test_production_presentation_semantics.py` covers:

| Route | Production semantic coverage |
| --- | --- |
| `greeting_lesson` | greeting recognition, politeness choice, controlled greeting |
| `vocabulary_lesson` | core vocabulary recognition and guided use |
| `dialogue_lesson` | approved dialogue input, response choice, role practice |
| `character_lesson` | character recognition and formation intent; production is blocked pending a source-grounded formation contract |
| `grammar_pattern_lesson` | approved grammar pattern and guided application |
| `mixed_lesson` | at least two preserved activity semantics, not a single recognition page |

The fixtures begin with real `SourceMaterial` text and run source analysis,
route detection, the kernel, canonical compilation, eligibility, and (when
eligible) the production adapter. `greeting_lesson`, `vocabulary_lesson`,
`dialogue_lesson`, `grammar_pattern_lesson`, and `mixed_lesson` are currently
production-eligible when their source semantics are complete.

`character_lesson` is intentionally blocked with
`PRODUCTION_CHARACTER_FORMATION_CONTRACT_UNAVAILABLE`. The existing
`CharacterFormation` compatibility payload does not have source-grounded
stroke/structure provenance and therefore cannot claim production readiness.
No legacy Blueprint, media, render, or export is created for that route.

Unknown routes, incomplete Goal/Evidence/Activity coverage, missing structural
roles, and unsupported modes are likewise blocked with stable error codes. No
route is silently downgraded to a generic vocabulary lesson. Dialogue requires
role practice, grammar requires guided response, and mixed lessons require at
least two preserved learner modes.

### Canonical → legacy adapter matrix

The production adapter uses one explicit matrix in
`blueprint_compatibility.py`:

| Canonical mode | Legacy projection | Learner-facing title |
| --- | --- | --- |
| `choice_response` | registered `ChoiceQuestion` | 选择练习 |
| `listening_choice` | registered `ListenAndChoose` | 听音选择 |
| `matching_response` | registered `MatchGame` | 匹配练习 |
| `guided_response` | deterministic static `PracticeSlide` | 引导回应 |
| `role_play_response` | deterministic `DialogueSlide` | 角色练习 |
| `character_formation` | registered `CharacterFormation` compatibility projection; production eligibility blocked pending formation provenance | 汉字练习 |
| `teacher_observation` | teacher support slide / notes | 教师支持 |

Unknown modes raise `PresentationAdapterError` and are converted into a
blocked production revision. Internal mode names are not used as student-page
titles. Structural units provide `lesson_opening`, `route_preview`,
`input_modeling`, `learner_activity`, and `consolidation_summary` provenance;
they carry no fabricated evidence IDs.

### Unified media close and teacher channel

`finalize_production_media_contract()` is the single media close for the full
pipeline, `/media`, media review, replacement, and `/render` auto-media. It
links request assets, runs post-media reconciliation, rewrites the reconciled
content report and canonical references, reruns the legacy adapter and mapping,
updates v1 bindings/readiness, and blocks before render/export if any step is
blocked. Renderer/PPTX/export technical gates require the reconciled content
plan, reconciliation report, non-blocked reconciliation state, and current
reconciled provenance fingerprint.

`presentation/presentation_teacher_plan.json` is the teacher-only delivery
artifact. Each item stores activity/evidence, observation instructions,
success criteria, fallback/remediation, the canonical unit, and the resolved
legacy slide target. The PPTX adapter appends these items to speaker notes;
the classroom HTML renderer filters `teacher_only` support slides and does not
include teacher-only text in the learner payload. Final delivery targets never
use `slide_id=0`.

The semantic regression suite proves that `/blueprint → /media → /render` and
`run_full_pipeline()` produce the same canonical/reconciled content, media
request, legacy mapping, provenance, teacher plan, and legacy compatibility
contract. It also proves that an empty/invalid media manifest blocks both
entrypoint families before render/export.

### Dialogue state contract and release gate

Route transitions now aggregate evidence by the state they authorize. In a
dialogue lesson, both dialogue-input understanding and approved-response
evidence authorize `noticed → understood`; role-play evidence alone authorizes
`understood → controlled`. Evidence planning resolves `state_from/state_to`
from the transition that explicitly references that evidence ID, and alignment
blocks any Goal/Evidence/Transition mismatch.

ZIP and PPTX use the same non-bypassable Release Quality Gate. Core evidence,
readiness, binding, and courseware quality reports are required. Production
content, media-request, canonical, eligibility, reconciliation, revision,
classroom, comprehensibility, off-level, realization, and courseware-review
reports block release when present with a non-releasable state. The legacy
`force=true` parameter remains accepted for API compatibility on an already
releasable project, but it cannot override `blocked`, `failed`, `stale`,
`running`, or `not_run`.

### Current boundary and remaining migration

- Production routes use the deterministic State–Evidence compiler and
  canonical adapter path only.
- `agents.build_blueprint()`, `pipeline.generate_lesson_blueprint()`, and
  `providers.generate_blueprint_with_llm()` remain compatibility aliases for
  explicit fixture, migration-comparison, and diagnostic callers. They are not
  reachable from production pipeline or Blueprint API routes.
- Non-deterministic LLM Providers still return
  `llm_production_contract_unsupported`; upstream LLM generation of teaching
  candidates/goals/evidence suggestions is the next migration phase. There is
  no silent complete-`slides[]` fallback.
- Real teaching validation remains pending. The main technical debt is richer
  route-specific kernel authoring and a future native renderer contract so the
  compatibility adapter can eventually be retired.
- Pipeline replacement is still non-atomic: `_compile_blueprint_stage()` clears
  production artifacts before rebuilding. The staged-run and atomic-promotion
  design is documented in `docs/rfc-atomic-pipeline-run.md`; this PR does not
  expand the delete-then-rebuild approach.

## Verification

- Backend: current full run is `675 passed, 3 skipped` with route semantics,
  teacher-channel, stepwise/full-pipeline, and reconciliation-block tests.
- `npm test`: passed (`675 passed, 3 skipped`; frontend state contract passed).
- Frontend TypeScript/Vite build (`npm run build:web`): passed.
- Playwright (`npm run test:e2e`): `14 passed`.
- Python compileall and `git diff --check`: passed.
- Existing HTML, classroom HTML, PPTX, speaker-note, interaction, quality, and
  ZIP regression tests remain green.
