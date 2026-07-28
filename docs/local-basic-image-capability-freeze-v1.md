# Local Basic Image Capability Freeze and Compatibility Contract v1

Status: frozen production capability contract

Contract version: `1.0.0`

Contract schema: `hanclassstudio.local_image_compatibility_contract.v1`

Contract file: `providers/comfyui/local-image-compatibility.v1.json`

Contract SHA-256:
`493723bacabef0edf3b1fef69862c8fb1a9635cbf1729bbfe96cfe4e2a4662b8`

This document closes the current local image-generation implementation as one
teacher-facing capability named **Local basic image generation**. It adds
machine compatibility as a backend-authoritative precondition without
broadening the model, workflow, prompt, sampling, or product surface.

## Frozen capability identity

The production capability is the following indivisible identity set:

| Layer | Fixed identity |
| --- | --- |
| Runtime | `hcs.comfyui-runtime`, ComfyUI `0.28.0`, upstream commit `700821e1364eaab0e8f21c538a2131719fec57bf` |
| Runtime manifest | `providers/comfyui/runtime-manifest.v1.json`, SHA-256 `e6550ecd7a4b43aa85c7312cb69cc006651ea832e184867e1494699760ac186a` |
| Model Package | `hcs.sd15-teaching-illustration-fp16`, version `1.5-fp16-emaonly` |
| Model manifest | `providers/comfyui/model-package-sd15-fp16.v1.json`, SHA-256 `b86be7b3fc04afc839913e1d7a20aba19d4a0de401beeb08e970c829ef40c658` |
| Model payload | `v1-5-pruned-emaonly-fp16.safetensors`, 2,132,696,762 bytes, SHA-256 `e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916` |
| Workflow Pack | `hcs.teaching-illustration-sd15-core`, version `1.0.0` |
| Workflow manifest | `providers/comfyui/workflows/teaching-illustration-sd15-core.v1.json`, SHA-256 `e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e` |
| Prompt profile | `soft-flat-educational-v1`, exact prefix, suffix, and negative prompt from the Workflow Pack |
| Sampling | one image; 20 steps; CFG 7; Euler; normal scheduler; denoise 1.0 |
| Dimensions | `512×512`, `512×384`, or `512×288`, selected only by the request aspect-ratio enum |
| Output | one PNG, at most 16 MiB, no PNG text metadata |
| Artifact | `hanclassstudio.verified_image_artifact.v1` plus a hash-bound provenance record and Asset Manifest registration |
| Review boundary | every generated candidate remains `pending_review`; generation never implies teacher acceptance or classroom suitability |

The existing `TeachingImageRequest` is the only public generation input.
HanClassStudio continues to compile the fixed graph internally. Callers cannot
select or submit an implementation-level model, workflow, node, prompt profile,
sampling configuration, output path, or batch.

SSD-1B and any style-adapter experiments remain evaluation evidence only. They
are not members of this identity set and cannot satisfy this contract.

## Compatibility states

The local-image compatibility probe has a capability-specific four-state
contract. It is separate from the Provider Hub's generic hardware summary.

| State | Meaning | Mutation and generation behavior |
| --- | --- | --- |
| `compatible` | Every fixed requirement is known, met, identity-verified, and fully supported. | Allowed subject to the operation-specific disk reserve and normal lifecycle checks. No current platform row claims this unrestricted level. |
| `compatible_limited` | Every blocking requirement is met, but a known non-blocking limitation remains. | Allowed subject to operation-specific disk reserve and normal lifecycle checks. The current validated Apple Silicon row is in this state because support remains experimental. |
| `incompatible` | A known blocking requirement is not met. | Install, repair, start, and generation fail closed. Stop and owned uninstall remain available for recovery. |
| `unknown` | A required fact or fixed contract identity cannot be verified. | Same fail-closed behavior as incompatible. The UI cannot override it. |

`model_compatible` is true only for `compatible` and
`compatible_limited`. A compatibility label is never inferred from whether the
model happens to be installed.

## Supported matrix

