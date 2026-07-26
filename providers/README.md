# HanClassStudio provider fixtures

This directory contains first-party **sandbox fixtures** used to verify the
Provider Registry installation lifecycle. The fixtures are not PaddleOCR,
Ollama, Tesseract, LM Studio, or any other third-party tool, and this project
does not download, install, execute, or redistribute those tools through the
sandbox executor.

The Provider Registry links to this directory as source evidence. Third-party
names, code, models, and trademarks remain the property of their respective
rights holders. A registry lifecycle transition must never be interpreted as a
production Provider being installed or available.

`fixtures/local-image-basic-v1.json` is the phase-1 Provider Hub capability
package fixture. It is a small, non-executable JSON document with a fixed
checksum. The real Hub task runner copies it through isolated staging, validates
its Runtime/Model Package/Workflow Pack declarations, commits it atomically,
and runs deterministic health/smoke checks. It is not an image model and its
successful installation must not be presented as third-party model execution.

`comfyui/runtime-manifest.v1.json` is a different, code-owned Phase 2B Runtime
contract. It pins the official ComfyUI project to a full commit, exact archive
URL/size/SHA-256/root, full extracted-tree and critical-file identities,
license, archive budgets, fixed launch boundary, platform matrix, and an
isolated dependency lock. The
manifest contains data only and cannot add commands, models, workflows, custom
nodes, or remote sources. `comfyui/locks/comfyui-macos-arm64-py311.lock` is the
generated dependency inventory for the single experimental macOS Apple Silicon
adapter. See `docs/comfyui-runtime-phase-2b.md` for source attribution, GPL
obligations, security, lifecycle, testing, and explicit non-goals.

`comfyui/model-package-sd15-fp16.v1.json` is the separate Phase 2C contract for
one commit-pinned Comfy Org Stable Diffusion v1.5 FP16 SafeTensors checkpoint
and its pinned CreativeML Open RAIL-M license text. The code-owned installer
accepts no other URL or model identity. The matching
`comfyui/workflows/teaching-illustration-sd15-core.v1.json` authorizes only the
seven listed official core nodes and fixed sampling/output policy. See
`docs/comfyui-teaching-image-phase-2c.md`; neither file grants registry data
generic model-download or ComfyUI-graph execution authority.
