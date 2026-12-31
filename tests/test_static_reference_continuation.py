"""Only the recorded pre-arm loss of the CPU instrument may consume a spare block."""
import copy
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAVED = ROOT / "benchmarks/results/2026-12-30-readiness"


@pytest.fixture
def coordinator(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import continue_http3_static_reference
    return continue_http3_static_reference


def stopped():
    return json.loads(gzip.decompress((SAVED / "static-comparison-12.json.gz").read_bytes()))


def test_retained_stop_precedes_identity_and_workload(coordinator):
    decision = coordinator.ruling()
    assert decision["runner"] == coordinator.DRIVER
    assert decision["additional_faults_accepted"] == 0 and decision["next_attempt"] == 13
    assert decision["go_default"] is False and decision["release"] == "BLOCKED"
    for key, name in (("coordinator_sha256", "run_http3_static_reference.py"),
                      ("counter_sha256", "http3_static_cpu.py")):
        assert coordinator.digest(ROOT / "scripts" / name) == decision[key]
    for i, pin in enumerate(decision["observed_sha256"], 1):
        assert coordinator.digest(SAVED / f"static-comparison-{i:02d}.json.gz") == pin
    row = stopped()
    before = copy.deepcopy(row)
    fault = coordinator.reviewed_row(row, 12, decision["observed_sha256"][11], decision)
    assert row == before and row["status"] == "stopped"
    assert fault == {**row, "status": "fault", "fault_sha256": coordinator.REVIEW}
    assert "calibration" not in row and "certificate_sha256" not in row and not row["arms"]


@pytest.mark.parametrize("change", [
    {"calibration": {}}, {"certificate_sha256": "a" * 64}, {"arms": [{"cells": []}]},
    {"error": "TimeoutError"}, {"status": "complete"}, {"wall_ns": 1}, {"control": True},
    {"registration_sha256": "a" * 64}, {"number": 11}, {"fault_sha256": "a" * 64},
])
def test_not_a_general_exclusion(coordinator, change):
    decision = coordinator.ruling()
    with pytest.raises(ValueError):
        coordinator.reviewed_row({**stopped(), **change}, 12, decision["observed_sha256"][11], decision)


def test_any_other_stop_or_changed_digest_blocks_progress(coordinator):
    decision = coordinator.ruling()
    for number in (1, 11, 12, 13, 21, 22, 24):
        with pytest.raises(ValueError):
            coordinator.reviewed_row({**stopped(), "number": number}, number, "0" * 64, decision)


def test_empty_journal_must_remain_unique_and_unchanged(coordinator, tmp_path):
    decision = coordinator.ruling()
    journal = tmp_path / "comparison-12.json.partial"
    with pytest.raises(ValueError):
        coordinator.check_journal(tmp_path, decision)
    journal.touch()
    coordinator.check_journal(tmp_path, decision)
    journal.write_text("{}")
    with pytest.raises(ValueError):
        coordinator.check_journal(tmp_path, decision)
    journal.write_bytes(b"")
    extra = tmp_path / "comparison-13.json.partial"
    extra.touch()
    with pytest.raises(ValueError):
        coordinator.check_journal(tmp_path, decision)


@pytest.mark.skipif(os.name == "nt", reason="POSIX journal link check for the Darwin runner")
def test_a_journal_link_is_never_a_preflight_fault(coordinator, tmp_path):
    decision = coordinator.ruling()
    journal = tmp_path / "comparison-12.json.partial"
    target = tmp_path / "empty"
    target.touch()
    journal.symlink_to(target)
    with pytest.raises(ValueError):
        coordinator.check_journal(tmp_path, decision)


def test_continuation_rejects_reordering_and_uses_the_original_capture(coordinator, tmp_path, monkeypatch):
    import run_http3_static_reference as lab

    decision = coordinator.ruling()
    original = json.loads(gzip.decompress((SAVED / "static-registration-4f448d0.json.gz").read_bytes()))
    assert lab.registration(original["inputs"]) == original
    options = SimpleNamespace(output=tmp_path, action="comparison", registration_sha256=decision["registration_sha256"],
                              control_sha256=decision["repeatability_sha256"], attempt=13)
    calls = []
    nginx = tmp_path / "nginx"
    nginx.touch()
    monkeypatch.setattr(lab, "NGINX", nginx)
    monkeypatch.setattr(lab, "inputs", lambda *_: original["inputs"])
    monkeypatch.setattr(lab, "pinned", lambda *_: None)
    monkeypatch.setattr(lab, "load", lambda *_: original)
    monkeypatch.setattr(lab, "prerequisite", lambda *_: None)
    monkeypatch.setattr(coordinator, "reviewed_history", lambda *_: [None] * 12)

    def capture(path, pin, number, control, opts):
        assert opts is options and pin == decision["registration_sha256"] and control is False
        assert path.name == "comparison-13.json.gz"
        calls.append(number)
        path.write_bytes(b"synthetic stop")
        return False

    monkeypatch.setattr(lab, "capture", capture)
    for action, number in (("grade", None), ("comparison", 12), ("comparison", 14), ("comparison", None)):
        options.action, options.attempt = action, number
        with pytest.raises(ValueError):
            coordinator.exercise(lab, options, decision)
    options.action, options.attempt = "check", 13
    assert coordinator.exercise(lab, options, decision)["next"] == 13 and not calls
    options.action = "comparison"
    assert coordinator.exercise(lab, options, decision)["status"] == "stopped"
    assert calls == [13]