| OS | Architecture | Backend | Memory | Validation | Result |
| --- | --- | --- | --- | --- | --- |
| macOS 14 or newer | Apple Silicon `arm64` | verified Apple Metal/MPS | at least 16 GiB unified memory | real lifecycle passed on Apple M4 / 16 GB on 2026-07-27 | `compatible_limited` when fixed identities and the action's disk reserve also pass |
| macOS with a known older version | any | any | any | not supported | `incompatible` |
| macOS | non-`arm64` | any | any | not supported | `incompatible` |
| Windows or Linux | any | any | any | no production implementation | `incompatible` |
| Any row with an unreadable OS version, memory, disk, backend, or compatibility contract | any | unknown | unknown | unverifiable | `unknown` |
| Any row with a known Runtime, Model Package, or Workflow Pack manifest mismatch | any | any | any | identity rejected | `incompatible` |

There is no silent CPU fallback, substitute model, lower-memory profile, or
unverified platform adapter.

## Disk contract

The contract records both payload evidence and action gates:

| Requirement | Bytes | Purpose |
| --- | ---: | --- |
| Fixed Runtime download | 673,583,054 | reviewed Runtime artifact total |
| Fixed model package download | 2,132,711,147 | checkpoint plus pinned license payload |
| Temporary download peak | 2,132,711,147 | largest single staged download |
| Full Runtime install | 10,737,418,240 (10 GiB) free | reserve before first Runtime install |
| Runtime repair | 8,589,934,592 (8 GiB) free | reserve before Runtime replacement |
| Model install or repair | 5,368,709,120 (5 GiB) free | reserve for staged model publication |
| Start or generate | 1,073,741,824 (1 GiB) free | minimum operating reserve |

Insufficient space for a full installation can produce
`compatible_limited` while still allowing an existing complete installation to
start and generate. Every action independently applies its own threshold.

## Reason codes

Reasons are structured backend facts. The WebUI localizes the code and does not
derive safety decisions from the message.

| Code | Classification |
| --- | --- |
| `unsupported_os` | known incompatible OS |
| `unsupported_architecture` | known incompatible CPU architecture |
| `os_version_too_old` | known incompatible macOS version |
| `os_version_unknown` | required macOS version could not be verified |
| `mps_unavailable` | required Metal/MPS backend is known to be unavailable |
| `mps_probe_failed` | Metal/MPS availability could not be verified |
| `memory_below_minimum` | known memory below 16 GiB |
| `memory_unknown` | total memory could not be verified |
| `disk_below_runtime_minimum` | free disk below the 1 GiB run/generation reserve |
| `disk_below_install_minimum` | non-blocking capability limitation; one or more installation actions may still be gated by their stricter threshold |
| `disk_unknown` | free disk could not be verified |
| `platform_not_real_validated` | platform lacks required real lifecycle evidence |
| `experimental_support` | non-blocking limitation for the current validated Apple Silicon row |
| `requirements_contract_unavailable` | versioned compatibility contract could not be safely loaded |
| `requirements_contract_identity_mismatch` | compatibility contract bytes no longer match the code-pinned SHA-256 |
| `requirements_identity_mismatch` | Runtime, Model Package, or Workflow Pack manifest bytes no longer match the compatibility contract |

Operation refusal uses stable public codes:
`machine_compatibility_unknown`, `machine_incompatible`, and
`insufficient_disk`.

## Readiness and operation gates

The states remain deliberately non-equivalent:

```text
runtime_ready
!= model_compatible
!= model_installed
!= workflow_ready
!= generation_ready
```

The generation capability schema is
`hanclassstudio.local_image_generation_capability.v2` and reports all five
facts. Its positive condition is:

```text
generation_ready =
  live_deep_check_requested
  AND runtime_ready
  AND live Runtime primary inference device is MPS
  AND model_compatible
  AND model_installed
  AND exact model installation is ready
  AND workflow_ready
  AND no technical error
```

The compatibility contract SHA-256 participates in the cached joint-capability
fingerprint. A Runtime-only installation therefore cannot become
generation-ready, and an installed model on an incompatible machine remains
unavailable.

The backend force-refreshes compatibility:

- before Runtime install and repair;
- again after Runtime staging and immediately before owned publication;
- before Runtime start;
- again immediately before spawning the managed process;
- before model install and repair;
- again after model staging and immediately before owned publication;
- at generation deep preflight;
- after provider execution, before project files are written, and immediately
  before Asset Manifest publication;
- when the teacher explicitly selects **Recheck compatibility**.

Provider Hub pre-gates displayed actions, but this is only presentation. The
mutation worker or generation path checks again immediately before the
operation. No frontend state authorizes an operation.

Stop, force-stop, model uninstall, and Runtime uninstall remain governed by
their existing ownership and confirmation contracts and are intentionally
available on an unsupported machine so an owned installation can be made safe
or removed.

