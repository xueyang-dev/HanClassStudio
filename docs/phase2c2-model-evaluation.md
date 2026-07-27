# Phase 2C.2 lightweight teaching-image model evaluation

This document records the first controlled evaluation of two lightweight cartoon
image routes on the project’s Apple Silicon opt-in host. It is an evaluation
record, not a production-model change. The fixed production Model Package,
Workflow Pack, Provider Hub defaults, and teacher UI were not changed.

## Decision summary

The SSD-1B route completed a real base-model and original-LoRA pilot on the
16 GB M4 host. The LoRA produced a clear flat-cartoon style shift, but the
pilot still showed wrong counts, actions, and spatial relations. It is therefore
not promoted to the formal product candidate from this evidence alone. The
pilot stopped before the larger benchmark because it did not establish a clear
teaching-content improvement over the existing SD 1.5 reference. Teacher review
is still required; no teacher score or usability conclusion is inferred here.

Sana 0.6B was fail-closed before download, training, or inference. Its official
checkpoint license restricts use to non-commercial research/evaluation with
NVIDIA Processors, while this experiment host is Apple Silicon. The official
ComfyUI route also requires `ComfyUI_ExtraModels` custom nodes and a custom VAE,
outside this experiment’s no-custom-node boundary. It remains a blocked
research lead, not a tested product result.

## Fixed candidate audit

The machine-readable audit is
[`benchmarks/phase2c2/candidate-audit.v1.json`](../benchmarks/phase2c2/candidate-audit.v1.json).
All downloaded SSD component hashes were recomputed locally after download.
Sana hashes are recorded from the pinned upstream snapshot; the files were not
downloaded on this host.

| Route | Fixed upstream identity | License / role | Selected fp16 bytes | Result |
| --- | --- | --- | ---: | --- |
| SSD-1B | `segmind/SSD-1B` @ `60987f37e94cd59c36b1cba832b9f97b57395a10` | Apache-2.0 model card; formal candidate | 4,465,653,694 (~4.16 GiB) | downloaded, verified, trained, inferred |
| Sana 0.6B | `Efficient-Large-Model/Sana_600M_512px_diffusers` @ `2defc07f5fb66d0c53ace051585e9a2cb83f8c15` | NVIDIA License / NSCL v2-custom; research candidate | 7,699,969,740 (~7.17 GiB) | fail-closed on Apple Silicon |

SSD selected component identities:

| Component | Bytes | SHA-256 |
| --- | ---: | --- |
| `text_encoder/model.fp16.safetensors` | 246,144,864 | `5487ea0eee9c9a9bff8abd097908d4deff3ae1fa87b3b67397f8b9538139d447` |
| `text_encoder_2/model.fp16.safetensors` | 1,389,382,880 | `d3df577f6e3799c8e1bd9b40e30133710e02e8e25d0ce48cdcc790e7dfe12d6d` |
| `unet/diffusion_pytorch_model.fp16.safetensors` | 2,662,790,608 | `40d8ea9159f3e875278dacc7879442d58c45850cf13c62f5e26681061c51829a` |
| `vae/diffusion_pytorch_model.fp16.safetensors` | 167,335,342 | `6353737672c94b96174cb590f711eac6edf2fcce5b6e91aa9d73c5adc589ee48` |

