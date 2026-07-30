# HanClassStudio Roadmap

This document is the canonical product and engineering roadmap. Historical demo documents describe the state of a specific release and must not override this roadmap.

## Product Direction

HanClassStudio is an AI-native courseware compiler for international Chinese teaching. It is **State-first and Evidence-first**, not slide-first.

The target pipeline is:

```text
Source
→ learner/source analysis
→ Learning State Plan
→ Evidence Plan
→ Activity Plan
→ Evidence Alignment Gate
→ Presentation Content Contract
→ Presentation Media Request Contract
→ Abstract Presentation Bindings
→ Canonical Presentation Blueprint
→ Legacy LessonBlueprint Adapter
→ Renderers
→ Quality Gates
→ Export
```

Learning goals do not directly select activities. Goals define evidence; evidence constrains activities; activities support presentation. Renderers compile approved presentation artifacts and do not decide pedagogy.

## Current Milestone

```text
Phase 2B: substantially complete
Phase 2C: internal technical validation complete
State–Evidence production cutover: first phase complete
Real teaching validation: not started
LLM upstream migration: pending
```

What has been demonstrated:

- the State-Evidence kernel and evidence alignment gate run end to end;
- the v2 presentation contracts can compile to a legacy-compatible render input;
- `listening_choice` and `matching_response` can enter a disabled-by-default internal HTML route;
- trace coverage, teacher-channel isolation, deterministic output, and production isolation have automated coverage;
- production HTML, PPTX, and ZIP now consume a legacy Blueprint produced by the canonical adapter;
  `blueprints/lesson_blueprint.json` remains only a compatibility artifact.
- canonical content, media-request, abstract-binding, presentation, mapping, and provenance artifacts
  are generated on every normal production run, independent of experimental flags.
- blocked evidence alignment, canonical compilation, adapter mapping, or presentation readiness stops
  downstream legacy generation, rendering, and normal export.

What has not been demonstrated:

- teachers are willing to use the generated lesson without substantial edits;
- generated Chinese, pinyin, translations, prompts, and feedback are consistently natural and accurate;
- learners can complete the activities independently;
- the rendered lesson meets a high classroom presentation standard;
- the teacher editing workflow is efficient;
- visual parity or public v2 export readiness.

Next cutover work:

- move non-deterministic LLM providers upstream to source-grounded analysis and evidence/activity
  suggestions; they must not return complete production `slides[]` payloads;
- extend canonical media request planning to source-grounded image requests where provenance exists;
- run the teacher-led pilot against the production canonical path.

Raster illustration status:

- the opt-in single-provider experiment, reliability hardening, and deterministic teaching Illustration Brief compiler are merged;
- real Qwen-Image generation, immediate local persistence, provenance, and SVG failure fallback are technically validated;
- opt-in raster assets survive the local HTML, editable PPTX, and ZIP export paths without retaining provider URLs;
- raster remains disabled by default and still requires teacher review and a real lesson pilot before any cutover decision.

Provider Hub media capability status:

- Phase 2A now has a backend-only `TeachingVideoPlan` → proposal → hash-bound
  teacher approval → controlled execution → `VerifiedVideoArtifact` → normalized
  artifact/reference Asset Manifest registration contract;
- a deterministic six-segment café-dialogue fixture validates multiple visuals,
  independent audio, bilingual WebVTT and burn-in subtitles through real local
  FFmpeg/ffprobe execution;
- exact plan/input/recipe/rendering-environment matches reuse semantically
  reverified binary output while creating separate teaching references;
  hash/environment-stale approvals, corrupt matches, orphan outputs, asset-ID
  conflicts, unapproved bundled fonts, missing CJK fonts, and missing FFmpeg
  encoders/decoders/filters fail closed;
- a persistent publication journal makes crash cleanup/reconciliation explicit
  and idempotent, while Provider Hub caches the expensive capability probe for
  15 minutes with force-refresh and failure degradation;
- the capability does not connect video request planning to automatic execution,
  add UI, install FFmpeg, or claim classroom readiness;
- see [Controlled FFmpeg Teaching Video](ffmpeg-teaching-video-phase-2a.md).

