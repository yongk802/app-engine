"""Verify the byte-accounting evidence from an isolated P04 provider run."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from summarize_http3_resource_policy import observation_path, read_jsonl

STREAM_LIMIT = 256 * 1024
ADAPTER_LIMIT = 16 * 1024**2
SECOND_NS = 10**9
SENDERS = ("browser_backhaul:engine", "managed_app:app")


def load_prefixed(path, name):
    return read_jsonl(path / f"{name}.jsonl")


def meter_windows(rows, left, right):
    """Exclude windows that straddle either end of a workload phase."""
    previous = {}
    result = {}
    for row in rows:
        provider = row["provider"]
        stamp = row["time_ns"]
        since = previous.get(provider, stamp)
        previous[provider] = stamp
        if since >= left and stamp <= right:
            add_gauges(result.setdefault(provider, {}), row["gauges"])
    return result


def add_gauges(result, gauges):
    for name, values in gauges.items():
        live = values["live_bytes"]
        peak = values["window_peak_bytes"]
        single = values["window_owner_peak_bytes"]
        if not 0 <= single <= peak or not 0 <= live <= peak or values["changes"] < 0:
            raise ValueError(f"inconsistent byte gauge: {name}")
        sample = result.setdefault(
            name,
            {
                "peak_all_owners_bytes": 0, "peak_single_owner_bytes": 0,
                "peak_export_live_bytes": 0, "changes": 0, "windows": 0,
            },
        )
        sample["peak_all_owners_bytes"] = max(sample["peak_all_owners_bytes"], peak)
        sample["peak_single_owner_bytes"] = max(sample["peak_single_owner_bytes"], single)
        sample["peak_export_live_bytes"] = max(sample["peak_export_live_bytes"], live)
        sample["changes"] += values["changes"]
        sample["windows"] += 1


def tcp_witness(rows):
    by_side = defaultdict(list)
    for row in rows:
        for side in SENDERS:
            if side in row.get("socket_memory", {}):
                by_side[side].append(row["socket_memory"][side])

    output = {}
    for side, observations in by_side.items():
        summary = output[side] = {}
        for field in ("transmit_queue_bytes", "transmit_unsent_bytes"):
            queue = [
                [sock[field] for sock in same_observation]
                for same_observation in observations
                if all(field in sock for sock in same_observation)
            ]
            if queue:
                summary[field] = {
                    "peak_single_socket_bytes": max(max(row) for row in queue),
                    "peak_one_hop_bytes": max(map(sum, queue)),
                    "samples": len(queue),
                    "samples_over_per_stream_limit": sum(max(row) > STREAM_LIMIT for row in queue),
                    "samples_over_aggregate_limit": sum(sum(row) > ADAPTER_LIMIT for row in queue),
                }
    return output


def last_live_bytes(rows):
    last = {row["provider"]: row["gauges"] for row in rows}
    return {
        provider: {name: field["live_bytes"] for name, field in gauges.items()}
        for provider, gauges in last.items()
    }


def trace_hashes(path, phases):
    names = {"engine-provider"}
    for phase in phases:
        names.update((phase, f"{phase}-resources", f"{phase}-provider"))
    artifacts = [path / "run.json", *(observation_path(path / f"{name}.jsonl") for name in sorted(names))]
    for phase in phases:
        joint = observation_path(path / f"{phase}-joint.jsonl")
        if joint.is_file():
            artifacts.append(joint)
    if (path / "queue-build.json").is_file():
        artifacts.append(path / "queue-build.json")
    heartbeat = observation_path(path / "observer-heartbeat.jsonl")
    if heartbeat.exists():
        artifacts.append(heartbeat)
    hashes = {}
    for artifact in artifacts:
        digest = hashlib.sha256()
        with artifact.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        hashes[artifact.name] = digest.hexdigest()
    return hashes


def phase_summary(path, run, phase, server):
    span = run["provider_phase_windows"][phase]
    start, stop = span["start_ns"], span["end_ns"]
    client = load_prefixed(path, f"{phase}-provider")
    diagnostics = [row for row in client if row["kind"] == "buffer"]
    result = {
        "client_provider": meter_windows(diagnostics, start, stop),
        "last_client_live_bytes": last_live_bytes(diagnostics),
        "server_provider": meter_windows(server, start, stop),
        "tcp_witness": tcp_witness(load_prefixed(path, f"{phase}-resources")),
    }
    dropped = [row for row in client if row["kind"] == "impairment"]
    if dropped:
        stats, = dropped
        counts = {}
        for direction in ("client_to_server", "server_to_client"):
            total, lost = stats[f"{direction}_datagrams"], stats[f"{direction}_drops"]
            if lost != total // stats["drop_every"] or stats["drop_every"] < 200:
                raise ValueError(f"inconsistent datagram accounting for {phase} {direction}")
            counts[direction] = {
                "datagrams": total,
                "injected_drops": lost,
                "injected_loss_percent": lost / total * 100 if total else None,
            }
        result["quic_impairment"] = counts
    if phase == "sustained":
        workload = run["workload"]
        measured_start = start + workload["warmup_s"] * SECOND_NS
        measured_stop = min(measured_start + workload["measure_s"] * SECOND_NS, stop)
        result["post_warmup_provider"] = {
            "server": meter_windows(server, measured_start, measured_stop),
            "client": meter_windows(diagnostics, measured_start, measured_stop),
        }
    else:
        result["probe_outcomes"] = load_prefixed(path, phase)
    return result


def end_to_end_witness(summaries):
    pressure = summaries["pressure-aggregate"]
    engine = pressure["server_provider"].get("asyncio_ssl", {})
    tls = engine.get("browser_tls_total", {}).get("peak_single_owner_bytes")
    strongest = {}
    for field in ("transmit_queue_bytes", "transmit_unsent_bytes"):
        candidates = {
            side: stats[field]["peak_one_hop_bytes"]
            for side, stats in pressure["tcp_witness"].items() if field in stats
        }
        if candidates:
            side = max(candidates, key=candidates.__getitem__)
            strongest[field] = {"side": side, "bytes": candidates[side]}
    return {
        "pressure_case": "pressure-aggregate",
        "browser_backhaul_tls_per_http1_exchange_peak_bytes": tls,
        "observed_tls_per_stream_limit_exceeded": tls > STREAM_LIMIT if tls is not None else None,
        "same_hop_peak": strongest,
        "observed_one_hop_unsent_limit_exceeded": (
            strongest["transmit_unsent_bytes"]["bytes"] > ADAPTER_LIMIT
            if "transmit_unsent_bytes" in strongest else None
        ),
    }


def reservation(resources):
    cost = resources["upload_chunk_bytes"] + resources["response_copy_chunk_bytes"]
    if "credits" in resources:
        credits = resources["credits"]
        cost += 2 * credits["private_window_bytes"] + credits["provider_headroom_bytes"]
        if cost != credits["exchange_reservation_bytes"]:
            raise ValueError("inconsistent exchange reservation")
    per_stream = resources["receive_window_per_stream_bytes"] + cost
    aggregate = (resources["connections"]["limit"] * resources["receive_window_per_connection_bytes"]
                 + resources["exchanges"]["limit"] * cost)
    return {
        "per_stream_bytes": per_stream,
        "aggregate_bytes": aggregate,
        "configured_reservation_within_limits": per_stream <= STREAM_LIMIT and aggregate <= ADAPTER_LIMIT,
    }


def summarize(path):
    run = json.loads((path / "run.json").read_text())
    if run["status"] != "collected":
        raise ValueError("the provider lab did not complete")
    providers = load_prefixed(path, "engine-provider")
    phases = tuple(
        phase for phase in ("pressure-h2", "pressure-h3", "pressure-aggregate", "pressure-duplex",
                            "pressure-inline", "pressure-pipe", "sustained", "pressure-saturation")
        if phase in run["provider_phase_windows"]
    )
    summaries = {phase: phase_summary(path, run, phase, providers) for phase in phases}
    return {
        "frozen_limits": {
            "stream_bytes": STREAM_LIMIT,
            "adapter_bytes": ADAPTER_LIMIT,
        },
        "edge_reservation": reservation(run["edge_resources"]),
        "phases": summaries,
        "end_to_end_witness": end_to_end_witness(summaries),
        "last_server_live_bytes": last_live_bytes(providers),
        "processes_remaining_after_stop": run["processes_remaining_after_stop"],
        "raw_file_sha256": trace_hashes(path, run["provider_phase_windows"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.path), sort_keys=True, indent=2))
