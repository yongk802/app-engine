#!/usr/bin/env python3
"""Summarize the saved lab observations without excluding errors or refusals."""

import argparse
import gzip
import hashlib
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import http3_socket_memory

CAPACITY_MODES = ("capacity-h3", "capacity-h2", "capacity-mixed")


def observation_path(path):
    return path if path.exists() else path.with_suffix(path.suffix + ".gz")


def read_jsonl(path):
    path = observation_path(path)
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as source:
            return [json.loads(line) for line in source]
    with path.open() as source:
        return [json.loads(line) for line in source]


def quantiles(samples):
    samples = sorted(samples)
    count = len(samples)
    return {
        f"p{percentile:g}": round(samples[math.ceil(count * percentile / 100) - 1], 3)
        if count >= minimum
        else None
        for percentile, minimum in ((50, 1), (95, 200), (99, 1000), (99.9, 10000))
    }


def workload(records, start, end):
    observed = []
    for row in records:
        if "short_slot_wait_v1_ns" in row:
            raise ValueError("short slot wait diagnostics require a separate delivery analysis")
        if start <= row["start_s"] < end:
            observed.append(row)
    success = [row for row in observed if row["outcome"] == "ok"]
    first_events = [
        (row["first_event_s"] - row["start_s"]) * 1000
        for row in success
        if "first_event_s" in row
    ]
    output = {
        "offered": len(observed),
        "completed_ok": len(success),
        "outcomes": dict(Counter(row["outcome"] for row in observed)),
        "status": dict(Counter(row.get("status", 0) for row in observed)),
        "negotiated": [
            list(spec)
            for spec in sorted(
                {(row["protocol"], row["alpn"], row["group"]) for row in success}
            )
        ],
        "latency_ms": quantiles(
            [(row["end_s"] - row["start_s"]) * 1000 for row in success]
        ),
    }
    if first_events:
        output["first_event_ms"] = quantiles(first_events)
    traces = [row for row in observed if "connection_reused" in row]
    if traces:
        output["connection_trace_count"] = len(traces)
        output["observed_local_ports"] = len(
            {
                row["connection_local_port"]
                for row in traces
                if "connection_local_port" in row
            }
        )
        output["new_connection_traces"] = sum(
            not row["connection_reused"] for row in traces
        )
    return output


def concurrency(records, start, end):
    # Count only confirmed, live response streams from the first event to completion.
    edges = [(start, 0), (end, 0)]
    for row in records:
        first, last = row.get("first_event_s"), row["end_s"]
        if first is not None and first < end and last > start:
            edges += [(max(start, first), 1), (min(end, last), -1)]
    occupancy = Counter()
    active, previous = 0, start
    for instant, step in sorted(edges):
        occupancy[active] += instant - previous
        active += step
        previous = instant
    peak = max(
        (count for count, seconds in occupancy.items() if seconds > 0), default=0
    )
    return {
        "peak": peak,
        "mean": round(
            sum(n * seconds for n, seconds in occupancy.items()) / (end - start), 3
        ),
        "seconds_by_live_sse_count": {
            n: round(seconds, 3)
            for n, seconds in sorted(occupancy.items())
            if seconds > 0
        },
    }


