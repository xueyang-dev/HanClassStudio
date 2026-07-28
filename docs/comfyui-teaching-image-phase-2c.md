# Controlled ComfyUI Teaching Image — Phase 2C

Phase 2C adds one deliberately narrow local image-generation capability to the
Phase 2B managed ComfyUI Runtime:

```text
Runtime ready
→ fixed Model Package
→ fixed Workflow Pack
→ generation_ready
→ TeachingImageRequest
→ controlled internal graph
→ verified PNG
→ VerifiedImageArtifact
→ Asset Manifest
```

The production slice is closed by the versioned
[Local Basic Image Capability Freeze and Compatibility Contract v1](local-basic-image-capability-freeze-v1.md).
That contract adds backend-authoritative machine compatibility without changing
this fixed model, workflow, prompt profile, sampling, artifact, provenance, or
teacher-review boundary.

It is not a model marketplace or a generic ComfyUI API. Callers cannot provide
a model URL, checkpoint name, workflow JSON, node, sampler, negative prompt,
output path, batch size, or arbitrary graph.

## Model decision and immutable identity

The first package uses Comfy Org's archival Stable Diffusion v1.5
FP16 EMA-only SafeTensors checkpoint. ComfyUI's official first-generation guide
uses this exact checkpoint with the built-in default nodes. Compared with SDXL
or FLUX.1-schnell, SD 1.5 is materially smaller and is a more practical first
real lifecycle test on a 16 GB Apple Silicon machine. It also avoids custom
nodes, separate VAE files, LoRA, ControlNet, and gated or floating model
selection.

