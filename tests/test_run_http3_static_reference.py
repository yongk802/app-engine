"""Offline regression coverage for the immutable static measurement series."""
import gzip
import hashlib
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_static_reference
    return run_http3_static_reference


def test_plans_freeze_every_attempt_and_both_control_repetitions(lab):
    plan = lab.registration({"runner": "1" * 40})
    assert plan["control_blocks"] == 2 and plan["required"] == 20
    assert len(plan["schedule"]["comparison"]) == 24
    for case, blocks in plan["schedule"].items():
        for number, block in enumerate(blocks, 1):
            assert block["number"] == number and block["seed"] == 20261222 + number
            assert block["arms"] == lab.cells.schedule(number, case == "control")
    assert plan["requests"] == 1024 and plan["go_default"] is False
    assert lab.digest(plan) == lab.digest(lab.registration({"runner": "1" * 40}))
    assert lab.digest(plan) != lab.digest(lab.registration({"runner": "2" * 40}))


def test_writes_each_receipt_once_and_checks_raw_payload(lab, tmp_path):
    data = {"profile": 4, "cells": ["x", 3]}
    path = tmp_path / "trial.json.gz"
    lab.save(path, data)
    expected = path.read_bytes()
    assert json.loads(gzip.decompress(expected)) == data == lab.load(path)
    with pytest.raises(FileExistsError):
        lab.save(path, {"bad": True})
    assert path.read_bytes() == expected
    next_file = tmp_path / "copy.json.gz"
    lab.save(next_file, data)
    assert expected == next_file.read_bytes()
    for i, raw in enumerate([b'{"a":2,"a":3}', b'{"r":1e999}', b'{"r":NaN}', b'[]']):
        target = tmp_path / f"bad-{i}.json.gz"
        target.write_bytes(gzip.compress(raw))
        with pytest.raises(ValueError):
            lab.load(target)


def test_pins_cannot_be_swapped_or_follow_links(lab, tmp_path):
    file = tmp_path / "file"
    file.write_bytes(b"valid")
    pin = hashlib.sha256(file.read_bytes()).hexdigest()
    lab.pinned(file, pin)
    with pytest.raises(ValueError):
        lab.pinned(file, "f" * 64)
    link = tmp_path / "link"
    link.symlink_to(file)
    with pytest.raises(ValueError):
        lab.pinned(link, pin)


def test_prior_attempts_require_matching_plan_and_contiguous_files(lab, tmp_path):
    def put(i, *, status="complete", plan="b" * 64):
        lab.save(tmp_path / f"control-{i:02d}.json.gz", {
            "status": status, "registration_sha256": plan, "number": i, "control": True,
            "requests": 1024, "schema": lab.SCHEMA,
        })

    assert lab.history(tmp_path, "b" * 64, True) == []
    put(2)
    with pytest.raises(ValueError):
        lab.history(tmp_path, "b" * 64, True)
    put(1)
    assert len(lab.history(tmp_path, "b" * 64, True)) == 2
    with pytest.raises(ValueError):
        lab.history(tmp_path, "a" * 64, True)
    put(3)
    with pytest.raises(ValueError):
        lab.history(tmp_path, "b" * 64, True)


def test_failed_arm_is_kept_and_never_replaced(lab, tmp_path):
    failed = {"status": "stopped", "registration_sha256": "a" * 64,
              "schema": lab.SCHEMA, "number": 1, "control": False, "requests": 1024}
    lab.save(tmp_path / "comparison-01.json.gz", failed)
    with pytest.raises(ValueError):
        lab.history(tmp_path, "a" * 64, False)
    assert lab.load(tmp_path / "comparison-01.json.gz") == failed


def test_ticks_and_secrets_are_never_substituted_on_engine_failure(lab, monkeypatch, tmp_path):
    def abort(*args):
        raise RuntimeError("synthetic-token-do-not-retain")

    monkeypatch.setattr(lab, "measure", abort)
    path = tmp_path / "control-01.json.gz"
    assert not lab.capture(path, "b" * 64, 1, True, None)
    report = lab.load(path)
    assert report["status"] == "stopped" and report["error"] == "RuntimeError"
    assert "synthetic-token" not in json.dumps(report)
    assert report["control"] and report["number"] == 1
    with pytest.raises(FileExistsError):
        lab.capture(path, "b" * 64, 1, True, None)


def test_grade_commits_to_ordered_block_bytes_and_cannot_score_another_series(lab, tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    def summarize(blocks, *, control):
        return {"control": control, "complete_blocks": len(blocks), "P01": "BLOCKED", "P03": "BLOCKED"}

    monkeypatch.setitem(sys.modules, "http3_static_verdict", SimpleNamespace(summarize=summarize))
    plan = "a" * 64
    with pytest.raises(ValueError):
        lab.grade(tmp_path, plan, True)
    for i in (1, 2):
        lab.save(tmp_path / f"control-{i:02d}.json.gz", {
            "status": "complete", "registration_sha256": plan, "number": i, "control": True,
            "requests": 1024, "schema": lab.SCHEMA,
            "arms": [{"cells": [{"successes": 1024, "cpu": {"valid": True}}]}]})
    result = lab.grade(tmp_path, plan, True)
    assert result["status"] == "graded"
    summary = lab.load(tmp_path / "repeatability.json.gz")
    assert len(summary["block_sha256"]) == 2 and summary["registration_sha256"] == plan
    lab.prerequisite(tmp_path, plan, result["sha256"])
    with pytest.raises(ValueError):
        lab.prerequisite(tmp_path, plan, "c" * 64)
    with pytest.raises(ValueError):
        lab.prerequisite(tmp_path, "0" * 64, result["sha256"])
    path = tmp_path / "control-02.json.gz"
    raw = lab.load(path)
    raw["arms"][0]["cells"][0]["successes"] = 1023
    path.write_bytes(gzip.compress(lab.packed(raw)))
    with pytest.raises(ValueError):
        lab.prerequisite(tmp_path, plan, result["sha256"])


@pytest.mark.skipif(os.name != "posix", reason="reference series uses advisory directory locks")
def test_clean_local_series_locks_out_a_second_coordinator(lab, tmp_path):
    from types import SimpleNamespace
    options = SimpleNamespace(output=tmp_path / "isolated", action="plan")
    with lab.locked(options):
        with pytest.raises(BlockingIOError):
            with lab.locked(SimpleNamespace(output=options.output, action="control")):
                pytest.fail("concurrent writer accepted")
    options.output.chmod(0o755)
    with pytest.raises(ValueError):
        with lab.locked(SimpleNamespace(output=options.output, action="control")):
            pytest.fail("shared directory accepted")
