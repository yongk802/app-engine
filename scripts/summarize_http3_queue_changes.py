#!/usr/bin/env python3
"""Replay the isolated P04 mutation study, keeping whole-kernel and single-socket proofs distinct."""
import argparse
import json
from itertools import pairwise
from pathlib import Path

import http3_queue_accounting as accounting
import summarize_http3_private_tcp as prior
from http3_dispatch_analysis import require
from summarize_http3_private_tcp import buffers, dispatch, joint

REVISION = "7d5a369b70bcf7a5d0e4a5119023c2b0be2587c4"
PRIOR = "2026-12-27-http3-private-tcp.json"
SHA256 = "dd9c318e73dae6ac4fe2db490fce043d67a3a3df03eb1bbae353546bd562920d"
SHORT = ("events-smoke", "control-smoke")
LONG = ("control", "events")
SERIES = (*SHORT, *LONG)
PHASES = ("pressure-h2", "pressure-h3", "pressure-aggregate", "pressure-duplex", "sustained")


def sections(path):
    for phase in PHASES:
        yield phase, buffers.load_prefixed(path, phase+"-joint")


def compare_snapshots(path, receipt, stamps):
    checks = {}
    receipt["whole_scans"] = {}
    clocks = {}
    for phase, rows in sections(path):
        clocks[phase] = accounting.origin(rows)
        result, passed = accounting.fences(rows, stamps)
        receipt["whole_scans"][phase] = result
        checks["queue_fences_"+phase] = passed
    require(all(a < b for a, b in pairwise(clocks.values())), "out-of-order guest phases")
    return clocks, checks


def account(path, run):
    record = run["queue_changes"]
    final, probe = record["final"], record["probe"]
    accounting.validate(final)
    stamps = []
    receipt = {
        "terminal": {k: v for k, v in final.items() if k != "gauges"},
        "fields": ["live", "largest_owner", "changes", "added", "removed", "peak", "owner_peak"],
        "gauges": dict(zip(record["gauges"], final["gauges"], strict=True)),
        "probe": probe, "calibration": record["calibration"]["exact"],
    }
    clocks, checks = compare_snapshots(path, receipt, stamps)
    reports = buffers.load_prefixed(path, "engine-provider")
    receipt["providers"] = accounting.providers(reports, final)
    del reports
    events = buffers.load_prefixed(path, "queue-kernel")
    receipt["kernel"], checks["kernel_agreement"] = accounting.samples(events, clocks["pressure-h2"], stamps)
    work = run["workload"]
    warmup, duration = work["warmup_s"], work["measure_s"]
    receipt["measured"] = accounting.timing(events, clocks["sustained"], duration, warmup)
    active = run["tcp_nodelay"]["engine"]["managed_client"][0]
    checks.update(
        queue_layout=(record["version"] == 1 and record["size"] == accounting.q.SIZE
                      and record["gauges"] == list(accounting.q.NAMES)),
        queue_calibration=accounting.calibrated(record["calibration"]),
        queue_ordered=accounting.ordered(stamps, final),
        queue_limits=not accounting.excess(final),
        queue_drained=(not final["slots"] and all(not g[0] for g in final["gauges"])),
        queue_providers=(not receipt["providers"]["disagreements"]
                         and min(receipt["providers"]["changes"].values()) > 0),
        queue_credits=accounting.credited(run["producer_credits"], run["edge_resources"]["credits"], final),
        queue_delivery=accounting.conserved(probe, final, active, len(events)),
        event_coverage=accounting.enough(receipt["measured"], warmup, duration),
    )
    return receipt, checks


def replay(path, *, changed, full, revision=REVISION, survey=False):
    run = prior.read(path/"run.json")
    require(("queue_changes" in run) == changed and ("queue_survey" in run) == survey
            and "direct_scan_calibration" not in run,
            "wrong measurement profile")
    result = prior.replay(path, enabled=True, count=0, full=full, revision=revision)
    checks = result["checks"]
    if changed:
        result["queue_changes"], extra = account(path, run)
        require(not extra.keys() & checks.keys(), "baseline verdict overwritten")
        checks.update(extra)
    else:
        checks["observer_absent"] = (all("changes" not in row for _, rows in sections(path) for row in rows)
                                     and not any(path.glob("queue-kernel*")))
    result["failed_checks"] = sorted(k for k, passed in checks.items() if not passed)
    return result


def qualifies(trials, checks):
    return (set(SERIES) <= trials.keys() and bool(checks) and all(checks.values())
            and all(row["checks"].get("joint_measurement") is True for k, row in trials.items() if k not in SHORT)
            and all(not row["failed_checks"] for row in trials.values()))


def comparison_checks(trials, reference):
    rows = list(trials.values())
    common = ("certificate", "gateway", "fixture_sha256")
    frozen = (*common, "credit_fixture_sha256", "build", "isolation")
    return {
        "same_base": all(row[k] == reference[k] for row in rows for k in common),
        "identical_inputs": all(row[k] == rows[0][k] for row in rows for k in frozen),
        "same_environment": all(dispatch.environment(row) == dispatch.environment(reference) for row in rows),
        "same_workload": all(row["workload"] == reference["workload"] for k, row in trials.items() if k not in SHORT),
        "same_smoke": trials[SHORT[0]]["workload"] == trials[SHORT[1]]["workload"],
        "sequential": all(a["interval"]["end_ns"] < b["interval"]["start_ns"] for a, b in pairwise(rows)),
    }


def resources(before, after):
    result = {}
    for k in (*joint.COMPONENTS, "sum"):
        entry = {}
        for phase, trial in (("control", before), ("instrumented", after)):
            row = trial["resources"]["roles"][k]
            entry[phase] = {
                "average_cpu_cores": round(row["cpu_seconds_between_samples"]/row["cpu_window_seconds"], 6),
                "peak_rss_bytes": row["peak_rss_bytes"], "rss_growth_bytes": row["growth_bytes"],
            }
        entry["delta"] = {key: round(entry["instrumented"][key]-n, 6) for key, n in entry["control"].items()}
        result[k] = entry
    return result


def comparison(root, *, revision=REVISION):
    previous = root.parent / PRIOR
    require(joint.digest(previous) == SHA256, "earlier dedicated guest results changed")
    reference = prior.read(previous)["trials"]["on-1"]
    require({p.name for p in root.iterdir()} == set(SERIES)
            and all(p.is_dir() and not p.is_symlink() for p in root.iterdir()), "unexpected trial list")
    trials = {name: replay(root/name, changed=name.startswith("events"), full=name not in SHORT,
                           revision=revision) for name in SERIES}
    checks = comparison_checks(trials, reference)
    differences = {key: {"latency": prior.contrast(trials["control"], trials[key]),
                         "resources": resources(trials["control"], trials[key])}
                   for key in LONG if key.startswith("events")}
    return {
        "measured_revision": revision, "reference_sha256": SHA256, "checks": checks, "trials": trials,
        "observer_comparison": differences, "experiment": "PASS" if qualifies(trials, checks) else "FAIL",
        "release": "BLOCKED", "go_enabled_by_default": False,
        "limits": [
            "Only registered queues in the cooperative private guest are observed",
            "One socket at read readiness cannot certify a simultaneous scan of the whole namespace",
            "Shared physical host, separate guest CPUs, no sustained public MCP or external application isolation",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--revision", default=REVISION, help="expected clean build for a fresh set of trials")
    args = parser.parse_args()
    report = comparison(args.root, revision=args.revision)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    raise SystemExit(0 if report["experiment"] == "PASS" else 1)
