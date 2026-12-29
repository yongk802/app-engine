#!/usr/bin/env python3
"""Reproduce fixed periodic measurements without overwriting original results."""
import argparse
import json
import re
from itertools import pairwise
from pathlib import Path

import http3_periodic_analysis as periods
import http3_periodic_receipt as receipt
import joint_probe
import summarize_http3_queue_changes as study
import summarize_http3_queue_survey as previous
from http3_dispatch_analysis import require
from http3_periodic_analysis import account, analysis, survey
from summarize_http3_private_tcp import buffers, dispatch, joint, read

REVISION = "cec97f74080861470d6b31b02e16371392a8306a"
LONG = ("control", "original", "optimized", "fixed", "original-fixed")
FIXED = ("fixed", "original-fixed")
OPTIMIZED = ("optimized", "fixed")
RETURN = ("fixed-return", "fixed-return-2")


def verdict(ok):
    return "PASS" if ok else "FAIL"


def profile_for(name):
    if name in RETURN:
        return "fixed", True
    found = re.fullmatch(r"(control|original|optimized|fixed|original-fixed)(-smoke)?(?:-([1-9][0-9]*))?", name)
    require(found is not None and found[3] != "1", "unrecognized guest")
    return found[1], found[2] is None


def decisions(trials, checks):
    same = set(LONG) <= trials.keys() and bool(checks) and all(checks.values())
    full = {k: t for k, t in trials.items() if profile_for(k)[1]}
    original = all(t["checks"].get("joint_measurement") is True for t in full.values())
    independent = all(not t["periodic"]["failed_checks"] for k, t in full.items() if profile_for(k)[0] in FIXED)
    other = all(not set(t["failed_checks"])-{"joint_measurement"} for t in full.values())
    return {"original_periodic": verdict(original and same), "fixed_periodic": verdict(independent and same),
            "sustained_other_checks": verdict(other and same), "release": "BLOCKED", "go_enabled_by_default": False}


def whole_coverage(measured, active, paired):
    return (previous.coverage(measured, active)
            and all(active[k] == paired[k] for k in ("witnesses", "paired")))


def periodic(path, run, legacy, *, full):
    receipt = run["queue_survey"]
    changes = run["queue_changes"]
    rows, stats = periods.decode(path/survey.FILE, receipt, final=changes["final"])
    probes = [(e["time_ns"][0], e["time_ns"][3]) for e in buffers.load_prefixed(path, "queue-kernel")]
    warmup, duration = (run["workload"][k] for k in ("warmup_s", "measure_s"))
    measured = joint.selected(rows, warmup, warmup+duration)
    summary = joint.measured_joints(rows) if full else account.analyze(measured, "sustained")
    active = analysis.independent(rows, probes, warmup, duration)
    paired = periods.paired(rows, probes, warmup, duration)
    checks = {
        "calibration": receipt["calibration"] == joint_probe.kernel_stats(changes["calibration"]["full"]),
        "time": abs(receipt["origin_ns"]-analysis.ledger.origin(legacy)) <= 2,
        "no_counterexample": stats["counterexamples"] == 0,
        "paired_counts": all(a+b+c == n for a, b, c, n in zip(
            paired["wide"], paired["unavailable"], paired["moving"], active["witnesses"], strict=True)),
    }
    if full:
        checks["all_windows"] = whole_coverage(summary, active, paired)
    else:
        checks["valid_smoke"] = summary["valid"] and 0 < summary["max_gap_s"] <= 5
    return {
        "receipt": receipt, "checks": checks, "failed_checks": sorted(k for k, ok in checks.items() if not ok),
        "whole_run": stats, "measurement": summary, "median_ns": periods.durations(measured),
        "measured_backlogged_median_ns": periods.durations([r for r in measured if periods.backlog(r)]),
        "independent": active, "paired_widths": paired,
        "sensitivity": {f"exclude_within_{ms}ms": analysis.independent(
            rows, probes, warmup, duration, guard_ns=ms*1_000_000) for ms in (1, 5)},
    }