## Probe, expiry, and invalidation

The probe reads:

- normalized OS and architecture;
- macOS version;
- total physical memory;
- free space at the nearest existing ancestor of the managed Runtime root;
- Metal capability from the bounded, fixed-argument
  `system_profiler SPDisplaysDataType -json` probe;
- the compatibility-contract SHA-256;
- the exact Runtime, Model Package, and Workflow Pack manifest SHA-256 values.

Normal catalog reads may reuse a process-local result for at most 300 seconds.
An expired entry is re-probed. The four code-owned contract and manifest files
also form a cache-input fingerprint, so changing, removing, or restoring any of
them bypasses an otherwise unexpired entry. Inputs are fingerprinted both
before and after a probe; a change during probing is an identity mismatch and
fails closed. The explicit recheck and every compatibility-gated install,
repair, start, or generation path bypass the cache. Any unreadable fact,
malformed response, probe failure, manifest change, or compatibility-contract
change invalidates a positive result and fails closed.

The pre-install probe uses positive, bounded `system_profiler` Metal evidence.
Once ComfyUI is running, the pinned `/system_stats` contract must additionally
report `devices[0].type == "mps"`. A missing device list, an ambiguous response,
or `cpu` as the primary device is a Runtime identity failure; it cannot become
`runtime_ready` or `generation_ready`.

The current machine probe is not a performance benchmark. A compatible result
means only that the fixed capability meets its installation and execution
preconditions; it does not predict image quality, latency, or pedagogical
fitness.

## Accepted P2 operational boundaries

The final boundary audit accepts the following limitations without weakening
any backend gate:

- Volatile catalog facts such as free disk and pre-start Metal evidence may be
  displayed for up to the 300-second cache TTL. Every install, repair, start,
  generation, and publication boundary force-refreshes before it can mutate or
  authorize output; code-owned manifest changes invalidate the cache
  immediately.
- Disk evidence is the operating system's free-byte count for the nearest
  existing ancestor of the managed Runtime root. It does not predict APFS
  purgeable space, external quota changes, or concurrent writers. Staged writes
  remain bounded and a failed reserve check or write rolls back without
  claiming installation or generation readiness.
- Stop, force-stop, and owned uninstall deliberately bypass machine
  compatibility so an unsupported machine can recover. They do not bypass
  process, file, root, or destructive-confirmation ownership checks. If the
  code-owned Runtime or model manifest itself is unavailable or has the wrong
  identity, recovery fails closed rather than stopping an unknown process or
  deleting an unowned file; restore the exact reviewed checkout and retry.
- Metal/MPS compatibility and a technically valid artifact are not image
  quality evidence. Every result remains `pending_review`; **Local basic image
  generation** is never a teaching-quality guarantee.

### Detector validation — 2026-07-28

The real probe on the development Apple Silicon host reported macOS `26.5.2`,
`arm64`, 17,179,869,184 bytes of unified memory, an available Metal/MPS
backend, more than the 10 GiB full-install reserve, and matching identities for
all three fixed manifests. The result was `compatible_limited` with the sole
non-blocking reason `experimental_support`. No Runtime, model, image, cache, or
real-generation artifact was installed or produced for this detector check.

## Product and storage boundary

Provider Hub presents one teacher-facing **Local basic image generation** card
with machine status, reasons, recheck, and the five readiness facts. It does not
present implementation-level model, sampling, extension, or marketplace
controls.

Physical ownership remains:

```text
runtime/providers/hcs.comfyui-runtime/  managed executable Runtime
runtime/provider-models/comfyui/        managed fixed model and license
runtime/provider-data/comfyui/          managed input/output/temp/user data
runtime/projects/<project>/             teacher project assets and manifests
```

No model, generated image, cache, Runtime tree, temporary download, or real
validation report belongs in Git.

## Frozen non-goals

This capability freeze does not add or promote:

- another production model or any model selection;
- alternate prompt or sampling profiles;
- arbitrary workflows, custom nodes, or extension packages;
- image editing, consistency controls, batches, or automatic lesson images;
- cloud fallback;
- Windows or Linux installation;
- a local performance guarantee;
- automatic teacher scoring or acceptance.

Changes to any fixed identity, platform row, threshold, prompt, sampling value,
or teacher-review boundary require a new versioned contract and a separate
real-validation decision. They are not maintenance changes to v1.
