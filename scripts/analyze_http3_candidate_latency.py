"""Attribute the observed mixed-workload tail within each recorded lab block."""

from __future__ import annotations

import argparse
import gzip
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path


def observed_rank(values: list[float], fraction: float) -> float | None:
    """Describe a finite sample, including slices below the qualification cutoff."""
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def short_summary(requests: list[dict]) -> dict:
    successful = [row for row in requests if row["error"] is None]
    latency = [row["latency_ms"] for row in successful]
    return {
        "completed": len(successful),
        "failed_or_not_issued": len(requests) - len(successful),
        "p50_end_to_end_ms": observed_rank(latency, 0.5),
        "observed_p95_end_to_end_ms": observed_rank(latency, 0.95),
        "observed_p95_scheduler_delay_ms": observed_rank([row["scheduler_delay_ms"] for row in successful], 0.95),
        "observed_p95_wait_for_short_slot_ms": observed_rank([row["queue_ms"] for row in successful], 0.95),
        "observed_p95_libcurl_queue_ms": observed_rank(
            [row["curl"]["queue_ms"] for row in successful if "curl" in row], 0.95,
        ),
        "observed_p95_after_client_issue_ms": observed_rank(
            [row["complete_ms"] - row["issued_ms"] for row in successful], 0.95,
        ),
    }


def netem_deltas(workload_counters: dict) -> dict:
    deltas = {}
    for side in ("client", "server"):
        before, after = (
            next((row for row in workload_counters.get(phase, {}).get(side, []) if row["kind"] == "netem"), {})
            for phase in ("before", "after")
        )
        if before and after:
            deltas[side] = {key: after[key] - before[key] for key in ("packets", "drops")}
    return deltas


def analyze(receipt: dict) -> dict:
    lab = receipt.get("lab") or {}
    workload = (lab.get("workload") or {}).get("client_receipt") or {}
    report = {
        "arm": workload.get("arm"),
        "status": lab.get("status"),
        "seed": lab.get("seed"),
        "netem_counter_deltas_for_full_workload": netem_deltas(lab.get("workload_counters", {})),
        "primary_connections": workload.get("primary_connections"),
    }
    if not (primary := workload.get("primary")):
        return report

    epochs = []
    all_requests = []
    for epoch in primary["epochs"]:
        upload = epoch["upload"]
        chunk_ticks = upload["chunk_send_ms"]
        requests = [row | {"epoch": epoch["epoch_index"], "shares_upload_session": (
            row["session_index"] == upload["session_index"]
        )} for row in epoch["short_requests"]]
        all_requests.extend(requests)
        epochs.append({
            "epoch": epoch["epoch_index"],
            "upload_session_index": upload["session_index"],
            "valid": epoch["valid"],
            "shorts": short_summary(requests),
            "upload_generator_largest_chunk_gap_ms": max((b - a for a, b in pairwise(chunk_ticks)), default=None),
            "upload_first_generator_chunk_to_response_ms": (
                upload["response_complete_ms"] - chunk_ticks[0] if chunk_ticks else None
            ),
            "sse_largest_arrival_gap_ms": max(
                (b - a for stream in epoch["streams"] for a, b in pairwise(stream["event_arrival_ms"])),
                default=None,
            ),
        })

    successes = sorted((row for row in all_requests if row["error"] is None), key=lambda row: -row["latency_ms"])
    tail = successes[:math.ceil(len(successes) * 0.05)]
    return report | {
        "primary_valid": primary["valid"],
        "upload_lane": primary.get("upload_lane", "session_pool"),
        "all_shorts": short_summary(all_requests),
        "uploading_session_shorts": short_summary([row for row in all_requests if row["shares_upload_session"]]),
        "other_session_shorts": short_summary([row for row in all_requests if not row["shares_upload_session"]]),
        "slowest_five_percent": {
            "count": len(tail),
            "count_sharing_upload_session": sum(row["shares_upload_session"] for row in tail),
            "counts_by_epoch": dict(Counter(row["epoch"] for row in tail)),
        },
        "epochs": epochs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path, nargs="+", help="gzip JSON receipts from the network lab runner")
    args = parser.parse_args()
    reports = []
    for path in args.receipts:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            reports.append(analyze(json.load(stream)))
    print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
