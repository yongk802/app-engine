#!/usr/bin/env python3
"""Rebuild the fixed P04 dispatch series from local, sanitized observations."""
import argparse
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path

import http3_dispatch_analysis as timing
import http3_dispatch_scheduling as scheduling
import summarize_http3_backpressure as baseline
import summarize_http3_joint_memory as joint
import summarize_http3_live_buffers as buffers
import summarize_http3_producer_queues as eager
from http3_dispatch_analysis import LANES, NS, STEP, require

CHECKS = ("split-check", "shared-check", "wire-check")
SERIES = ("shared-1", "split-1", "split-2", "shared-2", "wire")
DIAGNOSTICS = (*CHECKS, *SERIES)
PULSES = ("dispatch-vm", "dispatch-loop", "dispatch-host", "host-context")
BODIES = ("dispatch-engine", "dispatch-edge")
ORIGINAL = "2026-12-27-http3-joint-memory"
PRIOR_SHA = "0e9ecb1b2fae7d73bc7834206d56c05dac62d18fe677aa1a8f21e295a1b16e64"
REVISION = "717f246e6d428b247ce15ca1ba76fab2d587652f"


def historical(path):
    """Bind reconstruction to all three original sustained traces."""
    source = path.with_suffix(".json")
    require(joint.digest(source) == PRIOR_SHA, "prior report changed")
    original = json.loads(source.read_text())
    old = {}
    totals = {key: Counter() for key in ("warmup", "measured", "drain")}
    for name in joint.LONG:
        trial = original["trials"][name]
        events = path / name / "sustained.jsonl.gz"
        digest = joint.digest(events)
        require(trial["raw_file_sha256"][events.name] == digest, "prior workload changed")
        replay = timing.previous(buffers.load_prefixed(path / name, "sustained"))
        require(json.loads(json.dumps(replay["dispatch"])) == trial["dispatch"], "prior dispatch differs")
        old[name] = {**replay, "sustained_sha256": digest, "rss_pass": trial["memory"]["passed"],
                     "scheduling_5s": trial["scheduling"]["measured_5s_windows"]}
        for period, total in totals.items():
            total.update({k: replay[period][k] for k in ("queue_full", "at_limit", "late")})
    require(totals["measured"] == {"queue_full": 969, "at_limit": 966, "late": 4}
            and totals["warmup"]["queue_full"] + totals["warmup"]["late"] == 486, "miss count changed")
    return {"prior_report_sha256": PRIOR_SHA, "trials": old, "totals": totals}, original["trials"]["full"]


def raw_hashes(path, summary, extra):
    hashes = dict(summary["raw_file_sha256"])
    for name in extra:
        file = buffers.observation_path(path / (name + ".jsonl"))
        hashes[file.name] = joint.digest(file)
    require(hashes.keys() == {p.name for p in path.iterdir()} and
            all(p.is_file() and not p.is_symlink() for p in path.iterdir()), "unexpected artifact")
    return hashes


