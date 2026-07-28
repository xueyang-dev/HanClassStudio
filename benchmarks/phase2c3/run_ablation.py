"""Real, bounded SSD-1B prompt/parameter ablation runner.

This is an opt-in evaluation executor. It never edits the production ComfyUI
Model Package or Workflow Pack and accepts no caller-supplied graph.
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
from ablation_contract import (
    AblationError,
    AblationRunner,
    AblationTask,
    aggregate_report,
    build_tasks,
    load_spec,
    read_json,
    sha256_file,
    write_review_package,
)
from diffusers import (
    DDIMScheduler,
    DPMSolverMultistepScheduler,
    EulerAncestralDiscreteScheduler,
    EulerDiscreteScheduler,
    StableDiffusionXLPipeline,
)

SCHEDULERS = {
    "euler": EulerDiscreteScheduler,
    "euler_a": EulerAncestralDiscreteScheduler,
    "dpm++": DPMSolverMultistepScheduler,
    "ddim": DDIMScheduler,
}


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


def _identity(spec: dict[str, Any], model_dir: Path, lora_file: Path) -> dict[str, Any]:
    files: dict[str, dict[str, Any]] = {}
    for item in spec["model"]["selected_files"]:
        path = model_dir / item["path"]
        if not path.is_file() or path.stat().st_size != item["bytes"] or sha256_file(path) != item["sha256"]:
            raise AblationError(f"fixed SSD model file identity mismatch: {path}")
        files[item["path"]] = {"bytes": path.stat().st_size, "sha256": item["sha256"]}
    lora = spec["lora"]
    if not lora_file.is_file() or lora_file.stat().st_size != lora["bytes"] or sha256_file(lora_file) != lora["sha256"]:
        raise AblationError(f"fixed LoRA identity mismatch: {lora_file}")
    return {
        "backend": "huggingface-diffusers",
        "diffusers_revision": spec["runtime_contract"]["diffusers_revision"],
        "torch_version": torch.__version__,
        "device": "mps",
        "host_contract": spec["host_contract"],
        "model_id": spec["model"]["id"],
        "model_revision": spec["model"]["revision"],
        "model_files": files,
        "lora_id": lora["id"],
        "lora_bytes": lora_file.stat().st_size,
        "lora_sha256": lora["sha256"],
        "vae_dtype": "float32",
    }


class SSD1BExecutor:
    def __init__(self, model_dir: Path, lora_file: Path, *, width: int, height: int) -> None:
        self.process = psutil.Process()
        self.width = width
        self.height = height
        started = time.monotonic()
        self.pipeline = StableDiffusionXLPipeline.from_pretrained(
            model_dir.resolve(),
            torch_dtype=torch.float16,
            variant="fp16",
            use_safetensors=True,
            local_files_only=True,
        )
        self.pipeline.to("mps")
        # MPS fp16 VAE decode can overflow for SDXL-family checkpoints.
        self.pipeline.vae.to(dtype=torch.float32)
        self.pipeline.enable_attention_slicing()
        self.pipeline.set_progress_bar_config(disable=True)
        self.load_seconds = time.monotonic() - started
        self.load_rss = self.process.memory_info().rss
        self.load_mps = _mps_memory()
        self.pipeline.load_lora_weights(lora_file.parent, weight_name=lora_file.name)
        self.lora_load_seconds = time.monotonic() - started - self.load_seconds
        self._scheduler_name: str | None = None

    def _set_scheduler(self, name: str) -> None:
        if self._scheduler_name == name:
            return
        scheduler_class = SCHEDULERS.get(name)
        if scheduler_class is None:
            raise AblationError(f"unsupported scheduler profile: {name}")
        config = dict(self.pipeline.scheduler.config)
        if name == "dpm++":
            config.update({"algorithm_type": "dpmsolver++", "solver_order": 2, "lower_order_final": True})
        self.pipeline.scheduler = scheduler_class.from_config(config)
        self._scheduler_name = name

    def __call__(self, task: AblationTask) -> dict[str, Any]:
        self._set_scheduler(task.plan["scheduler"])
        before_rss = self.process.memory_info().rss
        before_mps = _mps_memory()
        started = time.monotonic()
        generator = torch.Generator(device="cpu").manual_seed(task.seed)
        with torch.inference_mode():
            output = self.pipeline(
                prompt=task.plan["positive_prompt"],
                negative_prompt=task.plan["negative_prompt"],
                width=self.width,
                height=self.height,
                num_inference_steps=task.plan["steps"],
                guidance_scale=task.plan["guidance_scale"],
                generator=generator,
            )
        image = output.images[0]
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
                "lora_load_seconds": round(self.lora_load_seconds, 3),
                "rss_before_bytes": before_rss,
                "rss_after_bytes": self.process.memory_info().rss,
                "rss_load_bytes": self.load_rss,
                "mps_before": before_mps,
                "mps_after": _mps_memory(),
                "mps_load": self.load_mps,
                "swap_usage": _swap_usage(),
                "near_solid_warning": near_solid,
                "device": "mps",
                "scheduler_profile": task.plan["scheduler"],
                "steps": task.plan["steps"],
                "guidance_scale": task.plan["guidance_scale"],
            },
        }


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", type=Path, default=Path("benchmarks/phase2c3/ablation.v1.json"))
    parser.add_argument("--model-dir", type=Path, default=Path("runtime/phase2c3-prompt-parameter-ablation/model"))
    parser.add_argument("--lora-file", type=Path, default=Path("runtime/phase2c3-prompt-parameter-ablation/lora/pytorch_lora_weights.safetensors"))
    parser.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c3-prompt-parameter-ablation"))
    parser.add_argument("--stage", choices=["prompt-only", "parameter-only", "top-combo-confirmation"])
    parser.add_argument("--combos", help="Comma-separated prompt:parameter pairs for confirmation, at most three")
    parser.add_argument("--max-attempts", type=int, default=1)
    parser.add_argument("--stop-after", type=int)
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--review-package", action="store_true")
    parser.add_argument("--preview", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _args()
    spec = load_spec(args.spec)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    selection_path = args.output_dir / "selection.v1.json"
    selection = read_json(selection_path) if selection_path.exists() else None
    if args.report_only:
        report = aggregate_report(spec, args.output_dir, selection=selection)
        if args.review_package:
            write_review_package(spec, args.output_dir)
        print(json.dumps({"status": "report", "total": report["total"], "succeeded": report["succeeded"], "failed": report["failed"], "pending": report["pending"]}, ensure_ascii=False))
        return
    if not args.stage:
        raise SystemExit("--stage is required unless --report-only is used")
    combos = None
    if args.combos:
        combos = []
        for raw in args.combos.split(","):
            prompt_id, separator, parameter_id = raw.strip().partition(":")
            if not separator:
                raise SystemExit(f"invalid combo: {raw}")
            combos.append((prompt_id, parameter_id))
    tasks = build_tasks(spec, args.stage, combos=combos)
    if args.preview:
        print(json.dumps({"stage": args.stage, "tasks": len(tasks), "first": tasks[0].plan if tasks else None}, ensure_ascii=False, indent=2))
        return
    state_path = args.output_dir / "state" / f"{args.stage}.json"
    identity = _identity(spec, args.model_dir, args.lora_file)
    runner = AblationRunner(spec, args.output_dir, state_path, identity, tasks)
    executor = SSD1BExecutor(args.model_dir, args.lora_file, width=spec["runtime_contract"]["width"], height=spec["runtime_contract"]["height"])
    state = runner.run(executor, max_attempts=max(1, args.max_attempts), stop_after=args.stop_after)
    report = aggregate_report(spec, args.output_dir, selection=selection)
    if args.review_package:
        write_review_package(spec, args.output_dir)
    print(json.dumps({"stage": args.stage, "status": state["status"], "tasks": len(tasks), "succeeded": report["succeeded"], "failed": report["failed"], "pending": report["pending"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
