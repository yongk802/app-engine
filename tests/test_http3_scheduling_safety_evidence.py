"""Offline replay of the active cancellation and drain checks."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/mac-scheduling-safety"
PINS = (
    ("plan.json.gz", "da1ef33118a97fada253e73c6b28f2cf25de6629ec0edb034c6c09b592680e8f"),
    ("block-01.json.gz", "406251b7a0aac156bf1d3bb7a4a579a27ad76c85cfdbf4e6c7814a3d3eea5b17"),
    ("block-02.json.gz", "aa45d3be7e0d117c4c9f42bdf8b21d023ffe4c79d5a915f970e777b8ce9843af"),
    ("block-03.json.gz", "3b18846ac50663c66b3b3154f2b6c204fc95f578f75d017f6af92c9cbb5a54a8"),
    ("block-04.json.gz", "aacd4b45b4bf338392ef0284f7833a21bcae2aa348550d020f4bccd8b82797e8"),
    ("block-05.json.gz", "723fe20c3afe75a50c6db8f6e28fe4ab3508db4936570337e92ee47c033df86c"),
    ("block-06.json.gz", "375ddb9c0f5334d163a98eeaa52b3c1a71308f42824031cb44ef16225ea21db2"),
    ("summary.json.gz", "d76505b337a25668ba2d8db42e629a9fe475eafa4b64e0d5517e70b7f40230ee"),
)


@pytest.fixture
def safety(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_scheduling_safety
    return run_http3_scheduling_safety


def test_preserved_safety_replay(safety):
    assert {p.name for p in TRIAL.glob("*.json.gz")} == {n for n, _ in PINS}
    for file, digest in PINS:
        assert hashlib.sha256((TRIAL / file).read_bytes()).hexdigest() == digest
    plan = safety.ref.load(TRIAL / "plan.json.gz")
    assert plan["source"] == "b4f2c8a60612dc33366c33c4b6f86927310fcf28"
    summary = safety.ref.load(TRIAL / "summary.json.gz")
    assert safety.replay(TRIAL) == summary
    assert summary["within_bounds"] and summary["go_default"] is False and summary["release"] == "BLOCKED"
    assert sum(c["count"] for a in summary["cancel"].values() for c in a.values()) == 2400
    assert sum(len(a) for a in summary["drain_ns"].values()) == 12


@pytest.mark.parametrize("kind,n", [("cancel", 1), ("drain", 6)])
def test_no_safety_credit_for_missing_work_or_changed_controls(safety, kind, n):
    block = safety.ref.load(TRIAL / f"block-{n:02d}.json.gz")
    row = block["rows"][0]
    changes = [("delivery.parallelism.final", 3), ("delivery.counters.private_reads.hits", 1),
               ("delivery.workers.admitted", 1), ("resources.udp_rebound", 0), ("resources.runtime_active", 1)]
    if kind == "cancel":
        changes.extend([("client.connections", 1), ("client.observations", []), ("same_child_before_release", False),
                        ("all_work_ns", 10_000_000_001), ("client.reconnect_ns", 2_000_000_001)])
    else:
        changes.extend([("sha256", "0" * 64), ("events", 23), ("later_events_ns", []),
                        ("drain_ns", 5_000_000_001), ("resources.private_group", "X25519")])
    for path, value in changes:
        record = copy.deepcopy(row)
        target = record
        *parents, field = path.split(".")
        for key in parents:
            target = target[key]
        assert target[field] != value
        target[field] = value
        with pytest.raises((ValueError, safety.drain.CheckFailed)):
            safety.check_row(record, kind, record["name"], record["profile"])