def local_misses(path, run, events):
    import http3_dispatch_analysis as timing
    import http3_dispatch_scheduling as sched

    losses = [r for r in events if r["outcome"] in timing.LOCAL and r["op"] in timing.STEP]
    if not losses:
        return {"count": 0, "examples": []}
    engine, edge = (buffers.load_prefixed(path, k) for k in dispatch.BODIES)
    engines = timing.body_index(engine)
    edges, _ = timing.edge_index(events, edge)
    vm, loop, host = (buffers.load_prefixed(path, k) for k in dispatch.PULSES[:3])
    clocks = run["dispatch"]
    adjust, _ = sched.calibration(clocks["clock_start"], clocks["clock_stop"])
    timers = vm, loop, [(adjust(t), gap) for t, gap in host]
    return {"count": len(losses), "examples": [
        periods.miss_detail(row, events, engines, edges, timers) for row in losses[:32]
    ]}


def costs(path, run, legacy):
    origin = analysis.ledger.origin(legacy)/analysis.ledger.NS
    pulses = buffers.load_prefixed(path, "observer-heartbeat")
    resources = buffers.load_prefixed(path, "sustained-resources")
    events = buffers.load_prefixed(path, "sustained")
    hz = run["environment"]["clock_ticks_per_second"]
    start = run["workload"]["warmup_s"]
    end = start + run["workload"]["measure_s"]

    def period(left, right):
        return periods.cost(pulses, resources, events, origin, left, right, hz)

    return {"overall": period(start, end), "misses": local_misses(path, run, events),
            "windows": [period(t, min(t+300, end)) for t in range(start, end, 300)]}


def replay(path, *, revision=REVISION, with_mcp=False):
    profile, full = profile_for(path.name)
    fixed = profile in FIXED
    run = read(path/"run.json")
    require(("mcp_discovery" in run) is with_mcp, "unexpected MCP discovery profile")
    if profile != "control":
        require(run["queue_changes"]["fast"] is (profile in OPTIMIZED), "incorrect observer selected")
    result = study.replay(path, changed=profile != "control", full=full, revision=revision, survey=fixed)
    result["certificate"] = receipt.identity(result["certificate"])
    result["source_run_sha256"] = run.get("source_run_sha256", result["raw_file_sha256"]["run.json"])
    legacy = buffers.load_prefixed(path, "sustained-joint")
    warmup, duration = (run["workload"][k] for k in ("warmup_s", "measure_s"))
    result["legacy_diagnosis"] = periods.diagnosis(legacy, warmup, duration)
    result["optimized"] = profile in OPTIMIZED
    result["cost"] = costs(path, run, legacy)
    if fixed:
        result["periodic"] = periodic(path, run, legacy, full=full)
    return result


def old_observations(parent):
    inputs = {
        "2026-12-27-http3-queue-changes": (
            "128465ec6e41da5b1dd13872c6af86970a8488dd8d37aa1e23f8f60d7c92ed52", ("control", "events")),
        "2026-12-27-http3-queue-survey": (
            "c1302a2878f744501ee440dfca2f30bbf3b23f44aa967396d2fa181e23760fdc", ("sustained",)),
    }
    diagnoses = {}
    for folder, (pinned, names) in inputs.items():
        path = parent/(folder+".json")
        require(joint.digest(path) == pinned, "different historical measurement")
        original = read(path)
        for name in names:
            guest = original.get("trials", original)[name]
            file = "sustained-joint.jsonl.gz"
            base = parent/folder/name
            require(guest["raw_file_sha256"][file] == joint.digest(base/file), "changed failed observation")
            rows = buffers.load_prefixed(base, "sustained-joint")
            account.validate(rows, "sustained")
            diagnoses[name] = {"source": folder, "report_sha256": pinned, "failed_checks": guest["failed_checks"],
                               "joint_sha256": joint.digest(base/file), **periods.diagnosis(rows, 300, 1800)}
    return diagnoses