The original SSD model card is at
[`segmind/SSD-1B`](https://huggingface.co/segmind/SSD-1B). It describes the
checkpoint as an SDXL distilled model, documents Diffusers/LoRA usage, and
lists GRIT and a Midjourney-derived scrape among its training data. Apache-2.0
does not remove the separate training-data provenance review risk.

The Sana model card and license are
[`Sana_600M_512px_diffusers`](https://huggingface.co/Efficient-Large-Model/Sana_600M_512px_diffusers)
and its pinned
[`LICENSE.txt`](https://huggingface.co/Efficient-Large-Model/Sana_600M_512px_diffusers/blob/2defc07f5fb66d0c53ace051585e9a2cb83f8c15/LICENSE.txt).
The official
[`Sana ComfyUI guide`](https://nvlabs.github.io/Sana/docs/ComfyUI/comfyui/)
requires the extra-model custom-node repository; that route was not executed.

## Original training set and LoRA

`benchmarks/phase2c2/generate_flat_cartoon_dataset.py` is the sole source of a
deterministic 12-scene set. It writes SVG plus PNG and a captioned
`metadata.jsonl` under the ignored runtime directory. The scenes cover three
single objects, two basic actions, two spatial relations, two-person
communication, exact three-person count, and two classroom activities. The
manifest records generator hash, per-file hashes, captions, and
`project-authored; no external images, characters, or artist imitation` rights.

The real SSD training used the pinned official Diffusers source (v0.36.0),
`train_text_to_image_lora_sdxl.py`, 512px, 12 steps, rank 4, alpha 4, fp16,
batch 1, gradient accumulation 2, gradient checkpointing, learning rate
`1e-4`, seed `4242`, and no xformers/bitsandbytes. It completed in 96.382 s
without an OOM or runtime crash. The final LoRA is 10,910,072 bytes with
SHA-256 `03dd1968d37e7fdb5f1d86a5ad3ac09a961acd37b39353aed27f398e6266f785`.
Hardlink aliases expose the pinned fp16 files under the official trainer’s
expected names; they do not duplicate model bytes.

This small set is sufficient to test the loop, not to establish a formal
product-quality style artifact. The LoRA should not be added to the production
Model Package without a rights review and teacher-quality review.

## Pilot contract and execution

The fixed benchmark contract is
[`benchmarks/phase2c2/model-evaluation.v1.json`](../benchmarks/phase2c2/model-evaluation.v1.json):
512×512, six teaching cases, two fixed seeds per case, and two variants (base
and base + `flat-cartoon-lora`). Cases cover a single object, a spatial
relation, two-person greeting, one-person action, exact three-person count, and
classroom activity. The evaluator binds each case to a
`TeachingImageRequest`, execution plan, artifact, provenance record, and Asset
Manifest entry. It is resumable, idempotent, retry-bounded, and invalidates
unfinished work when the model/runtime/LoRA identity changes.

The real opt-in command was:

```sh
PYTHONPATH=apps/api/src PYTORCH_ENABLE_MPS_FALLBACK=1 \
  runtime/phase2c2-model-evaluation/env/bin/python \
  benchmarks/phase2c2/run_model_evaluation.py \
  --lora-dir runtime/phase2c2-model-evaluation/ssd-flat-cartoon-lora \
  --max-attempts 1 --review-package
```

The first fp16-VAE attempt produced a near-solid black PNG. The evaluator
rejected that image, persisted an invalidated state, and the opt-in executor
was corrected to decode the VAE in float32 while retaining the denoiser/text
encoders in fp16. The pilot was then rerun under the new identity; stale black
output was not reused.

## Real pilot results

| Variant | Tasks | Technical success | Mean generation | Min–max | Max observed MPS driver allocation |
| --- | ---: | ---: | ---: | ---: | ---: |
| SSD-1B base | 12 | 12/12 | 11.480 s | 10.761–13.696 s | 8,250,933,248 bytes |
| SSD-1B + original LoRA | 12 | 12/12 | 15.220 s | 14.971–15.489 s | 8,284,487,680 bytes |

All 24 PNGs passed signature, CRC, dimension, and SHA checks. All 24
provenance records bind the current model identity, request SHA, execution-plan
SHA, artifact SHA, and Asset Manifest entry. No task failed, timed out, or
reported a near-solid output in the final run. The process recorded RSS and
`vm.swapusage` per image; the machine was already under memory pressure, so
those values are evidence of the observed host state, not a portable minimum
hardware claim.

The ignored review package is
`runtime/phase2c2-model-evaluation/ssd-pilot/review-package/`.
Open `comparison.html` for the 24-image comparison. The package includes
`teacher-reviews.pending.json` and `teacher-reviews.csv`; all 24 records are
`pending_review`, with zero teacher reviews imported.

### Provisional technical observations (not teacher conclusions)

- Base SSD images were often coherent and more photographic/soft-illustration
  than the target flat-cartoon style.
- The LoRA reliably shifted the palette and rendering toward a clean flat
  cartoon look and improved visual consistency for simple scenes.
- Both variants still produced wrong counts or actions in people cases; the
  one-person wave and exact-three-person cases are especially sensitive to
  over/under-counting and hand/body errors.
- The plant-between-books case did not reliably express the required relation;
  the LoRA changes style more consistently than it improves relation control.
- A classroom scene can look presentation-ready at a glance while still
  missing the requested number of pupils or shared-book arrangement.

These are engineering observations used to decide whether to expand the run;
they are not automatic teacher scores. The quality fields and failure tags
remain empty until a real teacher uses the review package.

## SD 1.5 reference and decision

The prior Phase 2C.1 SD 1.5 ablation is a technical reference only and was not
rerun in this loop. Its current-baseline configuration completed 18/18 images
at a mean 35.011 s, with teacher review still pending. The backends, prompts,
steps, and experimental purpose are not identical, so this is not an
apples-to-apples quality claim. SSD is materially faster in this pilot, but no
quality superiority can be declared without teacher scores.

The current decision is:

1. Do not replace the production SD 1.5 Model Package or Workflow Pack.
2. Do not promote this small LoRA to a fixed production artifact. It is a
   promising style probe, not evidence of better content control.
3. Keep SSD-1B as an experimental candidate for teacher review and, if needed,
   a larger rights-cleared dataset; prefer content-control improvements before
   prompt-only or style-only tuning.
4. Keep Sana fail-closed. Revisit only on an authorized NVIDIA host with an
   explicit license/product decision and a reviewed, no-custom-node execution
   path. Do not “work around” the processor restriction on Apple hardware.
5. If the next review confirms the count/action/spatial failures, evaluate a
   stronger model rather than expanding this LoRA blindly. A small additional
   fixed workflow pack is a later, separate decision—not part of this PR.

## Reproduction and boundaries

All model, LoRA, dataset, images, caches, reports, virtualenv, and runtime
files are under `runtime/phase2c2-model-evaluation/` and ignored by Git. The
loop state is `.workbuddy/phase2c2-model-evaluation-state.md`, also ignored.
No production configuration, arbitrary ComfyUI graph, custom node, cloud
fallback, or teacher score was added. Sana has no generated image or training
attempt because fail-closed is the required result under the current license
and host boundary.