| Fact | Fixed value |
| --- | --- |
| Package | `hcs.sd15-teaching-illustration-fp16` |
| Upstream repository | [Comfy-Org/stable-diffusion-v1-5-archive](https://huggingface.co/Comfy-Org/stable-diffusion-v1-5-archive) |
| Repository revision | `4fddeb7f9096623f1b77f4708feb96126a08a0cf` |
| File | `v1-5-pruned-emaonly-fp16.safetensors` |
| Installed name | `hcs-sd-v1-5-pruned-emaonly-fp16.safetensors` |
| Size | 2,132,696,762 bytes |
| SHA-256 | `e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916` |
| Xet identity | `908c39bfdfec888e295ba04e974b6342f3c15776760edd46838240a8d455525d` |
| Format | SafeTensors, 1,145 F16 tensors |
| Architecture metadata | `stable-diffusion-v1`, `512x512`, `pt` |
| License | CreativeML Open RAIL-M |
| Pinned license revision | `14d42d09bffd871b1666a084fc954a50cff72ac0` |
| License file size / SHA-256 | 14,385 bytes / `be351ebe7ac01bcdbb018639aadcfd38f136b7dc3f2a3d4d3a24db51d1b210ef` |
| Supported adapter | macOS 14+, Apple Silicon, 16 GB memory minimum |

The code-owned manifest is
`providers/comfyui/model-package-sd15-fp16.v1.json`; its own SHA-256 is
`b86be7b3fc04afc839913e1d7a20aba19d4a0de401beeb08e970c829ef40c658`.
The URL contains the full upstream revision. Redirects are limited to reviewed
Hugging Face delivery hosts; exact final size and SHA-256 are mandatory.

CreativeML Open RAIL-M includes use restrictions and notice/redistribution
conditions. The pinned license text is installed beside the model and is part
of the package identity. This engineering review is not legal advice; product
distribution still needs release counsel and retained notices.

## Install, repair, recovery, and physical separation

```text
runtime/providers/hcs.comfyui-runtime/       managed executable Runtime
runtime/provider-models/comfyui/             fixed model + pinned license
runtime/provider-data/comfyui/               ComfyUI input/output/temp/user data
runtime/projects/<project>/                  user project assets and manifests
```

Model install is enabled only when the exact Runtime is installed and stopped.
It downloads to a private staging file, checks byte count and SHA-256, parses
the SafeTensors header without loading tensors, validates metadata, tensor
inventory, dtype, shapes, byte ranges, and contiguous data length, validates
the pinned license, then atomically publishes both files.

Repair and uninstall require a short-lived, single-use backend confirmation
bound to operation, current real file identities, fixed package identity, and
managed-root identity. Repair remains available after checksum or mtime damage,
but symlinks, special files, a replaced managed root, unknown contracts, or
escaped paths fail closed. Repair keeps the previous owned pair until the new
pair and state commit succeed. Uninstall removes only the two recorded
HanClassStudio model-package files; it preserves Runtime, other model files,
provider data, projects, and generated assets.

A durable journal distinguishes download, verification, publish, state-commit,
uninstall, rollback, and completed phases. Restart recovery either completes a
fully verified publish/uninstall or restores the previous owned pair. Partial
downloads and retained backups are removed only after their current file
identity matches the journal.

## Fixed official-core workflow

The workflow contract is
`providers/comfyui/workflows/teaching-illustration-sd15-core.v1.json`, SHA-256
`e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e`.
It permits exactly seven built-in ComfyUI nodes:

```text
CheckpointLoaderSimple
→ CLIPTextEncode (fixed-profile positive prompt)
→ CLIPTextEncode (fixed negative prompt)
→ EmptyLatentImage
→ KSampler
→ VAEDecode
→ SaveImage
```

Sampling is fixed at one image, 20 steps, CFG 7, Euler, normal scheduler,
denoise 1.0. Aspect ratio selects only `512×512`, `512×384`, or `512×288`.
The style prefix/suffix and negative prompt are fixed. Runtime launch continues
to disable all custom nodes, API nodes, metadata, auto-launch, and non-loopback
binding.

`TeachingImageRequest` accepts only a safe asset ID, one of three teaching
purposes, bounded subject/action/environment text, one fixed aspect ratio, a
seed, and source-trace references. HanClassStudio compiles these fields into the
sole graph in backend code. The public API never exposes or accepts that graph.

## Readiness contract

`RuntimeSnapshot.generation_ready` remains permanently false because a Runtime
cannot claim a model capability. Provider Hub computes the separate capability:

```text
generation_ready =
  runtime_ready
  AND exact model installation is ready
  AND exact workflow digest/Runtime/model identities agree
  AND the current identity set has passed a live joint check
```

An explicit generation health check additionally verifies the live managed
process, MPS as the primary Runtime inference device, pristine custom-node
baseline, all seven required node classes, and that the fixed checkpoint
appears exactly once in
`CheckpointLoaderSimple`'s inventory.
The process-local result is cached only for the same Runtime port/identity,
model identity/timestamp, and workflow digest. A new backend process, Runtime
restart/repair, model mutation, or identity change returns to false until a live
joint check succeeds. Failures are cached for that same identity so a Hub
refresh cannot turn a failed check into a false success.

Provider Hub shows five independent teacher-facing facts:

1. local Runtime usable;
2. fixed image capability compatible with this machine;
3. teaching image model installed;
4. teaching illustration workflow ready;
5. image generation currently available.

Installing Runtime alone therefore never renders “currently available for
generation.”

## Execution, PNG verification, and Asset Manifest

The endpoint is:

```text
POST /api/projects/{project_id}/media/teaching-image
```

It assigns one canonical UUID and client ID, queues only the internally built
graph on the verified managed loopback port, and then accepts history only when
the UUID, client ID, complete graph, sole output node, and successful completed
status all match that submission. Each compiled plan contains a fresh,
request-bound `SaveImage` prefix so ComfyUI cannot satisfy a retry with a prior
prompt's cached output. It accepts exactly one basename-only PNG under that
prefix and retrieves it only through ComfyUI's loopback `/view` output route.

History polling and responses are bounded. On timeout or any rejected result,
HanClassStudio makes a best-effort call to ComfyUI's targeted, idempotent
single-job cancellation endpoint; it does so only while the verified Runtime
port and process identity still match, so it cannot interrupt work on a
replacement listener. A late completion has no publication path and cannot
enter a project manifest.

Before project persistence, HanClassStudio validates PNG signature, complete
chunk framing, every CRC, a single IHDR, exact requested dimensions, at least
one IDAT, terminal IEND, maximum 16 MiB, no trailing bytes, and no
`tEXt`/`zTXt`/`iTXt` metadata. It records exact bytes and SHA-256.
After byte validation and before any project file is written, it revalidates
the Runtime installation, process and port, model file installation, and fixed
workflow identities captured in the compiled plan, together with a fresh
machine-compatibility conclusion. It repeats that validation immediately
before writing image/provenance files and again immediately before Asset
Manifest publication. A restart, CPU fallback, compatibility failure, or
identity change rejects the result; already-written candidate files are
removed if the final publication check fails.

The result is a `VerifiedImageArtifact` containing:

- project-relative PNG path, MIME, dimensions, size, and SHA-256;
- a separately hashed project-relative provenance record;
- Runtime version, source commit, installation identity, process identity, and
  loopback port;
- model package/version/manifest/checkpoint/installation identities;
- workflow package/version/digest;
- request and compiled-plan hashes;
- fixed prompt profile, compiled prompts, sampling, seed, unique output prefix,
  prompt ID, source trace, and timestamps.

The same artifact is nested in an `AssetFile`, with a generated candidate,
`pending_review`, and local-generation compatibility metadata, then atomically
registered in `assets/data/asset_manifest.json`. Image and provenance files are
removed if registration fails. Generation, fresh bounded Manifest read,
registration, and optimistic revision check share the model-mutation lock, so
concurrent requests cannot overwrite each other's entries and repair/uninstall
cannot overlap an executing generation. The Manifest read and optimistic
revision check are repeated after the long-running provider execution and again
immediately before publication, so a completed concurrent project mutation is
rejected instead of being overwritten. This endpoint does not update lesson
content, accept the image for the teacher, render, export, or bypass a quality
gate.

The fixed seed is captured for controlled retry and audit, but it is not a
promise of byte-identical output across PyTorch, operating-system, or hardware
changes.

## Real opt-in validation

Run the macOS Apple Silicon lifecycle with:

```bash
HCS_RUN_REAL_COMFYUI_IMAGE=1 \
HCS_COMFYUI_IMAGE_REAL_REPORT="$PWD/runtime/phase2c-validation/report.json" \
HCS_COMFYUI_IMAGE_REAL_OUTPUT_DIR="$PWD/runtime/phase2c-validation" \
PYTHONPATH=apps/api/src uv run --project apps/api \
python -m pytest apps/api/tests/test_comfyui_image_real_opt_in.py -v
```

The opt-in test performs real Runtime installation, one exact model download,
deep model/workflow validation, Runtime start, live joint health, one 512×384
classroom greeting generation, PNG/provenance/manifest checks, Runtime stop,
repair from a locally copied and re-hashed verified model pair, a second
Runtime start and live joint revalidation, another stop, model uninstall,
Runtime uninstall, and project-asset preservation. Reports, model bytes,
caches, Runtime trees, and generated images live under ignored Runtime or
pytest directories and are never committed.

### Validation evidence — 2026-07-27 Asia/Bangkok (2026-07-26 UTC)

The lifecycle passed on a 16 GB Apple Silicon machine running macOS 26.5.2:

| Check | Result |
| --- | --- |
| Strict upstream model download | 2,132,696,762 bytes and SHA-256 `e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916` verified |
| SafeTensors inspection | 201,982-byte header, 1,145 F16 tensors including valid rank-0 tensors, metadata and contiguous offsets verified |
| Runtime install | 187.888 s |
| Model install / post-generation repair | 1.863 s / 2.842 s from the separately re-hashed ignored validation cache |
| Runtime start | 56.910 s initially; 7.453 s after repair, managed loopback port `8188` |
| Joint capability | Runtime, model, workflow, core nodes, and checkpoint inventory all ready; `generation_ready=true` |
| Post-repair joint capability | Second live check passed with all four readiness facts true before final stop |
| Real generation | 24.223 s, one 512×384 RGB PNG, 341,808 bytes |
| Image SHA-256 | `834306448582d195bb96f96fa2513b30f560bcf995108b886c687fcc843c6de0` |
| Provenance SHA-256 | `16b13b8924c764850ca62387b922b5cdc94503dc60d166383ccb3438915425f6` |
| Registration | `VerifiedImageArtifact` `img-52f57fda24abf00f3e08b9bb` nested in the project Asset Manifest as `pending_review` |
| Cleanup | Model removed, Runtime removed, project image preserved |
| Total opt-in gate | `1 passed in 301.86s` |

The first live inspection also found that the upstream file contains legal
SafeTensors rank-0 tensors (`shape: []`). The validator initially rejected them
and rolled back without publishing the model. The implementation was corrected
to apply SafeTensors scalar semantics (one element for an empty dimension
list), covered by a regression fixture, and the complete lifecycle then passed.
This is concrete fail-closed and recovery evidence rather than a relaxed model
identity.

The retained test image is an original, text-free illustration of four stylized
figures against a plain background. It is technically valid and carries no
requested copyrighted character. It does not reliably express the requested
wave/greeting, exact person count, or classroom environment, which confirms
that SD 1.5 prompt adherence and classroom-semantic quality remain
teacher-review risks; the artifact therefore stays `pending_review`.

## Explicit non-goals

This slice does not add multiple models, a marketplace, arbitrary URLs,
arbitrary workflow JSON, custom nodes, ComfyUI Manager, LoRA, ControlNet,
external VAE files, image editing, inpainting, character consistency, batches,
automatic lesson image generation, cloud fallback, Windows/Linux installation,
video generation, performance claims, classroom validation, or automatic
teacher acceptance.