def guest_names(root):
    names = {p.name for p in root.iterdir()}
    order = []
    for first in [*(k+"-smoke" for k in LONG), *LONG]:
        order.append(first)
        number = 2
        while (name := f"{first}-{number}") in names:
            order.append(name)
            number += 1
    # The last pair reverses the tracking order. Keep the original comparisons
    # and validate the recorded intervals against this predeclared sequence.
    if RETURN[0] in names:
        require("original-fixed-2" in names, "optimized return requires a repeated reference")
        order.extend(k for k in RETURN if k in names)
    require(names == set(order) and all(p.is_dir() and not p.is_symlink() for p in root.iterdir()),
            "missing or unexpected trial")
    return order


def comparable(trials, reference, *, is_full=lambda key: profile_for(key)[1]):
    rows = list(trials.values())
    same = ("certificate", "gateway", "fixture_sha256", "credit_fixture_sha256", "build", "isolation")
    short = [r for k, r in trials.items() if not is_full(k)]
    return {
        "frozen_base": all(rows[0][key] == reference[key] for key in ("certificate", "gateway", "fixture_sha256")),
        "identical_inputs": all(r[key] == rows[0][key] for r in rows for key in same),
        "environment": all(dispatch.environment(r) == dispatch.environment(reference) for r in rows),
        "workload": all(r["workload"] == reference["workload"] for k, r in trials.items() if is_full(k)),
        "short": all(r["workload"] == short[0]["workload"] for r in short),
        "sequential": all(a["interval"]["end_ns"] < b["interval"]["start_ns"] for a, b in pairwise(rows)),
    }


def compare_cost(trials):
    result = {}
    for base, arm in (("control", "original"), ("control", "optimized"), ("control", "fixed"),
                      ("original", "optimized"), ("original-fixed", "fixed"), ("optimized", "fixed"),
                      ("original", "original-fixed")):
        first, second = trials[base], trials[arm]
        delta = {k: round(second["cost"]["overall"][k] - first["cost"]["overall"][k], 6)
                 for k in ("guest_cpu_cores", "server_cpu_cores")}
        result[f"{base}_vs_{arm}"] = {
            "latency": study.prior.contrast(first, second), "resources": study.resources(first, second),
            "cost_delta": delta,
        }
    return result


def study_result(root, *, revision=REVISION):
    original = root.parent/study.PRIOR
    require(joint.digest(original) == study.SHA256, "changed reference guest")
    reference = read(original)["trials"]["on-1"]
    names = guest_names(root)
    pin = reference["certificate"]
    require(all(receipt.verified(read(root/name/"run.json"), pin) for name in names),
            "certificate identity or original run receipt changed")
    trials = {name: replay(root/name, revision=revision) for name in names}
    controls = comparable(trials, {**reference, "certificate": receipt.identity(pin)})
    latest = {profile_for(k)[0]: k for k in names if profile_for(k)[1]}
    confirmations = {profile: trials[name] for profile, name in latest.items()}
    failed = {key: r["failed_checks"]+r.get("periodic", {}).get("failed_checks", [])
              for key, r in trials.items()}
    return {
        "measured_revision": revision, "reference_sha256": study.SHA256, "order": names,
        "historical": old_observations(root.parent), "matched": controls, "trials": trials,
        **decisions(trials, controls), "failed_checks_by_guest": failed, "observer_comparison": compare_cost(trials),
        "confirmation": {"profiles": latest, "observer_comparison": compare_cost(confirmations),
                         **decisions(confirmations, controls)},
        "experiment": verdict(all(controls.values()) and not any(failed.values())),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--revision", default=REVISION)
    args = parser.parse_args()
    result = study_result(args.root, revision=args.revision)
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    raise SystemExit(0 if result["experiment"] == "PASS" else 1)