def resources(samples, start, end, ticks):
    first = [sample for sample in samples if start <= sample["elapsed_s"] < start + 300]
    last = [sample for sample in samples if end - 300 <= sample["elapsed_s"] < end]
    measured = [sample for sample in samples if start <= sample["elapsed_s"] < end]
    if start != 300 or end - start != 1800 or not first or not last:
        return {"status": "insufficient_duration", "sample_count": len(measured)}

    def counter(sample, role, field):
        processes = (
            sample["roles"][role]
            if role != "sum"
            else [process for group in sample["roles"].values() for process in group]
        )
        values = [process[field] for process in processes]
        return sum(values) if None not in values else None

    result = {
        "first_samples": len(first),
        "last_samples": len(last),
        "measure_samples": len(measured),
        "largest_sample_gap_s": max(
            (
                second["elapsed_s"] - first["elapsed_s"]
                for first, second in pairwise(measured)
            ),
            default=None,
        ),
    }
    result["roles"] = {}
    for role in (*measured[0]["roles"], "sum"):
        initial = median(counter(sample, role, "rss_bytes") for sample in first)
        final = median(counter(sample, role, "rss_bytes") for sample in last)
        threshold = max(10 * 1024**2, initial * 0.05)
        sensitivity = {}
        for shift in (-5, 5):
            shifted_first = [
                sample
                for sample in samples
                if start + shift <= sample["elapsed_s"] < start + 300 + shift
            ]
            shifted_last = [
                sample
                for sample in samples
                if end - 300 + shift <= sample["elapsed_s"] < end + shift
            ]
            if shifted_first and shifted_last:
                shifted_initial = median(
                    counter(sample, role, "rss_bytes") for sample in shifted_first
                )
                shifted_final = median(
                    counter(sample, role, "rss_bytes") for sample in shifted_last
                )
                sensitivity[str(shift)] = {
                    "growth_bytes": shifted_final - shifted_initial,
                    "rss_gate_pass": shifted_final - shifted_initial
                    <= max(10 * 1024**2, shifted_initial * 0.05),
                }
        result["roles"][role] = {
            "window_shift_sensitivity": sensitivity,
            "initial_median_rss_bytes": initial,
            "final_median_rss_bytes": final,
            "growth_bytes": final - initial,
            "allowed_growth_bytes": threshold,
            "rss_gate_pass": final - initial <= threshold,
            "peak_rss_bytes": max(
                counter(sample, role, "rss_bytes") for sample in measured
            ),
            "peak_socket_fds": max(
                (
                    value
                    for sample in measured
                    if (value := counter(sample, role, "socket_fds")) is not None
                ),
                default=None,
            ),
            "peak_fds": max(counter(sample, role, "fds") for sample in measured),
            "peak_threads": max(
                counter(sample, role, "threads") for sample in measured
            ),
            "cpu_seconds_between_samples": (
                counter(measured[-1], role, "cpu_ticks")
                - counter(measured[0], role, "cpu_ticks")
            )
            / ticks,
            "cpu_window_seconds": round(
                measured[-1]["elapsed_s"] - measured[0]["elapsed_s"], 3
            ),
            "final_drain_socket_fds": counter(samples[-1], role, "socket_fds"),
        }
    return result


def capacity(records, mode):
    holds = [
        row
        for row in records
        if row["op"] == "capacity_hold" and row["outcome"] == "ok"
    ]

    def observation(row):
        start, end = row["start_s"], row["end_s"]
        return {
            "response_status": row.get("status"),
            "outcome": row["outcome"],
            "refusal_code": row.get("refusal_code"),
            "confirmed_holds_at_start": sum(
                hold["first_event_s"] <= start < hold["end_s"] for hold in holds
            ),
            "confirmed_holds_at_end": sum(
                hold["first_event_s"] <= end < hold["end_s"] for hold in holds
            ),
            "protocol": row.get("protocol"),
            "observed_local_port": row.get("connection_local_port"),
            "latency_ms": round((end - start) * 1000, 3),
        }

    extras = [observation(row) for row in records if row["op"] == "capacity_extra"]
    other = next(
        (observation(row) for row in records if row["op"] == "capacity_other"), None
    )
    recovery = next(
        (observation(row) for row in records if row["op"] == "capacity_recovery"), None
    )
    held_protocols = dict(Counter(hold["protocol"] for hold in holds))
    expected = {
        "capacity-h2": {2: 16},
        "capacity-h3": {3: 16},
        "capacity-mixed": {2: 8, 3: 8},
    }[mode]
    expected_other_protocol = 2 if mode == "capacity-h2" else 3

    def during_holds(probe):
        return (
            probe["confirmed_holds_at_start"] == probe["confirmed_holds_at_end"] == 16
        )

    if any(probe["outcome"] == "ok" and during_holds(probe) for probe in extras):
        verdict = "FAIL: a 17th request completed during all 16 holds"
    elif (
        held_protocols == expected
        and len(extras) == len(expected)
        and {probe["protocol"] for probe in extras} == expected.keys()
        and all(
            probe["response_status"] == 429
            and probe["outcome"] == "refused"
            and probe["refusal_code"] == "identity_concurrency_limit"
            and during_holds(probe)
            for probe in extras
        )
        and other is not None
        and other["outcome"] == "ok"
        and other["protocol"] == expected_other_protocol
        and during_holds(other)
        and recovery is not None
        and recovery["outcome"] == "ok"
        and recovery["confirmed_holds_at_start"] == 0
    ):
        verdict = "PASS"
    else:
        verdict = (
            "INCOMPLETE: required hold, refusal, fairness or recovery evidence missing"
        )
    return {
        "completions": len(holds),
        "hold_protocols": held_protocols,
        "hold_local_ports": sorted(
            {
                row["connection_local_port"]
                for row in holds
                if "connection_local_port" in row
            }
        ),
        "same_identity": extras,
        "other_identity": other,
        "recovery": recovery,
        "verdict": verdict,
    }


