"""Replay the isolated eager producer and provider observations, never a full P04 pass."""
import argparse
import itertools
import json
import re
from pathlib import Path

import http3_pressure_compiler as upgraded
import summarize_http3_backpressure as control
import summarize_http3_live_buffers as buffers

SLICE = 16 << 10
BODY = 3 << 20
WORKER_LIMIT = 64 << 20
ARMS = ("inline", "pipe")
RUNS = {"one": "inline-first", "two": "pipe-first", "three": "inline-first",
        "wide": "inline-first", "off": None}
DIAGNOSTIC = {"pilot", "pre-one", "pre-two", "pre-three", "pre-off",
              "early-one", "early-two", "early-three", "early-off", "early-wide"}
BASE_HELPERS = {"credited_app.py", "http3_backpressure.py"}
SEND_GAUGES = {
    "h2_data_handler": "tls", "h2_data_scheduled": "tls", "h3_small_response": "quic",
    "stream_write_pending": "quic", "stream_next_frame": "quic", "stream_send_total": "quic",
    "stream_send_retained": "quic",
    "stream_retransmit": "quic", "stream_sent_awaiting_ack_or_loss": "quic",
    "datagram_send_wire": "quic",
}
RECEIVER = {"stream_bytes": 1 << 20, "connection_bytes": 8 << 20}


def slot_ok(mode, slot, wide):
    minimum_sent = RECEIVER["stream_bytes"] if wide else 32 << 10
    if not (minimum_sent <= slot["sent"] < BODY and 0 < slot["outstanding"] <= 2 * SLICE and slot["waits"] > 0):
        return False
    if mode == "inline":
        return (slot["retained"] == BODY and slot["forwarded"] == slot["pipe"] == slot["capacity"] == 0
                and slot["limit"] == slot["vms"] == slot["rss"] == 0)
    return (
        mode == "pipe" and slot["pipe"] == slot["capacity"] == SLICE
        and slot["retained"] == 0 and slot["forwarded"] == slot["sent"]
        and slot["unprivileged"] is True and 0 < slot["rss"] <= slot["vms"] <= slot["limit"] == WORKER_LIMIT
    )


def valid_state(mode, row, active, wide):
    slots = row["slots"]
    return (
        row["active"] == len(slots) == active and row["failed"] == 0
        and row["pipe_bytes"] == sum(slot["pipe"] for slot in slots)
        and row["retained_bytes"] == sum(slot["retained"] for slot in slots)
        and all(slot_ok(mode, slot, wide) for slot in slots)
    )


def transitions_ok(mode, sample, wide):
    start = sample["before"]
    if start["opened"] != start["reaped"]:
        return False
    phases = (
        ("before", 0, 0, 0, 0, 0, 0), ("filled", 8, 0, 0, 0, 8, 0), ("first", 8, 0, 0, 0, 8, 0),
        ("last", 8, 2, 0, 0, 8, 0), ("after_cancel", 4, 2, 4, 0, 8, 4),
        ("final", 0, 2, 4, 6, 10, 10),
    )
    for phase, active, refused, cancelled, completed, opened, reaped in phases:
        row = sample[phase]
        if not valid_state(mode, row, active, wide):
            return False
        expected = {"refused": refused, "cancelled": cancelled, "completed": completed,
                    "opened": opened if mode == "pipe" else 0, "reaped": reaped if mode == "pipe" else 0}
        if any(row[key] - start[key] != value for key, value in expected.items()):
            return False
    return True


def exchange_ok(mode, sample, *, wide):
    return (
        sample["mode"] == mode and sample["stage"] == "ok" and sample.get("wide_receiver", False) is wide
        and sample["held"] == {"h2": 4, "h3": 4} and sample["extra_status"] == {"h2": 503, "h3": 503}
        and sample["resumed_digests"] == {"h2": 2, "h3": 2}
        and sample["recovered"] == {"h2": True, "h3": True}
        and sample.get("settle_ms", 0) >= 350
        and set(sample["peer_ms"]) == {"h2", "h3"} and sample["paused_ms"] >= 750
        and all(0 < value < sample["paused_ms"] for value in sample["peer_ms"].values())
        and 0 < sample["cancel_batch_ms"] <= 25000
        and transitions_ok(mode, sample, wide)
        and all(first[key] == last[key] for first, last in zip(
            sample["first"]["slots"], sample["last"]["slots"], strict=True
        ) for key in ("sent", "outstanding", "waits", "forwarded"))
    )


