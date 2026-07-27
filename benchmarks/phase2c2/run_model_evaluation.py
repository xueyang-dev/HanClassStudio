"""Real SSD-1B Diffusers pilot runner.

Sana is intentionally rejected before this executor can load it: the official
Sana checkpoint license is NVIDIA-processor-only, while this host is Apple
Silicon.  The runner is therefore an opt-in SSD-1B executor plus a shared
resumable contract used to preserve failed/paused state.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil
import torch
from hcs_api.phase2c2_model_evaluation import (
    EvaluationRunner,
    EvaluationTask,
    aggregate_report,
    load_spec,
    write_review_package,
)


def _swap_usage() -> str:
    try:
        return subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True, timeout=2).strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _mps_memory() -> dict[str, int | None]:
    if not hasattr(torch, "mps") or not torch.backends.mps.is_available():
        return {"allocated_bytes": None, "driver_allocated_bytes": None}
    try:
        return {
            "allocated_bytes": int(torch.mps.current_allocated_memory()),
            "driver_allocated_bytes": int(torch.mps.driver_allocated_memory()),
        }
    except RuntimeError:
        return {"allocated_bytes": None, "driver_allocated_bytes": None}


def _model_identity(model_dir: Path) -> dict[str, Any]:
    files: dict[str, dict[str, Any]] = {}
    for path in sorted(model_dir.rglob("*.safetensors")):
        if not path.is_file():
            continue
        stat = path.stat()
        files[path.relative_to(model_dir).as_posix()] = {"size_bytes": stat.st_size}
    return {"model_dir": str(model_dir), "safetensors": files}


class SSDExecutor:
    def __init__(self, model_dir: Path, lora_dir: Path | None, *, width: int, height: int) -> None:
        from diffusers import StableDiffusionXLPipeline

        self.width = width
        self.height = height
        self.lora_dir = lora_dir
        self._lora_loaded = False
        self.process = psutil.Process()
        load_started = time.monotonic()
        self.pipeline = StableDiffusionXLPipeline.from_pretrained(
            model_dir,
            torch_dtype=torch.float16,
            variant="fp16",
            use_safetensors=True,
            local_files_only=True,
        )
        self.pipeline.to("mps")
        # MPS fp16 VAE decode can overflow to NaN/black for SDXL-family
        # checkpoints; keep the denoiser fp16 but decode in float32.
        self.pipeline.vae.to(dtype=torch.float32)
        self.pipeline.enable_attention_slicing()
        self.pipeline.set_progress_bar_config(disable=True)
        self.load_seconds = time.monotonic() - load_started
        self.load_rss = self.process.memory_info().rss
        self.load_mps = _mps_memory()

    def _ensure_variant(self, task: EvaluationTask) -> None:
        wants_lora = task.variant_id == "flat-cartoon-lora"
        if not wants_lora or self._lora_loaded:
            return
        if self.lora_dir is None or not self.lora_dir.is_dir():
            raise RuntimeError("flat-cartoon LoRA directory is unavailable")
        self.pipeline.load_lora_weights(self.lora_dir, weight_name="pytorch_lora_weights.safetensors")
        self._lora_loaded = True

    def __call__(self, task: EvaluationTask) -> dict[str, Any]:
        self._ensure_variant(task)
        before_rss = self.process.memory_info().rss
        before_mps = _mps_memory()
        started = time.monotonic()
        generator = torch.Generator(device="cpu").manual_seed(task.seed)
        with torch.inference_mode():
            result = self.pipeline(
                prompt=task.plan["positive_prompt"],
                negative_prompt=task.plan["negative_prompt"],
                width=self.width,
                height=self.height,
                num_inference_steps=task.plan["steps"],
                guidance_scale=task.plan["guidance_scale"],
                generator=generator,
            )
        image = result.images[0]
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        payload = buffer.getvalue()
        extrema = image.convert("RGB").getextrema()
        near_solid = all((high - low) <= 4 for low, high in extrema)
        ended = time.monotonic()
        return {
            "png_bytes": payload,
            "technical": {
                "duration_seconds": round(ended - started, 3),
                "load_seconds": round(self.load_seconds, 3),
                "rss_before_bytes": before_rss,
                "rss_after_bytes": self.process.memory_info().rss,
                "rss_load_bytes": self.load_rss,
                "rss_delta_bytes": self.process.memory_info().rss - before_rss,
                "mps_before": before_mps,
                "mps_after": _mps_memory(),
                "mps_load": self.load_mps,
                "swap_usage": _swap_usage(),
                "near_solid_warning": near_solid,
                "device": "mps",
            },
        }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c2/model-evaluation.v1.json"))
    parser.add_argument("--model-dir", type=Path, default=Path("runtime/phase2c2-model-evaluation/models/ssd-1b-60987f37"))
    parser.add_argument("--lora-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c2-model-evaluation/ssd-pilot"))
    parser.add_argument("--state-path", type=Path)
    parser.add_argument("--stop-after", type=int)
    parser.add_argument("--max-attempts", type=int, default=1)
    parser.add_argument("--review-package", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    spec = load_spec(args.spec)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    state_path = args.state_path or args.output_dir / "run-state.json"
    identity = {
        "backend": "huggingface-diffusers",
        "diffusers_revision": "v0.36.0",
        "torch_version": torch.__version__,
        "device": "mps",
        "runtime_host": "macos-arm64-16gb",
        "candidate_id": "ssd-1b",
        "model_revision": "60987f37e94cd59c36b1cba832b9f97b57395a10",
        "model_files": _model_identity(args.model_dir),
        "lora_dir": str(args.lora_dir) if args.lora_dir else None,
        "vae_dtype": "float32",
    }
    runner = EvaluationRunner(spec, args.output_dir, state_path, identity)
    if not args.report_only:
        if not args.model_dir.is_dir():
            raise SystemExit(f"SSD model directory missing: {args.model_dir}")
        executor = SSDExecutor(
            args.model_dir,
            args.lora_dir,
            width=spec["dimensions"]["width"],
            height=spec["dimensions"]["height"],
        )
        state = runner.run(executor, max_attempts=max(1, args.max_attempts), stop_after=args.stop_after)
    else:
        state = runner.state
    if args.review_package:
        write_review_package(spec, state, args.output_dir)
    report = aggregate_report(spec, state, args.output_dir, blockers=[
        {
            "candidate_id": "sana-600m-512",
            "status": "fail_closed",
            "reason": "NVIDIA License restricts the checkpoint to NVIDIA Processors; current host is Apple Silicon.",
        }
    ])
    print(json.dumps({"status": state["status"], "succeeded": report["succeeded"], "failed": report["failed"], "pending": report["pending"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