def counts_ok(groups, seconds):
    expected = {f"{lane}/{op}": seconds * NS // step for lane in LANES for op, step in STEP.items()}
    return (groups.keys() == expected.keys() and
            all(sum(groups[k][clock].values()) == n for k, n in expected.items()
                for clock in ("outcomes_by_start", "outcomes_by_due")))


def diagnostic(path, run, report, events, *, profile=None):
    settings = run["dispatch"]
    placed = profile or path.name.split("-")[0]
    probes = placed != "wire"
    start = run["workload"]["warmup_s"]
    seconds = run["workload"]["measure_s"]
    engine, edge = [buffers.load_prefixed(path, name) for name in BODIES]
    payloads = None
    if probes:
        index, ties = timing.edge_index(events, edge)
        report["resolved_edge_timestamps"] = ties
        payloads = timing.body_index(engine), index
    else:
        require(not engine and not edge, "unexpected wire body probes")
    epoch, analysis = timing.analyze(events, start, start+seconds, payloads)
    pulses = [buffers.load_prefixed(path, name) for name in PULSES[:3]]
    sched = scheduling.summarize(events, settings, *pulses, epoch, start, start+seconds)
    report.update(analysis=analysis, timing_context=sched, settings=settings)
    audit = sched["placement"]
    expected = ([3], [0, 1, 2]) if placed == "split" else ([0, 1, 2, 3], [0, 1, 2, 3])
    if placed in ("private", "private-control"):
        expected = ([3], [0])
    return {
        "profile": settings["placement"] == placed and settings["timing_header"] is probes
        and settings["period_ns"] == scheduling.PERIOD and (settings["engine"], settings["other"]) == expected,
        "placement": audit["observations"] > 0 and audit["mismatches"] == 0 and audit["max_gap_ms"] <= 2000,
        "schedule": counts_ok(analysis["groups"], seconds),
        "timer_coverage": all(t["bracketed"] and t["lateness_ms"]["n"] for t in sched["timers"].values()),
        "miss_agreement": sum(sched["misses_by_joint_signal"].values()) ==
        sum(n for g in analysis["groups"].values() for k, n in g["outcomes_by_start"].items() if k in timing.LOCAL),
    }


def long_checks(path, report, summary):
    checks = joint.long_trial(path, report, summary)
    measured = joint.measured_joints(buffers.load_prefixed(path, "sustained-joint"))
    report["joint"]["sustained"]["measurement"] = measured
    checks["joint_measurement"] = (measured["covered"] and measured["valid"]
                                   and min(measured["private_backlog_per_bin"]) > 0
                                   and measured["fully_paired_samples"] > 0)
    return checks


def pilot(path, settings):
    vm = buffers.load_prefixed(path, "dispatch-vm")
    masks = [r[6] for r in vm if len(r) == 7]
    return {"role": "diagnostic_only", "placement": settings["placement"],
            "observations": len(masks), "mismatches": sum(not scheduling.placed(m, "split") for m in masks),
            "engine_masks": sorted({v for m in masks for v in m["engine"]})}


def incomplete(path):
    """The pressure client failed before any scheduled workload or clock stop."""
    run = json.loads((path / "run.json").read_text())
    build = json.loads((path / "queue-build.json").read_text())
    errors = (path / "errors.txt").read_text().splitlines()
    require(errors == ["RuntimeError: pressure-h2 client exited with status 1", "TimeoutError: timed out",
                       "RuntimeError: incomplete isolated trial or clock exchange"], "unexpected failure order")
    require(run["status"] == "incomplete" and run["failure_type"] == "TimeoutError"
            and run["dispatch"]["placement"] == "wire" and "clock_stop" not in run["dispatch"]
            and "sustained" not in run["provider_phase_windows"], "unexpected incomplete trial")
    required = {"run.json", "queue-build.json", "errors.txt"}
    phases = ("capacity-h2", "capacity-h3", "capacity-mixed", "pressure-h2")
    for phase in phases:
        required.update(phase + suffix + ".jsonl.gz" for suffix in ("", "-resources", "-provider"))
    required.update(k + ".jsonl.gz" for k in ("pressure-h2-joint", "engine-provider", "observer-heartbeat",
                                              "dispatch-host", "host-context"))
    require({p.name for p in path.iterdir()} == required and eager.build_ok(run, build), "partial evidence missing")
    hashes = {p.name: joint.digest(p) for p in path.iterdir()}
    probes = buffers.load_prefixed(path, "pressure-h2")
    require(len(probes) == 1 and "outcome" not in probes[0] and "cancel_observed_ms" not in probes[0],
            "unexpected pressure completion")
    return {
        "role": "incomplete_before_sustained", "errors_in_reported_order": errors,
        "interval": run["provider_phase_windows"]["pressure-h2"], "pressure": probes[0],
        "build": build, "release": run["release"], "settings": run["dispatch"],
        "environment": run["environment"], "workload": run["workload"], "certificate": run["certificate"],
        "fixture_sha256": run["fixture_sha256"], "credit_fixture_sha256": run["credit_fixture_sha256"],
        "raw_file_sha256": hashes, "outcomes": {"all_unexpected": None, "measured_offered": None},
        "failed_checks": ["pressure_h2_client", "joint_sampling", "incomplete_clock_exchange"],
    }


def read_trial(path):
    if path.name == "wire-incomplete":
        return incomplete(path)
    run = json.loads((path / "run.json").read_text())
    build = json.loads((path / "queue-build.json").read_text())
    summary = baseline.observed(path)
    report = {k: summary[k] for k in (
        "workload", "environment", "outcomes", "edge_resources", "reservation", "loss", "server_coverage",
        "private_sockets", "observed_server_peaks_single_total_bytes", "pressure_context", "release",
        "managed_transport_errors", "managed_transport_policy", "producer_credits", "fixture_sha256",
        "credit_fixture_sha256",
    )}
    extra = (*PULSES, *BODIES) if path.name in DIAGNOSTICS else PULSES if path.name == "pilot" else ()
    report.update(build=build, certificate=run["certificate"], raw_file_sha256=raw_hashes(path, summary, extra),
                  interval=run["provider_phase_windows"]["sustained"])
    if path.name == "pilot":
        return {**report, **pilot(path, run["dispatch"]), "baseline_checks": summary["checks"]}
    duration = (300, 1800, 5) if path.name in SERIES else (2, 12 if path.name == "rollback" else 20, 0.5)
    checks = {**summary["checks"], "clean_build": eager.build_ok(run, build),
              "revision": run["environment"]["declared_vm"]["LAB_REVISION"] == REVISION,
              "duration": tuple(report["workload"][k] for k in ("warmup_s", "measure_s", "sample_s")) == duration,
              "queue_activity_and_drain": joint.verify_peaks(path, summary, new_gauges=True)}
    checks.update(joint.joint_trial(path, run, report, 0))
    if path.name in SERIES:
        checks.update(long_checks(path, report, summary))
    events = buffers.load_prefixed(path, "sustained")
    if path.name == "rollback":
        checks["observer_removed"] = "dispatch" not in run and all("dispatch_ns" not in e for e in events)
    else:
        checks.update(diagnostic(path, run, report, events))
    report.update(checks=checks, failed_checks=sorted(k for k, v in checks.items() if not v))
    return report


def environment(row):
    env = row["environment"]
    return {**env, "declared_vm": {k: v for k, v in env["declared_vm"].items() if k != "LAB_REVISION"}}


def comparability(trials, original):
    first = trials["shared-1"]
    matched = [trials[k] for k in (*DIAGNOSTICS, "rollback")]
    previous = trials.get("wire-incomplete")
    if previous:
        matched_order = [trials[k] for k in (*CHECKS, *SERIES[:-1], "wire-incomplete", "wire", "rollback")]
    else:
        matched_order = matched
    return {
        "attempt_matches": not previous or (previous["build"] == first["build"]
                                            and all(previous[k] == first[k] for k in (
                                                "environment", "workload", "certificate",
                                                "fixture_sha256", "credit_fixture_sha256"))),
        "workload_unchanged": all(trials[k]["workload"] == original["workload"] for k in SERIES),
        "fixture_unchanged": all(r[k] == original[k] for r in matched
                                 for k in ("fixture_sha256", "credit_fixture_sha256", "certificate")),
        "same_environment": all(environment(r) == environment(original) for r in matched),
        "same_policy": all(r["managed_transport_policy"] == first["managed_transport_policy"] for r in matched),
        "same_binaries": all(trials[k]["build"] == first["build"] for k in DIAGNOSTICS),
        "rollback_binaries": all(trials["rollback"]["build"][k]["sha256"] != v["sha256"]
                                 for k, v in first["build"].items()),
        "fixed_order": all(a["interval"]["end_ns"] < b["interval"]["start_ns"] for a, b in pairwise(matched_order)),
    }


def verdict(trials, comparable):
    require(set(SERIES) <= trials.keys(), "incomplete series")
    checks = {k: not row["failed_checks"] for k, row in trials.items() if k != "pilot"}
    errors = {k: trials[k]["outcomes"]["all_unexpected"] for k in checks}
    memory = {k: trials[k]["memory"]["passed"] for k in SERIES}
    passed = all(checks.values()) and all(comparable.values()) and all(memory.values())
    return {
        "comparable": comparable, "run_checks": checks, "unexpected_offers": errors, "memory_plateau": memory,
        "experiment": "FAIL" if any(errors.values()) else "PASS" if passed else "INCOMPLETE_OR_FAILED",
        "full_P04": "BLOCKED" if all(memory.values()) else "FAILED_OR_INCOMPLETE", "go_default": "off",
    }


def trial_set(root, *, fresh):
    expected = {*DIAGNOSTICS, "rollback"} if fresh else {"pilot", "wire-incomplete", *DIAGNOSTICS, "rollback"}
    require({p.name for p in root.iterdir()} == expected, f"expected exactly {sorted(expected)}")
    return expected


def comparison(root, *, fresh=False):
    expected = trial_set(root, fresh=fresh)
    historical_dir = Path(__file__).resolve().parents[1] / "benchmarks" / "results" if fresh else root.parent
    old, original = historical(historical_dir / ORIGINAL)
    trials = {k: read_trial(root / k) for k in sorted(expected)}
    return {
        "scope": "Managed legacy fixture only, four-vCPU networkless verifier, Linux monotonic time",
        "historical": old, "order": SERIES, "trials": trials,
        "attempt_order": SERIES if fresh else (*SERIES[:-1], "wire-incomplete", "wire"),
        **verdict(trials, comparability(trials, original)),
        "unverified": [
            "Physical host dispatch decisions and the uninstrumented phases of prior requests",
            "Opaque provider allocations and arbitrary application memory",
            "Sustained outer MCP and deployment profiles",
        ],
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fresh", action="store_true", help="new measurements without the historical pilot")
    args = cli.parse_args()
    result = comparison(args.root, fresh=args.fresh)
    print(json.dumps(result, sort_keys=True, indent=2))
    raise SystemExit(0 if result["experiment"] == "PASS" else 1)
