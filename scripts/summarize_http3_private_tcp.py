#!/usr/bin/env python3
"""Replay the frozen dedicated-guest TCP study. This is not a P04 release gate."""
import argparse
import json
from itertools import pairwise
from pathlib import Path

import http3_private_backhaul as tcp
import summarize_http3_dispatch as dispatch
from http3_dispatch_analysis import require
from summarize_http3_dispatch import baseline, buffers, eager, joint, scheduling

PRIOR = "2026-12-27-http3-dispatch"
PRIOR_HASH = "3528191429dcc367fc7dd1360e3a4ee5177ac075dc400255359e86ddee7ebf41"
REVISION = "64def966cc8713f5c184800d708fe3ef4a3ade53"
ATTEMPTS = {
    "startup-heartbeat": (2, None), "startup-knowledge": (1, "RuntimeError"),
    "startup-counters": (1, "ValueError"), "smoke-placement": (0, None),
    "smoke-incomplete": (1, "FileNotFoundError"), "smoke-on": (0, None),
}
REPEATS = ("cancel-control", "cancel-on")
LONG = ("control-1", "on-1", "on-2", "control-2")
SERIES = (*REPEATS, *LONG)
PINNED = {
    "kernel": "cd05fed9e617b5df93dc62ece9b78c422fd94e9b432a2f7c092714b139d5eef4",
    "initrd": "a455c5759f95a0582aab90fffb8cf9be1e3e21036d740b53b76d93b1503ee0cd",
    "modules": "66a1dd17098320aba89ede367b28cc053672876eb8297cb541847bae37ce4115",
    "vcpus": 4, "memory_gib": 6, "network_devices": 0,
}
RAW = ("app-cancel.json", "edge-cancel.json", "guest.json", "isolation.json")


def read(path):
    return json.loads(path.read_text())


def setup(path):
    expected, failure = ATTEMPTS[path.name]
    guest = read(path/"guest.json")
    run = read(path/"run.json") if (path/"run.json").exists() else {}
    require(guest["status"] == expected and run.get("failure_type") == failure, "unexpected setup result")
    return {"guest": guest, "status": run.get("status"), "failure": failure,
            "build": read(path/"queue-build.json"), "sustained_started": "sustained" in run.get("elapsed", {}),
            "raw_file_sha256": {p.name: joint.digest(p) for p in path.iterdir()}}


def files(path, original):
    hashes = dict(original)
    for key in RAW:
        hashes[key] = joint.digest(path/key)
    run = read(path/"run.json")
    extra = ("queue-kernel",) if "queue_changes" in run else ()
    if "queue_survey" in run:
        require(bool(extra), "unregistered kernel survey")
        extra += ("queue-survey",)
    if run.get("mcp_queue_profile", {}).get("observed") is True:
        require("mcp_discovery" in run and "queue_survey" in run, "unregistered gateway observer")
        extra += ("mcp-nginx", "mcp-engine")
    return dispatch.raw_hashes(path, {"raw_file_sha256": hashes}, (*dispatch.PULSES, *dispatch.BODIES, *extra))


def validate_repetitions(path, run, count):
    for i in range(1, count + 1):
        for lane in ("h2", "h3"):
            name = f"repeat-{i:02}-{lane}"
            summary = buffers.phase_summary(path, run, name, [])
            impaired = summary.get("quic_impairment")
            if lane == "h2" and impaired is not None:
                return False
            if lane == "h3" and (not impaired or not baseline.loss_ok(impaired, sustained=False)):
                return False
    return True


def phases(path, report, run, summary, *, enabled, count, full, revision):
    mode = "private" if enabled else "private-control"
    isolation = report["isolation"]
    seconds = (300, 1800, 5) if full else (2, 20, 0.5)
    checks = {
        **summary["checks"], "clean_build": eager.build_ok(run, report["build"]),
        "revision": run["environment"]["declared_vm"]["LAB_REVISION"] == revision,
        "duration": tuple(run["workload"][key] for key in ("warmup_s", "measure_s", "sample_s")) == seconds,
        "private_guest": (read(path/"guest.json") == {"status": 0} and run["status"] == "collected"
                          and isolation["profile"] == mode and all(isolation[k] == v for k, v in PINNED.items())
                          and run["dispatch"]["app"] == [2] and run["dispatch"]["edge"] == [1]),
        "queue_activity_and_drain": joint.verify_peaks(path, summary, new_gauges=True),
        "socket_policy": tcp.socket_policy(run["tcp_nodelay"], enabled=enabled),
        "repeated_loss": validate_repetitions(path, run, count),
        "serial_cancel": report["serial"]["both"]["count"] == 2 * (count + 1),
    }
    checks.update(joint.joint_trial(path, run, report, 0, repetitions=count))
    if full:
        checks.update(dispatch.long_checks(path, report, summary))
        report["private_backlog_scans"] = tcp.backlog_counts(buffers.load_prefixed(path, "sustained-joint"))
    events = buffers.load_prefixed(path, "sustained")
    checks.update(dispatch.diagnostic(path, run, report, events, profile=mode))
    audits = [row[6] for row in buffers.load_prefixed(path, "dispatch-vm") if len(row) == 7]
    checks["whole_run_masks"] = bool(audits) and all(scheduling.placed(mask, mode) for mask in audits)
    report["all_mask_audits"] = len(audits)
    return checks


def trial(path):
    require(path.name in SERIES, "unknown comparison")
    result = replay(path, enabled=path.name in ("cancel-on", "on-1", "on-2"),
                    count=32 if path.name in REPEATS else 0, full=path.name in LONG, revision=REVISION)
    require(not result.get("direct_scan_calibration"), "kernel timing diagnostics are separate")
    return result


