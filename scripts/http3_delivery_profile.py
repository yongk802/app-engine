"""Offline descriptive views of verified H3 read pairs and mixed comparison runs.

The full scheduled short cohort remains authoritative. The session means below
are exploratory and must not replace any registered endpoint.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import fmean, median

from http3_read_study import load, replay
from http3_timing_audit import mixed_timing
from run_http3_mixed_diagnostic import profile, schedule, validate, verify_shape

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
MIXED = "8a64a1dae20ceb23fb378aa7c95199662b8b68273240b9cff6f90674b01f2a86"
READS = "efb291bcfba2e5d7d5558775319b95b7f5c7ee507d0477b8cb1d4ff9df6b269b"


def require(ok):
    if not ok:
        raise ValueError("inconsistent delivery measurements")


def phases(rows):
    def markers(item):
        first = item["ingress_ms_from_issue"]["app"]
        last = item["complete_ms"] - item["issued_ms"] - first
        parts = item["scheduler_delay_ms"], item["queue_ms"], first, last
        require(all(math.isfinite(t) and t >= 0 for t in parts))
        require(abs(sum(parts) - item["latency_ms"]) <= 1e-6)
        return (*parts, item["latency_ms"])

    names = ("schedule_to_enqueue_ms", "enqueue_to_issue_ms", "issue_to_app_ms", "app_to_complete_ms", "total_ms")
    columns = zip(*(markers(row) for row in rows), strict=True)
    return dict(zip(names, map(fmean, columns), strict=True))


def describe(data):
    mixed_timing(data)
    epochs = data["primary"]["epochs"]
    same, others, first_event, gaps, streams, uploads = [], [], [], [], [], []
    for epoch in epochs:
        upload = epoch["upload"]
        uploads.append(upload["response_complete_ms"] - upload["start_ms"])
        for stream in epoch["streams"]:
            times = stream["event_arrival_ms"]
            require(len(times) == 48 and stream["payload_verified"])
            first_event.append(times[0] - stream["start_ms"])
            gaps.append(max(b - a for a, b in zip(times, times[1:])))
            streams.append(stream["finish_ms"] - stream["start_ms"])
        for row in epoch["short_requests"]:
            group = same if row["session_index"] == upload["session_index"] else others
            group.append(row)
    require((len(same), len(others), len(first_event), len(uploads)) == (128, 384, 32, 8))
    require(all(math.isfinite(t) and t >= 0 for t in (*first_event, *gaps, *streams, *uploads)))
    return {
        "upload_session": phases(same),
        "other_sessions": phases(others),
        "median_first_event_ms": median(first_event),
        "median_largest_gap_ms": median(gaps),
        "median_stream_ms": median(streams),
        "median_upload_ms": median(uploads),
        "shorts_per_batch_second": 512_000 / data["primary"]["duration_ms"],
    }


def series(root, reads):
    label, pin = ("reads-pairs-", READS) if reads else ("mixed-mixed-", MIXED)
    report = (replay(root, pin, "pairs", prefix=label) if reads
              else load(root / (label + "summary.json"), pin))
    if not reads:
        plan = load(root / (label + "plan.json"), report["plan_sha256"])
        order = schedule("mixed")
        require(plan["profiles"] == [profile(s) for s, _ in order])
        require([(r["seed"], r["arm"]) for r in report["arms"]] == [(s, v) for s, names in order for v in names])
    require(report["status"] == "PASS" and report["release"] == "BLOCKED" and report["go_default"] is False)
    rows = []
    for i, r in enumerate(report["arms"], start=1):
        record = load(root / f"{label}arm-{i:02}.json.gz", r["sha256"], compressed=True)
        arm, seed, data = r.get("arm", "go_h3"), r["seed"], record["workload"]
        require(record["seed"] == seed and record["arm"] == arm and record["status"] == "PASS")
        require(record["released"] is True and record["teardown"] == {"shape": "absent", "app": "absent"})
        require(verify_shape(record["before"], arm, None, seed, False))
        require(verify_shape(record["after"], arm, None, seed, True))
        validate(arm, data, True)
        rows.append({"seed": seed, "path": r["variant"] if reads else arm, **describe(data)})
    return {"summary_sha256": pin, "runner": report["inputs"]["runner"] if reads else report["runner"],
            "arms": rows}


def summary():
    return {"schema": "app-engine.delivery-profile.v1", "release": "BLOCKED", "go_default": False,
            "mixed": series(RESULTS, False), "reads": series(RESULTS, True)}


if __name__ == "__main__":
    print(json.dumps(summary(), sort_keys=True, indent=2, allow_nan=False))
