# Phase 2C.3 SSD-1B prompt / parameter ablation

This is a controlled evaluation of the existing SSD-1B plus original
flat-cartoon LoRA route. It does not change the production Model Package,
Workflow Pack, default prompt profile, sampler, scheduler, steps, Provider Hub,
or teacher UI.

## Result first

No prompt family or sampling parameter group produced a stable, clearly
visible improvement over the current SSD-1B + LoRA baseline. P1 (hard
constraints first) had a locally plausible exact-three-person frame in one
seed and sometimes fewer extra people in broad scenes, but still failed the
one-person wave and classroom-pair cases. A1/A2/A3 changed rendering and speed
without consistently improving exact count, action, or classroom relation.

The evidence therefore supports the current working conclusion:

> SSD-1B’s main bottleneck for these precise teaching semantics is still model
> semantic control, not an easily corrected prompt/profile or sampling setting.

The experiment stops after 72 real images. Stage 3 confirmation was not run
because the protocol allows it only after the first two layers show a clear
stable improvement. No production prompt or parameter update is recommended.

## Fixed identities and boundaries

The complete machine-readable contract is
[`benchmarks/phase2c3/ablation.v1.json`](../benchmarks/phase2c3/ablation.v1.json).

| Item | Fixed identity |
| --- | --- |
| Base model | `segmind/SSD-1B` @ `60987f37e94cd59c36b1cba832b9f97b57395a10` |
| Model license | Apache-2.0 model card; see the [official SSD-1B card](https://huggingface.co/segmind/SSD-1B) |
| Selected model bytes | 4,465,653,694 fp16 bytes; four component SHA-256 values are in the manifest |
| LoRA | existing project-authored `flat-cartoon-lora`, 10,910,072 bytes, SHA-256 `03dd1968d37e7fdb5f1d86a5ad3ac09a961acd37b39353aed27f398e6266f785` |
| Backend | Diffusers v0.36.0, MPS, VAE decode float32, denoiser/text encoders fp16 |
| Size | 512×512 for every task |
| Custom nodes / graph | none; no caller-supplied ComfyUI graph |
| Production mutation | none; this is an ignored, opt-in evaluation executor |

The local model, LoRA, environment, generated PNGs, state, cache, and reports
are under `runtime/phase2c3-prompt-parameter-ablation/` and are not tracked by
Git. The runner reuses the fixed SSD identity and the existing original LoRA;
it does not download another model or LoRA.

## Prompt profiles

All five profiles use the same negative prompt and the same A0 parameters. Only
the positive prompt text changes.

| ID | Definition | What it tests |
| --- | --- | --- |
| P0 | Current route: `flatcartoonstyle`, flat 2D educational cartoon, clear hierarchy/separation, warm background, no text, then the case prompt | Real baseline |
| P1 | Uppercase count/action/relation constraints first (`ONE PERSON ONLY`, `EXACTLY THREE PEOPLE`, `NO CROWD`, etc.), then the case prompt and short style tail | Whether explicit hard constraints improve count/action |
| P2 | Natural teacher-like sentence: “A clear classroom teaching illustration shows …” with restrained style language | Whether natural scene language is easier to follow |
| P3 | `subject; count; action; relation; scene; style; exclusions` fields serialized into one prompt | Whether structured wording helps |
| P4 | Core object/action only plus `simple flat cartoon, clear shapes, no text` | Whether less prompt interference improves control |

The exact templates and each rendered prompt are recorded in every task plan
and provenance file. No negative prompt or seed changed during this layer.

## Parameter profiles

The parameter-only layer fixes P0 and varies only the following controlled
settings. These are concrete Diffusers scheduler classes, not arbitrary graph
names.

| ID | Scheduler | Steps | Guidance | Purpose |
| --- | --- | ---: | ---: | --- |
| A0 | `EulerDiscreteScheduler` (`euler`) | 8 | 7.5 | Current SSD pilot baseline |
| A1 | `DPMSolverMultistepScheduler` (`dpm++`, algorithm `dpmsolver++`) | 12 | 6.5 | More steps, lower guidance / balanced |
| A2 | `EulerAncestralDiscreteScheduler` (`euler_a`) | 10 | 8.5 | Slightly stronger instruction pressure |
| A3 | `DDIMScheduler` (`ddim`) | 10 | 6.0 | Softer guidance / fewer extra elements |

Dimensions, negative prompt, LoRA, cases, and seeds remained fixed. No
production sampler, scheduler, or step count was edited.

## Experiment matrix and execution

- Stage 1 prompt-only: P0/P1/P2/P3/P4 × A0 × four cases × two fixed seeds =
  40 images.
- Stage 2 parameter-only: P0 × A0/A1/A2/A3 × four cases × two fixed seeds =
  32 images.
- Stage 3 confirmation: at most three combinations × one extra seed per case;
  not run because neither earlier layer produced a stable improvement.

Cases were deliberately limited to `obj_apple_01`, `action_wave_01`,
`count_three_01`, and `class_pair_01`. Each task records a bounded
`TeachingImageRequest`-shaped request, compiled plan, model/LoRA identity,
profile IDs, case ID, seed, PNG SHA-256, duration, MPS/RSS/swap evidence, and
failure state. The runner persists state after every attempt, resumes only
when identity and artifact hashes match, isolates per-case failures, and
invalidates a stage if the fixed model/runtime/LoRA identity changes.

The review export is
[`comparison.html`](</Users/xueyang/Dev/HanClassStudio-phase-2c3-prompt-parameter-ablation/runtime/phase2c3-prompt-parameter-ablation/review-package/comparison.html>).
The image files are in
[`review-package/images`](</Users/xueyang/Dev/HanClassStudio-phase-2c3-prompt-parameter-ablation/runtime/phase2c3-prompt-parameter-ablation/review-package/images>).

## Technical results

| Layer / group | Images | Success | Mean generation | Min–max | Near-solid outputs |
| --- | ---: | ---: | ---: | ---: | ---: |
| Prompt P0 | 8 | 8/8 | 11.238 s | 11.155–11.450 s | 0 |
| Prompt P1 | 8 | 8/8 | 12.878 s | 11.230–15.455 s | 0 |
| Prompt P2 | 8 | 8/8 | 15.895 s | 15.522–16.227 s | 0 |
| Prompt P3 | 8 | 8/8 | 15.736 s | 15.423–15.911 s | 0 |
| Prompt P4 | 8 | 8/8 | 16.137 s | 15.855–16.514 s | 0 |
| Parameter A0 | 8 | 8/8 | 12.036 s | 11.278–13.510 s | 0 |
| Parameter A1 | 8 | 8/8 | 20.839 s | 20.216–21.738 s | 0 |
| Parameter A2 | 8 | 8/8 | 22.628 s | 18.953–24.995 s | 0 |
| Parameter A3 | 8 | 8/8 | 19.648 s | 17.432–21.824 s | 0 |

Across all 72 images: 72/72 technical success, 0 failures, 0 near-solid
warnings. The maximum observed MPS driver allocation was 8,259,387,392 bytes;
the maximum recorded post-image process RSS was 607,649,792 bytes. Swap usage
was recorded per image because the 16 GB host was under memory pressure. These
are observed-host measurements, not a claim that the route is comfortable on
every 16 GB machine.

## Engineering observations, not teacher conclusions

The contact sheets show the same pattern across both fixed seeds:

- P0 is coherent but commonly produces two or more people for a one-person
  wave, and misses the requested two-person classroom interaction.
- P1 can produce three visible people in the count case, but the other seed and
  the action/classroom cases still miss exact count or action. It is a local
  candidate, not a stable winner.
- P2/P3/P4 often change framing, background, or subject abstraction more than
  they improve the requested relation. They do not reliably preserve exact
  count or action.
- A0 retains the current baseline behavior. A1/A2/A3 do not fix the same
  semantic failures; A2 visibly increases composition variability in inspected
  frames, while all three cost materially more time than A0.
- The single-object case still often contains multiple or malformed object
  forms. The exact three-person case and one-child wave remain unreliable.

These observations are intentionally not written into `better_than_baseline`,
`teaching_usable`, or any teacher score. All 72 review records remain
`pending_review` in `teacher-reviews.pending.json` and `teacher-reviews.csv`.

## Decision

1. Do not update the production prompt profile, sampler, scheduler, steps, or
   Model Package from this experiment.
2. Do not claim a “clearly better” prompt + parameter combination. The
   provisional local pair P1/A0 is not confirmed and is not production-ready.
3. Treat the persistent exact-count, action, and relation errors as evidence
   that model semantic capacity is the main current bottleneck.
4. If teacher review later finds value, limit any future prompt work to broad,
   open-ended illustration scenes. Do not expose exact-count/action claims
   without a stronger model or another controlled architecture.
5. A larger model comparison remains the next meaningful experiment; unlimited
   prompt farming is not justified by this result.

## Validation and remaining boundaries

Focused contract tests, full API tests, TypeScript noEmit, Vite build, Web state
tests, Playwright, Ruff, and `git diff --check` are required before publishing
the Draft PR. No image, model, LoRA, cache, or runtime output is committed.
Teacher quality review is still outstanding, the test set is intentionally only
four cases and two seeds, and this loop does not compare a new base-only branch
because its controlled question is the current SSD-1B + original LoRA route.