def replay(path, *, enabled, count, full, revision):
    run = read(path/"run.json")
    summary = baseline.observed(path)
    report = {k: summary[k] for k in (
        "workload", "environment", "outcomes", "edge_resources", "reservation", "loss", "server_coverage",
        "private_sockets", "observed_server_peaks_single_total_bytes", "pressure_context", "release",
        "managed_transport_errors", "managed_transport_policy", "producer_credits", "fixture_sha256", "credit_fixture_sha256",
    )}
    report.update(
        role="sustained" if full else "repetitions" if count else "smoke", isolation=read(path/"isolation.json"),
        build=read(path/"queue-build.json"), certificate=run["certificate"], gateway=run["mcp_gateway_preflight"],
        tcp_nodelay=run["tcp_nodelay"], serial=tcp.serial(path, count), interval=run["provider_phase_windows"]["sustained"],
        raw_file_sha256=files(path, summary["raw_file_sha256"]),
    )
    if "direct_scan_calibration" in run:
        report["direct_scan_calibration"] = run["direct_scan_calibration"]
    checks = phases(path, report, run, summary, enabled=enabled, count=count, full=full, revision=revision)
    report["checks"] = checks
    report["failed_checks"] = sorted(k for k, v in checks.items() if not v)
    # Each repetition retained its own trace. Keep the combined report small.
    if count:
        markers = [k for k in report["joint"] if k.startswith("repeat-")]
        report["extra_fences"] = {k: {field: report["joint"][k][field] for field in (
            "observations", "covered", "valid", "specific_witnesses", "max_gap_s", "counterexamples",
        )} for k in markers}
        for key in markers:
            del report["joint"][key]
    return report


def earlier(root):
    folder = root.with_name(PRIOR)
    require(joint.digest(folder.with_suffix(".json")) == PRIOR_HASH, "dispatch evidence changed")
    previous = read(folder.with_suffix(".json"))["trials"]
    failed = folder / "wire-incomplete"
    prior = dispatch.incomplete(failed)
    require(prior["raw_file_sha256"] == previous["wire-incomplete"]["raw_file_sha256"], "different failure")
    return previous["shared-2"], {
        "dispatch_sha256": PRIOR_HASH, "pressure_client": prior["pressure"],
        "errors": prior["errors_in_reported_order"], **tcp.historical(failed, buffers.load_prefixed),
    }


def controls(trials, previous):
    rows = [trials[k] for k in SERIES]
    first = rows[0]
    checks = {
        "same_environment": all(dispatch.environment(r) == dispatch.environment(previous) for r in rows),
        "same_issuer_leaf_and_name": all(r["certificate"] == previous["certificate"] for r in rows),
        "same_base_application": all(r["fixture_sha256"] == previous["fixture_sha256"] for r in rows),
        "same_executables_and_helpers": all(r["build"] == first["build"] and
                                            r["credit_fixture_sha256"] == first["credit_fixture_sha256"] for r in rows),
        "same_rootfs": all(r["isolation"]["root"] == first["isolation"]["root"]
                           and len(r["isolation"]["root"]) == 64 for r in rows),
        "same_workload": all(trials[k]["workload"] == previous["workload"] for k in LONG),
        "sequential": all(a["interval"]["end_ns"] < b["interval"]["start_ns"] for a, b in pairwise(rows)),
    }
    return checks


def contrast(before, after):
    result = {}
    for lane in ("h2", "h3"):
        result[lane] = {}
        for op in ("short", "sse", "upload"):
            a, b = (r["lanes"][lane][op]["latency_ms"] for r in (before, after))
            result[lane][op] = {key: {
                "control_ms": a[key], "enabled_ms": b[key], "delta_ms": round(b[key] - a[key], 3),
                "change_percent": round(100*(b[key]-a[key])/a[key], 3) if a[key] else None,
            } for key in a if a[key] is not None and b[key] is not None}
    return result


def comparison(root, *, fresh=False):
    previous, details = earlier(root)
    expected = set(SERIES) if fresh else set(SERIES).union(ATTEMPTS)
    require({p.name for p in root.iterdir()} == expected, "unexpected or missing trial")
    trials = {name: trial(root/name) for name in SERIES}
    checks = controls(trials, previous)
    targets = (trials["on-1"], trials["on-2"])
    return {
        "revision": REVISION, "order": SERIES, "prior_h2_incomplete": details, "comparison_checks": checks,
        "setup": {} if fresh else {name: setup(root/name) for name in ATTEMPTS},
        "trials": trials,
        "pairs": {f"{c}_vs_{t}": contrast(trials[c], trials[t])
                  for c, t in (("control-1", "on-1"), ("control-2", "on-2"))},
        "enabled_runs_clean": all(not r["failed_checks"] for r in targets),
        "experiment": "PASS" if all(checks.values()) and all(not r["failed_checks"] for r in trials.values()) else "FAIL",
        "release": "BLOCKED", "go_enabled_by_default": False,
        "limits": [
            "Dedicated guest CPUs on a shared physical host",
            "nginx upstream confirmed by enabled configuration, provider source and live strict mTLS preflight",
            "Historical incomplete poll cannot establish producer termination",
            "Cooperative managed fixture only, unresolved opaque provider memory and external application containment",
            "No sustained public MCP, cross-platform deployment or Atrium acceptance",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fresh", action="store_true", help="six new trials without the historical startup tests")
    args = parser.parse_args()
    report = comparison(args.root, fresh=args.fresh)
    print(json.dumps(report, sort_keys=True, indent=2))
    raise SystemExit(0 if report["experiment"] == "PASS" else 1)
