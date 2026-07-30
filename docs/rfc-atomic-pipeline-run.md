# RFC: Atomic Production Pipeline Runs

Status: proposed follow-up; not implemented by the State–Evidence production
cutover.

## Problem

The current Blueprint-stage run removes production presentation, compatibility,
media, render, quality, and delivery artifacts before rebuilding them. This
prevents stale artifacts from appearing current, but a failed or interrupted run
can leave a previously usable project without its last complete release
contract.

Adding more delete-then-rebuild exceptions would make authority and recovery
harder to reason about. The next runtime change should replace that lifecycle,
not extend it.

## Proposed contract

Each generation request receives an immutable `run_id` and writes only beneath:

```text
runs/<run_id>/
  analysis/
  learning/
  presentation/
  blueprints/
  assets/
  courseware/
  quality/
  run_manifest.json
```

The run manifest records:

- source/profile input fingerprints;
- every authoritative artifact fingerprint;
- compiler/provider versions and settings identity;
- gate states and blocking reasons;
- parent/current run ID;
- lifecycle state: `building | blocked | ready | promoted | superseded`;
- timestamps and failure diagnostics.

Writers never mutate the current production tree during `building`. Gates read
artifacts from the same run namespace. A run becomes `ready` only after
State–Evidence alignment, production eligibility, canonical content/media
reconciliation, adapter provenance, renderer quality, and the Release Quality
Gate all pass.

## Atomic promotion

Promotion is one compare-and-swap operation:

1. Verify that the project's current input revision still matches the run's
   source/profile fingerprints.
2. Verify the complete `ready` manifest and every recorded artifact hash.
3. Atomically replace a small `current_run.json` pointer with `run_id`.
4. Mark the previous run `superseded`; retain it for rollback and audit.

Readers resolve authoritative artifacts through `current_run.json`. Exporters
pin that run ID for their entire operation, so a concurrent promotion cannot
mix artifacts from two runs.

## Failure and concurrency semantics

- A blocked or crashed run remains inspectable and never changes the current
  release.
- A newer source/profile revision makes an older building run
  `superseded_before_promotion`.
- Only one promotion lock is required; expensive analysis, media, and render
  work can run without holding it.
- Media review/replacement creates a child run referencing immutable approved
  assets rather than mutating the current run.
- Cleanup is retention-based and never deletes the current or immediately
  previous promoted run.

## Migration

1. Introduce run-aware storage reads/writes behind existing artifact helpers.
2. Treat the existing project root as an imported `legacy_current` run.
3. Make Blueprint-stage generation write a staged run while legacy readers
   continue resolving the current pointer.
4. Move media finalization, render, and quality into the same run namespace.
5. Enable atomic promotion, then remove `PRODUCTION_RESET_ARTIFACTS` and
   delete-before-rebuild code.

## Non-goals for the current cutover

This RFC does not authorize dual pedagogical authorities, fallback to
Source-to-Slides, partial promotion, or export from a blocked staged run. Until
implemented, the current invalidation behavior remains explicit technical debt.
