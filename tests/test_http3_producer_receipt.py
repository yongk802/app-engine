"""Reject missing, mixed, or contradictory evidence in the eager pressure report."""
import copy
import gzip
import importlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks/results/2026-12-26-http3-producer-queues"


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("summarize_http3_producer_queues")


def sample(mode):
    with gzip.open(RAW / "pre-one" / f"pressure-{mode}.jsonl.gz") as stream:
        record = json.load(stream)
    # Exercise the later readiness check against this smaller diagnostic
    # fixture without depending on a successful qualification run.
    record["filled"] = copy.deepcopy(record["first"])
    record["settle_ms"] = 350
    return record


def test_a_wait_alone_does_not_prove_all_receivers_were_full(proof):
    record = sample("inline")
    record["filled"]["slots"][4]["sent"] = 32767
    assert not proof.exchange_ok("inline", record, wide=False)
    record = sample("pipe")
    record["settle_ms"] = 349
    assert not proof.exchange_ok("pipe", record, wide=False)


def test_failed_wide_attempt_stays_incomplete_even_with_valid_tool_metadata(proof):
    result = proof.incomplete(RAW / "early-wide")
    assert result["role"] == "incomplete"
    assert result["short_windows"] == 6
    assert result["failure_stage"] == "stall"
    with pytest.raises(ValueError):
        proof.incomplete(RAW / "early-off")


def test_retained_pressure_cannot_spend_the_pipe_reservation_twice(proof):
    assert proof.headroom(81920, pipe=True) == {"required": 81920, "remaining": 81920, "within": True}
    assert not proof.headroom(81921, pipe=True)["within"]
    assert proof.headroom(81921, pipe=False)["within"]
    assert not proof.headroom(98305, pipe=False)["within"]


@pytest.mark.parametrize("mode", ["inline", "pipe"])
def test_all_eager_checks_require_two_distinct_lanes_and_full_recovery(proof, mode):
    row = sample(mode)
    assert proof.exchange_ok(mode, row, wide=False)
    assert not proof.exchange_ok(mode, row, wide=True)
    assert not proof.exchange_ok(mode, {**row, "stage": "resume"}, wide=False)
    for field in ("held", "extra_status", "resumed_digests", "recovered", "peer_ms"):
        assert not proof.exchange_ok(mode, {**row, field: {"h2": row[field]["h2"]}}, wide=False)
    for field in ("refused", "cancelled", "completed", "opened", "reaped", "active", "failed"):
        final = {**row["final"], field: row["final"][field]+1}
        assert not proof.exchange_ok(mode, {**row, "final": final}, wide=False)
    row["last"]["slots"][0]["sent"] += 1
    assert not proof.exchange_ok(mode, row, wide=False)


@pytest.mark.parametrize("field,invalid", [
    ("unprivileged", False), ("retained", 1), ("pipe", 0), ("capacity", 1 << 20), ("outstanding", 32769),
    ("rss", 0), ("limit", 0), ("vms", 256 << 20), ("waits", 0), ("forwarded", 1),
])
def test_no_credit_for_unmeasured_or_unbounded_workers(proof, field, invalid):
    row = sample("pipe")
    row["first"]["slots"][3][field] = invalid
    assert not proof.exchange_ok("pipe", row, wide=False)


def test_a_withheld_read_is_not_established_by_aggregate_alone(proof):
    row = sample("pipe")
    row["after_cancel"]["slots"].pop()
    assert not proof.exchange_ok("pipe", row, wide=False)
    row = sample("inline")
    row["first"]["retained_bytes"] = 0
    assert not proof.exchange_ok("inline", row, wide=False)
    row = sample("pipe")
    row["wide_receiver"] = True
    assert not proof.exchange_ok("pipe", row, wide=True)


def test_missing_build_or_wrong_digest_cannot_match(proof):
    run = json.loads((RAW / "pre-one/run.json").read_text())
    metadata = json.loads((RAW / "pre-one/queue-build.json").read_text())
    assert not proof.build_ok(run, metadata)
    for entry in metadata.values():
        entry.update({"vcs.revision": run["environment"]["declared_vm"]["LAB_REVISION"], "vcs.modified": "false"})
        del entry["recorded"]
    assert proof.build_ok(run, metadata)
    assert not proof.build_ok(run, {})
    metadata["edge"]["sha256"] = "0" * 64
    assert not proof.build_ok(run, metadata)


def test_meter_bounds_reject_missing_activity_and_false_drain(proof):
    peaks = {name: [32, 100] for name in proof.SEND_GAUGES}
    final = dict.fromkeys(peaks, 0)
    assert proof.queues_ok(peaks, final)
    for name in tuple(peaks):
        assert not proof.queues_ok(peaks, {**final, name: 1})
        assert not proof.queues_ok({**peaks, name: [0, 0]}, final)
        assert not proof.queues_ok({**peaks, name: [100, (16 << 20) + 1]}, final)
    assert not proof.queues_ok({**peaks, "stream_send_total": [262145, 262145]}, final)
    # A wire queue belongs to a connection, not one stream.
    assert proof.queues_ok({**peaks, "datagram_send_wire": [262145, 262145]}, final)
    del final["stream_write_pending"]
    assert not proof.queues_ok(peaks, final)


def test_missing_arms_do_not_receive_a_verdict(proof, tmp_path):
    with pytest.raises(ValueError):
        proof.compare(tmp_path)
    with pytest.raises(ValueError):
        proof.compare(tmp_path, fresh=True)


def test_quic_peak_after_last_full_window_is_still_charged(proof):
    times = {"start_ns": 100_000_000, "end_ns": 900_000_000}
    rows = [{"provider": "quic", "time_ns": i * 250_000_000,
             "gauges": {name: {"window_owner_peak_bytes": i * 22000}
                        for name, provider in proof.SEND_GAUGES.items() if provider == "quic"}}
            for i in range(5)]
    result = proof.coverage(rows, times, "quic")
    assert result["complete"] and result["max_gap_ns"] == 250_000_000
    assert result["overlap_retained_peak_bytes"] == 88000
    assert not proof.headroom(result["overlap_retained_peak_bytes"], pipe=True)["within"]
    for partial in (rows[1:], rows[:-1], rows[:1] + rows[3:], rows[:2] + rows[1:]):
        assert not proof.coverage(partial, times, "quic")["complete"]
    del rows[2]["gauges"]["stream_write_pending"]
    assert not proof.coverage(rows, times, "quic")["complete"]


def test_fresh_mode_keeps_all_five_comparison_requirements(proof, tmp_path, monkeypatch):
    for name in proof.RUNS:
        (tmp_path / name).mkdir()
    monkeypatch.setattr(proof, "read_run", lambda path: {"checks": {"active": path.name != "wide"}})
    monkeypatch.setattr(proof, "comparable", lambda runs: True)
    assert proof.compare(tmp_path, fresh=True)["bounded_experiment"] == "INCOMPLETE_OR_FAILED"
    with pytest.raises(ValueError):
        proof.compare(tmp_path)
    (tmp_path / "wide").rmdir()
    with pytest.raises(ValueError):
        proof.compare(tmp_path, fresh=True)