Provider Hub local Runtime status:

- Phase 2B defines a commit- and SHA-256-pinned official ComfyUI `v0.28.0`
  Runtime with a strict data-only manifest, directory-fd safe tar boundary,
  fixed wheel-only toolchain contract, durable install/repair/uninstall journal,
  and idempotent crash recovery;
- the managed process binds only `127.0.0.1`, selects a port in a fixed range,
  persists PID/start-token/executable/argv/nonce ownership, refuses PID-reuse
  mismatches, captures bounded redacted logs, and validates `/system_stats`,
  API-reported identity, reviewed core nodes, and the official custom-node
  baseline;
- macOS Apple Silicon on macOS 14+ is install-enabled as `experimental` with
  reviewed fixed uv/Python artifacts and an 83-entry wheel-only bundle; real
  install/start/check/stop/repair/uninstall validation passed on 2026-07-23;
  Windows/Linux declarations remain contract-only;
- Provider Hub keeps Runtime readiness separate from generation readiness;
  Phase 2C adds exactly one commit-pinned Comfy Org SD 1.5 FP16 SafeTensors
  Model Package and one digest-pinned seven-core-node teaching illustration
  Workflow Pack for macOS Apple Silicon;
- `generation_ready` requires the managed Runtime, exact model, and exact
  workflow together; a controlled `TeachingImageRequest` can produce one
  verified PNG with complete Runtime/model/workflow/request/plan provenance and
  Asset Manifest registration;
- the real macOS arm64 install/start/generate/stop/repair/restart/revalidate/
  stop/model-uninstall/Runtime-uninstall lifecycle passed on 2026-07-27
  Asia/Bangkok; the 512×384 artifact and provenance hashes were verified and
  project ownership survived cleanup, while prompt adherence remains explicitly
  teacher-review quality rather than a classroom-readiness claim;
- no marketplace, arbitrary repository/workflow, custom node, ComfyUI Manager,
  LoRA, ControlNet, image editing, lesson auto-generation, cloud fallback, LAN
  binding, system-driver installation, or Windows/Linux model install is enabled;
- see [Controlled ComfyUI Runtime — Phase 2B](comfyui-runtime-phase-2b.md).
- see [Controlled ComfyUI Teaching Image — Phase 2C](comfyui-teaching-image-phase-2c.md).

## Artifact Ownership

### Pedagogical authoritative

- `learning/learning_state_plan.json`
- `learning/evidence_plan.json`
- `learning/activity_plan.json`
- `quality/evidence_alignment_report.json` as the authoritative pedagogical gate

### Canonical presentation

- `presentation/presentation_content_plan.json`
- `presentation/presentation_content_plan.reconciled.json`
- `presentation/presentation_media_request_plan.json`
- `presentation/abstract_activity_bindings.json`
- `presentation/presentation_blueprint.json`

These artifacts may reference approved goal, evidence, activity, content, and presentation-unit IDs. They must not contain renderer layout coordinates, font/color choices, or newly invented pedagogy.

### Legacy compatibility

- `blueprints/lesson_blueprint.json`
- `presentation/activity_bindings.json`
- `blueprints/interaction_plan.json`
- `blueprints/media_plan.json`

These are deterministic adapter outputs and renderer inputs. They are not authoring surfaces or the
source of pedagogical truth.

### Diagnostic-only

- shadow, parity, adapter assessment, projection, reconciliation, cutover-readiness, and rendered-output reports;
- content and media-request reports are production gate reports for their authoritative canonical artifacts;
- `quality/presentation_readiness_report.json` and `presentation/binding_quality_report.json` are production readiness gates, not diagnostics;
- `presentation/legacy_blueprint_from_v2.shadow.json`;
- `presentation/presentation_media_projection_links.shadow.json`;
- `presentation/legacy_component_mapping.shadow.json`;
- `courseware/lesson_v2_internal.html` and its internal render manifest;
- `diagnostics/v2_rendered_output/`.

Diagnostic artifacts explain or validate a run. They do not own learning goals, evidence, activities, or export authorization by themselves.

