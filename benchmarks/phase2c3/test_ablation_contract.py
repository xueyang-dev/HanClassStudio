from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

from ablation_contract import (
    AblationRunner,
    aggregate_report,
    build_tasks,
    load_spec,
    verify_png,
    write_review_package,
)

ROOT = Path(__file__).parents[2]
SPEC = ROOT / "benchmarks/phase2c3/ablation.v1.json"


def _png(width: int = 512, height: int = 512) -> bytes:
    raw = b"".join(b"\x00" + b"\x80\x90\xa0" * width for _ in range(height))
    compressed = zlib.compress(raw)

    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def test_fixed_matrix_and_profiles() -> None:
    spec = load_spec(SPEC)
    assert len(build_tasks(spec, "prompt-only")) == 40
    assert len(build_tasks(spec, "parameter-only")) == 32
    assert len(build_tasks(spec, "top-combo-confirmation", combos=[("P1", "A1"), ("P2", "A0"), ("P0", "A0")])) == 12
    p0 = build_tasks(spec, "prompt-only")[0].plan["positive_prompt"]
    p1 = build_tasks(spec, "prompt-only")[8].plan["positive_prompt"]
    assert p0.startswith("flatcartoonstyle,")
    assert "ONE PERSON ONLY" in p1 or "ONE RED APPLE ONLY" in p1
    assert spec["parameter_profiles"][0]["scheduler_class"] == "EulerDiscreteScheduler"


def test_png_verifier_and_resumable_artifact_contract(tmp_path: Path) -> None:
    spec = load_spec(SPEC)
    tasks = build_tasks(spec, "top-combo-confirmation", combos=[("P0", "A0")])[:1]
    output = tmp_path / "run"
    state_path = output / "state" / "confirmation.json"
    identity = {"model": "ssd-test", "lora": "lora-test", "runtime": "mps"}
    payload = _png()
    assert verify_png(payload, width=512, height=512)["width"] == 512
    calls: list[str] = []

    def execute(task):
        calls.append(task.key)
        return {"png_bytes": payload, "technical": {"duration_seconds": 0.1, "near_solid_warning": False}}

    runner = AblationRunner(spec, output, state_path, identity, tasks)
    assert runner.run(execute)["status"] == "completed"
    assert len(calls) == 1
    runner = AblationRunner(spec, output, state_path, identity, tasks)
    assert runner.run(execute)["status"] == "completed"
    assert len(calls) == 1
    report = aggregate_report(spec, output)
    assert report["succeeded"] == 1
    assert report["teacher_review"]["reviewed"] == 0
    package = write_review_package(spec, output)
    reviews = json.loads((package / "teacher-reviews.pending.json").read_text())
    assert len(reviews["reviews"]) == 1
    assert reviews["reviews"][0]["better_than_baseline"] is None
