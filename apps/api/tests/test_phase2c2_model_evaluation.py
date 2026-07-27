from __future__ import annotations

import struct
import zlib
from pathlib import Path

from hcs_api.phase2c2_model_evaluation import (
    EvaluationRunner,
    aggregate_report,
    build_tasks,
    load_spec,
    sha256_json,
    verify_png,
    write_review_package,
)

ROOT = Path(__file__).parents[3]
SPEC = ROOT / "benchmarks/phase2c2/model-evaluation.v1.json"


def _png(width: int = 512, height: int = 512) -> bytes:
    raw = b"".join(b"\x00" + b"\x80\x90\xa0" * width for _ in range(height))
    compressed = zlib.compress(raw)

    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def test_spec_has_six_cases_and_sana_is_fail_closed() -> None:
    spec = load_spec(SPEC)
    assert len(spec["cases"]) == 6
    assert len(build_tasks(spec)) == 24
    sana = next(item for item in spec["candidates"] if item["id"] == "sana-600m-512")
    assert sana["run_enabled"] is False
    assert "NVIDIA Processors" in sana["blocked_reason"]


def test_png_verifier_checks_fixed_dimensions() -> None:
    payload = _png()
    verified = verify_png(payload, expected_width=512, expected_height=512)
    assert verified["size_bytes"] == len(payload)
    assert len(verified["sha256"]) == 64


def test_runner_is_idempotent_and_writes_asset_manifest_and_reviews(tmp_path: Path) -> None:
    spec = load_spec(SPEC)
    spec["cases"] = spec["cases"][:1]
    spec["candidates"] = [spec["candidates"][0]]
    output = tmp_path / "run"
    state_path = output / "state.json"
    identity = {"runtime": "test", "model": "ssd-test"}
    calls: list[str] = []

    def execute(task):
        calls.append(task.key)
        return {"png_bytes": _png(), "technical": {"duration_seconds": 0.1}}

    runner = EvaluationRunner(spec, output, state_path, identity)
    state = runner.run(execute)
    assert state["status"] == "completed"
    assert len(calls) == 4
    runner = EvaluationRunner(spec, output, state_path, identity)
    runner.run(execute)
    assert len(calls) == 4
    assert len(__import__("json").loads((output / "asset_manifest.json").read_text())["images"]) == 4
    package = write_review_package(spec, runner.state, output)
    assert (package / "comparison.html").is_file()
    assert len(__import__("json").loads((package / "teacher-reviews.pending.json").read_text())["reviews"]) == 4


def test_runner_continues_after_failure_and_retries(tmp_path: Path) -> None:
    spec = load_spec(SPEC)
    spec["cases"] = spec["cases"][:1]
    spec["candidates"] = [spec["candidates"][0]]
    output = tmp_path / "run"
    state_path = output / "state.json"
    identity = {"runtime": "test", "model": "ssd-test"}
    failed_once = {build_tasks(spec)[0].key}

    def execute(task):
        if task.key in failed_once:
            failed_once.remove(task.key)
            raise RuntimeError("one controlled failure")
        return {"png_bytes": _png(), "technical": {"duration_seconds": 0.1}}

    runner = EvaluationRunner(spec, output, state_path, identity)
    state = runner.run(execute, max_attempts=1)
    assert state["status"] == "completed_with_failures"
    assert sum(item["status"] == "succeeded" for item in state["tasks"].values()) == 3
    runner = EvaluationRunner(spec, output, state_path, identity)
    state = runner.run(execute, max_attempts=2)
    assert state["status"] == "completed"
    report = aggregate_report(spec, state, output)
    assert report["failed"] == 0
    variant_report = report["candidate_results"]["ssd-1b"]["variants"]["base"]
    assert variant_report["technical_success_rate"] == 1.0
    assert variant_report["mean_duration_seconds"] == 0.1
    assert sha256_json(identity) == state["identity_sha256"]
