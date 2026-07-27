"""Run the pinned official Diffusers SDXL LoRA trainer on the original set."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path


def build_command(args: argparse.Namespace) -> list[str]:
    script = args.diffusers_source / "examples/text_to_image/train_text_to_image_lora_sdxl.py"
    if not script.is_file():
        raise SystemExit(f"official Diffusers trainer is missing: {script}")
    return [
        str(args.python), "-m", "accelerate.commands.launch",
        "--num_processes", "1",
        str(script),
        "--pretrained_model_name_or_path", str(args.model_dir.resolve()),
        "--train_data_dir", str(args.dataset_dir.resolve()),
        "--caption_column", "text",
        "--resolution", "512",
        "--center_crop",
        "--random_flip",
        "--train_batch_size", "1",
        "--gradient_accumulation_steps", "2",
        "--gradient_checkpointing",
        "--max_train_steps", str(args.max_train_steps),
        "--checkpointing_steps", str(max(1, args.max_train_steps // 2)),
        "--checkpoints_total_limit", "2",
        "--learning_rate", "1e-4",
        "--lr_scheduler", "constant",
        "--lr_warmup_steps", "0",
        "--mixed_precision", "fp16",
        "--rank", "4",
        "--seed", "4242",
        "--output_dir", str(args.output_dir.resolve()),
        "--report_to", "none",
        "--dataloader_num_workers", "0",
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", type=Path, default=Path("runtime/phase2c2-model-evaluation/env/bin/python"))
    parser.add_argument("--diffusers-source", type=Path, default=Path("runtime/phase2c2-model-evaluation/diffusers-source"))
    parser.add_argument("--model-dir", type=Path, default=Path("runtime/phase2c2-model-evaluation/models/ssd-1b-60987f37"))
    parser.add_argument("--dataset-dir", type=Path, default=Path("runtime/phase2c2-model-evaluation/dataset"))
    parser.add_argument("--output-dir", type=Path, default=Path("runtime/phase2c2-model-evaluation/ssd-flat-cartoon-lora"))
    parser.add_argument("--max-train-steps", type=int, default=12)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    command = build_command(args)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "command.json").write_text(json.dumps({"command": command, "created_at": time.time()}, indent=2) + "\n", encoding="utf-8")
    if args.dry_run:
        print(json.dumps({"command": command}, ensure_ascii=False))
        return
    started = time.monotonic()
    log_path = args.output_dir / "training.log"
    env = {**os.environ, "PYTORCH_ENABLE_MPS_FALLBACK": "1"}
    with log_path.open("w", encoding="utf-8") as log:
        completed = subprocess.run(command, cwd=args.diffusers_source, env=env, stdout=log, stderr=subprocess.STDOUT, check=False)
    duration = round(time.monotonic() - started, 3)
    lora_files = [{"path": str(path.relative_to(args.output_dir)), "size_bytes": path.stat().st_size} for path in args.output_dir.rglob("*.safetensors") if path.is_file()]
    metrics = {"status": "succeeded" if completed.returncode == 0 else "failed", "returncode": completed.returncode, "duration_seconds": duration, "lora_files": lora_files, "command": command, "official_diffusers_source": str(args.diffusers_source)}
    (args.output_dir / "training-metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False))
    if completed.returncode:
        raise SystemExit(completed.returncode)


if __name__ == "__main__":
    main()