def build_ok(run, metadata):
    revision = run["environment"]["declared_vm"]["LAB_REVISION"]
    if revision == upgraded.REVISION:
        return upgraded.matches(run, metadata)
    if not re.fullmatch(r"[a-f0-9]{40}", revision) or set(metadata) != {"edge", "resource-client"}:
        return False
    for binary, digest in (("edge", "edge_sha256"), ("resource-client", "client_sha256")):
        entry = metadata[binary]
        if not re.fullmatch(r"[a-f0-9]{64}", run[digest]) or entry != {
            "version": "go1.27.2", "vcs": "git", "vcs.revision": revision, "vcs.modified": "false",
            "GOARCH": "arm64", "GOOS": "linux", "CGO_ENABLED": "0", "sha256": run[digest],
        }:
            return False
    return True


def queues_ok(peaks, final):
    for gauge in SEND_GAUGES:
        if gauge not in peaks or final.get(gauge) != 0:
            return False
        single, total = peaks[gauge]
        if not 0 < single <= total <= buffers.ADAPTER_LIMIT:
            return False
        if gauge != "datagram_send_wire" and single > buffers.STREAM_LIMIT:
            return False
    return True


def headroom(retained, *, pipe):
    # Compare a single disjoint subset to the remaining provider allowance.
    # This necessary condition cannot establish a joint provider bound.
    left = (96 << 10) - (SLICE if pipe else 0)
    return {"required": retained, "remaining": left, "within": 0 < retained <= left}


def coverage(server, times, provider):
    """Bracket both boundaries, including high water marks from partial windows."""
    left, right = times["start_ns"], times["end_ns"]
    rows = [row for row in server if row["provider"] == provider]
    start = max((i for i, row in enumerate(rows) if row["time_ns"] <= left), default=None)
    end = next((i for i, row in enumerate(rows) if row["time_ns"] >= right), None)
    if start is None or end is None or start >= end:
        return {"complete": False}
    intervals = rows[start + 1:end + 1]
    gaps = [b["time_ns"] - a["time_ns"] for a, b in itertools.pairwise(rows[start:end + 1])]
    required = {name for name, owner in SEND_GAUGES.items() if provider == owner}
    # Go exports every 250 ms. Reject absent gauges and gaps over two periods.
    result = {
        "complete": 0 < min(gaps) <= max(gaps) <= 500_000_000
        and all(required <= row["gauges"].keys() for row in intervals),
        "max_gap_ns": max(gaps), "overlapping_windows": len(intervals),
    }
    if provider == "quic" and result["complete"]:
        result["overlap_retained_peak_bytes"] = max(
            row["gauges"]["stream_send_retained"]["window_owner_peak_bytes"] for row in intervals
        )
    return result


def send_evidence(path, run, phase):
    # The occupancy gauges can refer to the same body. Only the atomic
    # stream_send_total represents simultaneous combined STREAM payload.
    times = run["provider_phase_windows"][phase]
    server = buffers.load_prefixed(path, "engine-provider")
    phase_data = buffers.meter_windows(server, times["start_ns"], times["end_ns"])
    series = {
        gauge: phase_data.get(provider, {}).get(gauge, {})
        for gauge, provider in SEND_GAUGES.items()
    }
    required = set(SEND_GAUGES) - {"h3_small_response", "stream_retransmit"}
    observed = all(series[name].get("windows", 0) >= 2 and series[name]["changes"] > 0
                   and series[name]["peak_single_owner_bytes"] > 0 for name in required)
    outer = {key: coverage(server, times, key) for key in ("tls", "quic")}
    observed = observed and all(item["complete"] for item in outer.values())
    charged = outer["quic"].get("overlap_retained_peak_bytes", 0)
    budget = headroom(charged, pipe=phase == "pressure-pipe")
    app = [r["roles"]["app"][0] for r in buffers.load_prefixed(path, phase+"-resources")]
    return {"observed": observed, "server": series, "export_coverage": outer,
            "retained_stream_vs_headroom": budget,
            "engine_tls": phase_data.get("asyncio_ssl", {}).get("browser_tls_total", {}),
            "app_rss_bytes": {"first": app[0]["rss_bytes"], "peak": max(r["rss_bytes"] for r in app),
                              "last": app[-1]["rss_bytes"]}}


