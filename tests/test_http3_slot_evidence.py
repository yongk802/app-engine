"""Check each scheduled short offer and keep diagnostic credit separate."""
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
SOURCE = "9589f65c40949a3ed2d305f96f1dba2dc4c067bd"
STEP = 100_000_000
SHA = {
    "slot-control-9589f65.json": "a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098",
    "slot-wait-9589f65.json": "8ec47ea362c776ad093fc37cea2864d42c04888aafc008edaa3b02a4f0449783",
    "slot-smoke-control-1-summary.json.gz": "f408b8046607d5f68cffefeb836dcc9855a52819d363377d43473889ba97868a",
    "slot-smoke-wait-1-summary.json.gz": "3a34ee2600f91f70aeb465b6da0ae3698b0e1959c3c1b921c3020eb0ce8fe89b",
}


def saved(name):
    raw = (RESULTS / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SHA[name]
    return json.loads(gzip.decompress(raw) if name.endswith(".gz") else raw)


def check_times(saved_stats, values):
    samples = sorted(v / 1_000_000 for v in values)
    count = len(samples)
    assert saved_stats["n"] == count
    assert saved_stats["max"] == (round(samples[-1], 3) if count else None)
    # Recompute nearest ranks as integer fractions independently of the collector.
    for key, fraction, minimum in (("p50", 500, 1), ("p95", 950, 200),
                                  ("p99", 990, 1000), ("p99.9", 999, 10000)):
        index = (count * fraction - 1) // 1000
        assert saved_stats[key] == (round(samples[index], 3) if count >= minimum else None)


def check_active(rows):
    # The true release follows end. Control acquisition precedes start.
    # This reconstructs the visible minimum, not all semaphore ownership.
    active = []
    for row in rows:
        wake = row["wake"]
        active = [(a, b) for a, b in active if b > wake]
        visible = sum(a <= wake for a, _ in active)
        assert visible == row["visible_at_wake"] <= 6
        if row["start"] is not None:
            active.append((row["admission"] or row["start"], row["end"]))


def check_shorts(group, rows):
    assert len(rows) == group["offered"]
    assert Counter(r["outcome"] for r in rows) == group["outcomes"]
    assert sum(r["outcome"] == "ok" for r in rows) == group["delivered"]
    assert sum(r["send"] is not None for r in rows) == group["attempted"]
    assert sum(r["wake"] - r["due"] >= STEP for r in rows) == group["wake_late"]
    assert sum((r["send"] or 0) - r["due"] >= STEP for r in rows) == group["attempt_late"]
    full = [r for r in rows if r["wait"] is not None]
    assert sum(r["wait"] < r["due"] + STEP for r in full) == group["waited"]
    assert sum(r["admission"] is None for r in full) == group["expired_waits"]
    assert sum(r["send"] is not None for r in full) == group["attempted_on_wait"]
    assert sum(r["outcome"] == "ok" for r in full) == group["delivered_on_wait"]
    assert sum(r["admission"] is not None for r in full) == group["admitted_on_wait"]
    assert Counter(str(r["visible_at_wake"]) for r in rows) == group["visible_at_wake"]
    assert max(r["visible_at_wake"] for r in rows) == group["peak_visible_slots"]
    good = [r for r in rows if r["outcome"] == "ok"]
    assert sum(r["elapsed_ns"] >= STEP for r in good) == group["completed_after_period"]
    check_times(group["worker_ms"], (r["end"] - r["start"] for r in good))
    check_times(group["due_to_end_ms"], (r["end"] - r["due"] for r in good))
    check_times(group["wake_lag_ms"], (r["wake"] - r["due"] for r in rows))
    check_times(group["full_to_admission_ms"],
                (r["admission"] - r["wait"] for r in full if r["admission"] is not None))
    for row in rows:
        if row["outcome"] == "ok":
            assert row["wake"] <= row["start"] <= row["send"] <= row["receive"] <= row["body"] <= row["end"]
            assert row["elapsed_ns"] == row["end"] - row["due"]
        if row["wait"] is not None:
            assert row["wake"] <= row["wait"]
            if row["admission"] is not None:
                assert row["wait"] <= row["admission"] <= row["start"]


def replay(arm, smoke):
    builds = {name: saved(f"slot-{name}-9589f65.json") for name in ("control", "wait")}
    assert builds["control"]["edge"] == builds["wait"]["edge"]
    assert builds["control"]["resource-client"]["sha256"] != builds["wait"]["resource-client"]["sha256"]
    phase = "smoke" if smoke else "sustained"
    result = saved(f"slot-{phase}-{arm}-1-summary.json.gz")
    assert result["arm"] == arm and result["smoke"] is smoke and result["status"] == "ANALYZED"
    assert result["revision"] == SOURCE and result["diagnostic_only"] is True
    assert result["go_default"] is False and result["release"] == "BLOCKED"
    assert result["managed_p04"] == "INELIGIBLE" and result["capacity"] and result["cleanup"]
    for tool, key in (("edge", "edge_sha256"), ("resource-client", "client_sha256")):
        observed = builds[arm][tool]
        assert observed["vcs.revision"] == SOURCE and observed["version"] == "go1.27.5"
        assert observed["sha256"] == result[key]
    assert result["placement"]["masks"] == {
        "engine": 8, "edge": 2, "app": 4, "client": 16, "sampler": 1, "heartbeat": 1, "nginx": 1,
    }
    assert result["placement"]["audits"] > 0
    assert set(result["loss"]) == {"client_to_server", "server_to_client"}
    for loss in result["loss"].values():
        assert 0 < loss["drops"] == loss["datagrams"] // 200
    queues = result["queues"]
    assert queues["events"] and 0 < queues["fixed_scans"] <= queues["fixed_ticks"]
    warm, seconds = (2, 20) if smoke else (300, 1200)
    assert (result["warmup_s"], result["measure_s"]) == (warm, seconds)
    assert set(result["lanes"]) == {"h2", "h3"}
    for lane in result["lanes"].values():
        assert lane["sse"]["peak"] == 8 and set(lane["sse"]["all_outcomes"]) == {"ok"}
        rows = [dict(zip(result["short_fields"], r, strict=True)) for r in lane["short_rows"]]
        assert len(rows) == (warm + seconds) * 10
        for index, row in enumerate(rows, 1):
            assert row["due"] == result["epoch_ns"] + index * STEP
            if arm == "wait" and row["send"] is not None:
                assert row["admission"] <= row["start"] <= row["send"] < row["due"] + STEP
            if arm == "control":
                assert row["admission"] is row["wait"] is None
        # The predeclared cohort is left-inclusive and right-exclusive by due time.
        check_active(rows)
        check_shorts(lane["all"], rows)
        check_shorts(lane["measured"], rows[warm * 10 - 1:-1])
        assert lane["measured"]["offered"] == seconds * 10
        assert lane["upload"]["offered"] == lane["upload"]["delivered"] == seconds // 5
        assert (lane["upload"]["latency_ms"]["p95"] is None) == smoke
    return result


@pytest.mark.parametrize("arm,count", [("control", 729), ("wait", 733)])
def test_slot_smoke_no_observed_contention(arm, count):
    report = replay(arm, True)
    assert report["outcomes"]["measured_ok"] == report["outcomes"]["measured_offered"] == count
    for lane in report["lanes"].values():
        assert lane["all"]["observed_full"] == 0 and not lane["misses"]
        assert lane["measured"]["delivered"] == 200