## Current Execution Routes

### Production

```text
State-Evidence kernel
→ canonical content/media/binding/presentation artifacts
→ legacy mapping/provenance
→ adapter-generated Legacy LessonBlueprint
→ v1 Presentation Bindings
→ production readiness and quality gates
→ existing HTML/PPTX renderers
→ existing exports
```

### Diagnostic v2

```text
State / Evidence / Activity / Language
→ Presentation Content
→ Media Requests and reconciliation
→ Abstract Bindings
→ Canonical Presentation Blueprint
→ diagnostic compatibility adapter
→ parity and capability diagnostics
```

### Internal experiment

```text
eligible whole lesson
→ v2 readiness allowlist
→ in-memory compatibility adapter
→ courseware/lesson_v2_internal.html
→ v2 rendered-output review
```

The internal route is disabled by default. Its current whole-lesson allowlist is:

- `listening_choice`
- `matching_response`

Unsupported or conditional modes must remain isolated from the internal route.
The production adapter now maps `choice_response` to the registered
`ChoiceQuestion`; listening/matching map to `ListenAndChoose`/`MatchGame`;
guided and role-play responses have explicit static/dialogue projections; and
the teacher channel lands in speaker notes or a teacher-support slide.
`character_formation` remains compatibility-only and `character_lesson` is
blocked from production until its source-grounded formation contract exists.
Unknown modes and semantically incomplete routes are blocked rather than
downgraded.

## Next Work

### Next — Documentation convergence and provider migration

- align the white paper, README, architecture documents, roadmap, portfolio copy, and Agent Skill;
- document production, diagnostic, and internal-experiment routes;
- publish the artifact ownership matrix and report dependency order;
- remove claims that v1 bindings or `lesson_blueprint.json` are the pedagogical authority;
- migrate non-deterministic LLM providers from complete Slides output to upstream
  source-grounded learning-design suggestions.

### PR 4 — Real lesson pilot

Generate and review three small, real Chinese lessons using the current supported modes:

1. greetings and polite forms of address;
2. numbers, time, and dates;
3. restaurant ordering or shopping.

Evaluate:

- Chinese, pinyin, and translation accuracy;
- zero-beginner cognitive sequence;
- classroom projection usability;
- independent learner completion;
- visual clarity and audio/feedback naturalness;
- teacher correction time;
- whether correction requires editing JSON or code.

A reliable browser runner and screenshot capture may be improved in parallel, but must not delay the first teacher-led review.

### PR 5 — Product capability selected by pilot evidence

Do not pre-commit to a component or workflow before the pilot. Examples:

- high demand for generic choice tasks → add a registered `ChoiceQuestion`-style component;
- unclear classroom facilitation → improve teacher notes or a teacher channel;
- weak self-study instructions → improve prompts, scaffolds, and feedback;
- poor projection usability → improve courseware layout;
- high editing cost → build a teacher editing workflow;
- recurring browser regressions → strengthen the browser test runner.

### Later

- expand the supported-mode allowlist only after mode-specific pilot evidence;
- run a reversible HTML cutover experiment before considering public export;
- keep PPTX cutover separate;
- resume provider integration, themes, streaming progress, project history, and LMS export according to teacher value.

## Product and Safety Boundaries

- Do not add another narrow shadow metadata layer without a demonstrated product need.
- Do not treat schema validity, DOM completeness, or screenshot similarity as pedagogical equivalence.
- Do not expose teacher-only evidence in learner output.
- Do not let renderers create goals, evidence, activities, or pedagogical verdicts.
- Do not mix UI/UX, compiler architecture, documentation, real-lesson pilots, and component expansion in one large pull request.
- Client-side accepted answers are expected for classroom practice and self-study. HanClassStudio does not currently provide exam security or anti-cheating guarantees.

## Cutover Principle

The next milestone is not “more architecture.” It is:

> Produce the first lessons that a teacher is willing to use in a real classroom.

Public cutover should be considered only after real-lesson evidence shows that the output is pedagogically sound, usable, editable at acceptable cost, and stable under the supported-mode allowlist.