def snapshots(arm):
    paused = [arm["first"], arm["last"]]
    slots = [s for row in paused for s in row["slots"]]
    return {
        "paused_ms": arm["paused_ms"], "independent_request_ms": arm["peer_ms"],
        "batch_cancel_observed_ms": arm["cancel_batch_ms"],
        "retained_body_bytes": max(r["retained_bytes"] for r in paused),
        "pipe_bytes": max(r["pipe_bytes"] for r in paused),
        "largest_worker_rss_bytes": max(s["rss"] for s in slots),
        "summed_worker_rss_bytes": max(sum(s["rss"] for s in r["slots"]) for r in paused),
        "largest_worker_virtual_bytes": max(s["vms"] for s in slots),
        "sent_before_stall_bytes": [min(s["sent"] for s in slots), max(s["sent"] for s in slots)],
        "peak_outstanding_private_bytes_at_pause": max(s["outstanding"] for s in slots),
    }


def terminal_ok(run, ordered):
    start = ordered[0]["before"]
    final = ordered[1]["final"]
    exit_state = run["queue_exit"]
    return (
        all(start[key] == 0 for key in ("opened", "reaped", "completed", "cancelled", "refused"))
        and ordered[0]["final"] == ordered[1]["before"]
        and all(exit_state.get(key) == value for key, value in final.items())
        and exit_state["peak_active"] == 8 and exit_state["peak_retained"] == 8 * BODY
        and 0 < exit_state["largest_slice"] <= SLICE
    )


def pair_checks(path, run, result, order, wide):
    expected = ARMS if order == "inline-first" else ARMS[::-1]
    phases = run["provider_phase_windows"]
    checks = {
        "order": run.get("queue_order") == order
        and phases[f"pressure-{expected[0]}"]["end_ns"] <= phases[f"pressure-{expected[1]}"]["start_ns"],
        "receiver": run.get("queue_receiver") == (RECEIVER if wide else None),
    }
    arms = {}
    ordered = []
    for mode in expected:
        phase = "pressure-" + mode
        sample, = result["probes"][phase]
        ordered.append(sample)
        readings = send_evidence(path, run, phase)
        checks[mode] = exchange_ok(mode, sample, wide=wide)
        checks[mode+"_providers"] = readings["observed"]
        checks[mode+"_retained_fits_alone"] = readings["retained_stream_vs_headroom"]["within"]
        checks[mode+"_loss"] = control.loss_ok(result["loss"][phase], sustained=True)
        arms[mode] = {**snapshots(sample), **readings}
    checks["terminal_accounting"] = terminal_ok(run, ordered)
    return arms, checks


def queue_disabled(run):
    return (
        all(k not in run for k in ("queue_receiver", "queue_exit", "queue_order"))
        and all("pressure-" + mode not in run["provider_phase_windows"] for mode in ARMS)
        and set(run["credit_fixture_sha256"]) == BASE_HELPERS
    )


def incomplete(path):
    run = json.loads((path / "run.json").read_text())
    if run["status"] != "incomplete":
        raise ValueError("expected an interrupted wide attempt")
    record, = buffers.load_prefixed(path, "pressure-inline")
    return {
        "role": "incomplete", "failure_stage": record["stage"], "failure_type": run["failure_type"],
        "raw_file_sha256": buffers.trace_hashes(path, run["provider_phase_windows"]),
        "build": json.loads((path / "queue-build.json").read_text()),
        "short_windows": sum(s["sent"] < 1 << 20 for s in record["first"]["slots"]),
        "first": record["first"], "last": record["last"], "release": run["release"],
        "server_peaks_single_total_bytes": control.provider_peaks(path),
    }