def summarize(path):
    result = json.loads((path / "run.json").read_text())
    start = result["workload"]["warmup_s"]
    end = start + result["workload"]["measure_s"]
    sustained = (
        read_jsonl(path / "sustained.jsonl")
        if observation_path(path / "sustained.jsonl").exists()
        else []
    )
    result["sustained"] = {}
    for lane in result["workload"]["lanes"]:
        records = [row for row in sustained if row["lane"] == lane]
        result["sustained"][lane] = {
            op: workload([row for row in records if row["op"] == op], start, end)
            for op in ("sse", "short", "upload")
        }
        result["sustained"][lane]["warmup_outcomes"] = dict(
            Counter(row["outcome"] for row in records if row["start_s"] < start)
        )
        result["sustained"][lane]["all_run_outcomes"] = dict(
            Counter(row["outcome"] for row in records)
        )
        result["sustained"][lane]["measure_unexpected_outcomes"] = sum(
            start <= row["start_s"] < end and row["outcome"] != "ok" for row in records
        )
        result["sustained"][lane]["observed_sse"] = concurrency(
            [row for row in records if row["op"] == "sse"], start, end
        )
    modes = [
        mode
        for mode in CAPACITY_MODES
        if observation_path(path / f"{mode}.jsonl").exists()
    ]
    result["capacity"] = {
        mode: capacity(read_jsonl(path / f"{mode}.jsonl"), mode) for mode in modes
    }
    if sustained:
        samples = read_jsonl(path / "sustained-resources.jsonl")
        result["resources"] = resources(
            samples, start, end, result["environment"]["clock_ticks_per_second"]
        )
        socket_memory = http3_socket_memory.summarize(
            sample for sample in samples if start <= sample["elapsed_s"] < end
        )
        if socket_memory:
            result["sustained_socket_memory"] = socket_memory
        modes = ["sustained", *modes]
    pressure_modes = [
        mode
        for mode in ("pressure-h2", "pressure-h3")
        if observation_path(path / f"{mode}.jsonl").exists()
    ]
    if pressure_modes:
        result["pressure"] = {}
        for mode in pressure_modes:
            records = read_jsonl(path / f"{mode}.jsonl")
            samples = read_jsonl(path / f"{mode}-resources.jsonl")
            peaks = {}
            for role in samples[0]["roles"]:
                peaks[role] = {
                    key: max(
                        (
                            row["roles"][role][0][key]
                            for row in samples
                            if row["roles"][role][0].get(key) is not None
                        ),
                        default=None,
                    )
                    for key in ("tcp_tx_queue_bytes", "tcp_rx_queue_bytes")
                }
            result["pressure"][mode] = {
                "observations": records,
                "tcp_queue_peak_by_role": peaks,
            }
            socket_memory = http3_socket_memory.summarize(samples)
            if socket_memory:
                result["pressure"][mode]["socket_memory"] = socket_memory
        modes.extend(pressure_modes)
    observations = tuple(
        f"{mode}{suffix}.jsonl" for mode in modes for suffix in ("", "-resources")
    )
    heartbeat_name = "observer-heartbeat.jsonl"
    if observation_path(path / heartbeat_name).exists():
        observations = (*observations, heartbeat_name)
        heartbeat = read_jsonl(path / heartbeat_name)
        result["observer_heartbeat"] = {
            "samples": len(heartbeat),
            "largest_gap_s": max(
                (
                    second["monotonic_s"] - first["monotonic_s"]
                    for first, second in pairwise(heartbeat)
                ),
                default=None,
            ),
            "throttled_cpu_seconds": (
                heartbeat[-1]["throttled_us"] - heartbeat[0]["throttled_us"]
            )
            / 1e6,
        }
    result["raw_file_sha256"] = {}
    for name in observations:
        artifact = observation_path(path / name)
        digest = hashlib.sha256()
        with artifact.open("rb") as source:
            for data in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(data)
        result["raw_file_sha256"][artifact.name] = digest.hexdigest()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.path), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
