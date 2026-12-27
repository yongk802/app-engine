#!/usr/bin/env python3
"""Replay independent kernel surveys. Preserve the original trial's verdict separately."""
import argparse
import json
from pathlib import Path
from statistics import median

import http3_queue_survey_analysis as analysis
import joint_probe
import summarize_http3_queue_changes as study
from http3_dispatch_analysis import require
from http3_queue_survey_analysis import account, ledger, survey
from summarize_http3_private_tcp import buffers, joint, read

REVISION = "bab949aed9c3c6b0b1e255b96e16fb3524aa0049"


def coverage(measured, independent):
    bins = measured["private_backlog_per_bin"]
    return (measured["covered"] and measured["valid"] and measured["fully_paired_samples"] > 0
            and len(bins) == len(independent["witnesses"]) == len(independent["paired"]) == 6
            and sum(independent["paired"]) > 0
            and all(0 <= pairs <= witnesses <= total and witnesses > 0 for total, witnesses, pairs in zip(
                bins, independent["witnesses"], independent["paired"], strict=True
            )))


def check_run(path, *, full, revision=REVISION):
    base = study.replay(path, changed=True, full=full, revision=revision, survey=True)
    run = read(path / "run.json")
    receipt = run["queue_survey"]
    file = path/survey.FILE
    probes = [(item["time_ns"][0], item["time_ns"][3]) for item in buffers.load_prefixed(path, "queue-kernel")]
    rows, stats = analysis.decode(file, receipt)
    start = ledger.origin(buffers.load_prefixed(path, "sustained-joint"))
    work = run["workload"]
    warmup, duration = work["warmup_s"], work["measure_s"]
    active = analysis.independent(rows, probes, warmup, duration)
    report = {
        "receipt": receipt, "whole_run": stats, "independent": active,
        "sensitivity": {
            f"exclude_within_{ms}ms": analysis.independent(rows, probes, warmup, duration, guard_ns=ms*1_000_000)
            for ms in (1, 5)
        },
        "median_kernel_us": median((r["time_ns"][2]-r["time_ns"][1])/1000 for r in rows),
        "median_bracket_us": median((r["time_ns"][3]-r["time_ns"][0])/1000 for r in rows),
    }
    checks = {
        "calibration": receipt["calibration"] == joint_probe.kernel_stats(run["queue_changes"]["calibration"]["full"]),
        "time": abs(receipt["origin_ns"]-start) <= 2,
        "crosschecks": stats["regular"] > 0 and stats["triggered"] > 0 and stats["counterexamples"] == 0,
    }
    if full:
        report["measurement"] = joint.measured_joints(rows)
        checks["all_windows"] = coverage(report["measurement"], active)
    else:
        report["measurement"] = account.analyze(joint.selected(rows, warmup, warmup+duration), "sustained")
        checks["valid_smoke"] = report["measurement"]["valid"] and report["measurement"]["max_gap_s"] <= 5
    report["checks"] = checks
    report["failed_checks"] = sorted(k for k, v in checks.items() if not v)
    base["survey"] = report
    return base


def study_result(root, *, revision=REVISION):
    require({p.name for p in root.iterdir()} == {"smoke", "sustained"}
            and all(p.is_dir() and not p.is_symlink() for p in root.iterdir()), "unexpected survey runs")
    smoke, long = (check_run(root/name, full=name == "sustained", revision=revision)
                   for name in ("smoke", "sustained"))
    require(all(smoke[k] == long[k] for k in ("build", "certificate", "gateway", "environment", "fixture_sha256",
                                              "credit_fixture_sha256", "isolation"))
            and smoke["interval"]["end_ns"] < long["interval"]["start_ns"], "unmatched survey runs")
    return {
        "smoke": smoke, "sustained": long, "release": "BLOCKED", "go_enabled_by_default": False,
        "independent_survey": "FAIL" if any(r["survey"]["failed_checks"] for r in (smoke, long)) else "PASS",
        "original_experiment": "FAIL" if any(r["failed_checks"] for r in (smoke, long)) else "PASS",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--revision", default=REVISION)
    args = parser.parse_args()
    result = study_result(args.root, revision=args.revision)
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    raise SystemExit(0 if result["independent_survey"] == result["original_experiment"] == "PASS" else 1)