def read_run(path):
    if path.name == "early-wide":
        return incomplete(path)
    run = json.loads((path / "run.json").read_text())
    metadata = json.loads((path / "queue-build.json").read_text())
    result = control.observed(path)
    files = result["raw_file_sha256"]
    if set(files) != {p.name for p in path.iterdir() if p.is_file()}:
        raise ValueError("unexpected or missing trace")
    diagnostic = path.name in DIAGNOSTIC
    data = {
        "role": "diagnostic" if diagnostic else "measurement",
        "build": metadata, "raw_file_sha256": files, "workload": run["workload"],
        "environment": run["environment"], "fixture_sha256": run["fixture_sha256"],
        "certificate": run["certificate"],
        "credit_fixture_sha256": run["credit_fixture_sha256"],
        "outcomes": result["outcomes"], "baseline_checks": result["checks"],
        "queue_exit": run.get("queue_exit"), "reservation": result["reservation"],
        "server_peaks_single_total_bytes": result["observed_server_peaks_single_total_bytes"],
        "loss": result["loss"], "private_sockets": result["private_sockets"],
    }
    if diagnostic:
        return data
    expected = RUNS[path.name]
    peaks = data["server_peaks_single_total_bytes"]
    last = buffers.last_live_bytes(buffers.load_prefixed(path, "engine-provider"))
    terminal = {name: last.get(key, {}).get(name) for name, key in SEND_GAUGES.items()}
    activity = {name: peaks[key][name] for name, key in SEND_GAUGES.items() if name in peaks.get(key, {})}
    checks = {
        "build": build_ok(run, metadata),
        "managed_controls": control.BASE_CHECKS | {
            "edge_credits", "producer_bytes", "managed_duplex", "no_private_failures", "early_expiry", "no_refusals"
        } <= result["checks"].keys() and all(result["checks"].values()),
        "observed_queues": queues_ok(activity, terminal),
    }
    if expected is None:
        checks["disabled"] = queue_disabled(run)
    else:
        data["arms"], paired = pair_checks(path, run, result, expected, path.name == "wide")
        checks.update(paired)
    return {**data, "checks": checks, "send_queues_at_exit": terminal}


def comparable(runs):
    first = runs["one"]
    shared = ("build", "environment", "workload", "fixture_sha256", "certificate")
    helpers = first["credit_fixture_sha256"]
    work = first["workload"]
    return (
        (work["warmup_s"], work["measure_s"], work["sample_s"]) == (2, 12, .5)
        and set(helpers) == BASE_HELPERS | {"producer_queues.py", "eager_worker.py"}
        and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in helpers.values())
        and all(all(runs[n][field] == first[field] for field in shared) for n in RUNS)
        and all(runs[n]["credit_fixture_sha256"] == helpers for n in RUNS if n != "off")
        and runs["off"]["credit_fixture_sha256"] == {k: helpers[k] for k in BASE_HELPERS}
    )


def compare(root, *, fresh=False):
    paths = {p.name: p for p in root.iterdir() if p.is_dir()}
    expected = set(RUNS) if fresh else RUNS.keys() | DIAGNOSTIC
    if set(paths) != expected:
        raise ValueError(f"expected exactly these trial directories: {sorted(expected)}")
    runs = {name: read_run(paths[name]) for name in sorted(paths)}
    checks = {n: all(runs[n]["checks"].values()) for n in RUNS}
    checks["comparable"] = comparable(runs)
    return {
        "scope": "Fixed eager generator, private adapter and observed server queues in an isolated Linux lab",
        "checks": checks, "runs": runs, "go_default": "off", "full_P04": "BLOCKED",
        "bounded_experiment": "PASS" if all(checks.values()) else "INCOMPLETE_OR_FAILED",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fresh", action="store_true", help="expect only the five new measurements")
    args = parser.parse_args()
    result = compare(args.root, fresh=args.fresh)
    print(json.dumps(result, sort_keys=True, indent=2))
    raise SystemExit(0 if result["bounded_experiment"] == "PASS" else 1)
