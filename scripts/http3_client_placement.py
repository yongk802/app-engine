"""Five-vCPU audit for the networkless upload study only."""
import argparse
import json
from itertools import pairwise
from pathlib import Path

from http3_dispatch_analysis import NS, require, schedule_origin
from http3_periodic_proof import p

REVISION = "15d3c1079f01762b3f33e60312adc65dab6760c1"
BUILD = "dfc42d9a1f83f45335412fa962d66cb84e1ebb2af96705d85476d8623f7f0759"
ISOLATION = "050869d0cfaf1bc3ffaa5c7bb5b9ea215639650796249f58ece99770dfdf3a29"
MASKS = {"engine": 8, "edge": 2, "app": 4, "sampler": 1, "client": 16, "nginx": 1, "heartbeat": 1}
PHASES = {"capacity-h2", "capacity-h3", "capacity-mixed", "pressure-aggregate", "pressure-duplex",
          "pressure-h2", "pressure-h3", "sustained"}
LAYOUT_CHECKS = {"placement", "private_guest", "whole_run_masks"}


def placed(masks):
    return masks.keys() == MASKS.keys() and all(
        isinstance(masks[r], list) and masks[r] and all(type(v) is int and v == m for v in masks[r])
        for r, m in MASKS.items())


def audit(run, rows, events):
    """Check each thread and the entire offer interval, including warmup and both ends."""
    settings = run["dispatch"]
    starts = settings.get("client_start_masks", {})
    startup = (starts.keys() == PHASES == run["provider_phase_windows"].keys()
               and all(values and all(type(v) is int and v == MASKS["client"] for v in values)
                       for values in starts.values()))
    expected = {"placement": "private", "engine": [3], "app": [2], "edge": [1], "other": [0], "client": [4]}
    declared = all(settings.get(k) == v for k, v in expected.items())
    duration = run["workload"]["warmup_s"] + run["workload"]["measure_s"]
    left = schedule_origin(events, duration)
    right = left + duration * NS
    audits = [(r[0], r[6]) for r in rows if len(r) == 7]
    selected = [stamp for stamp, _ in audits if left <= stamp < right]
    gaps = [b-a for a, b in pairwise([left, *selected, right])]
    failures = sum(not placed(m) for _, m in audits)
    legacy = any(p.dispatch.scheduling.placed(m, "private") for _, m in audits)
    return {
        "observations": len(audits), "within_schedule": len(selected), "startups": len(starts),
        "client_cpu": 4, "sampler_cpu": 0, "thread_masks": MASKS, "max_gap_ns": max(gaps),
        "startup_valid": startup, "declared": declared, "mismatches": failures, "four_cpu_compatible": legacy,
        "passed": (declared and startup and bool(selected) and 0 <= min(gaps) and max(gaps) <= 2*NS
                   and not failures and not legacy),
    }


def preflight(path):
    """Keep the old layout verdict. Require the five-CPU checks separately."""
    import http3_upload_diagnostic as diagnostic

    run = p.read(path/"run.json")
    fixed = diagnostic.identify(run, preflight=True)
    require(path.name == ("fixed-smoke" if fixed else "optimized-smoke"), "unexpected preflight arm")
    inputs = diagnostic.identity(path, run, isolate_client=True)
    legacy = p.replay(path, revision=REVISION)
    valid = audit(run, p.buffers.load_prefixed(path, "dispatch-vm"), p.buffers.load_prefixed(path, "sustained"))
    cadence = diagnostic.proof.control(path, run)
    mismatches = set(legacy["failed_checks"]) & LAYOUT_CHECKS
    require(mismatches == LAYOUT_CHECKS, "expected separate four-CPU control verdict")
    checks = {k: v for k, v in legacy["checks"].items() if k not in LAYOUT_CHECKS}
    checks["isolated_placement"] = valid["passed"] and legacy["timing_context"]["placement"]["max_gap_ms"] <= 2000
    checks["delivery"] = not legacy["outcomes"]["all_unexpected"] and not legacy["outcomes"]["invalid_successes"]
    if fixed:
        checks["periodic"] = diagnostic.proof.calibrated(run) and not legacy["periodic"]["failed_checks"]
    return {
        "managed_p04": "INELIGIBLE", "inputs": inputs, "checks": checks, "control": cadence,
        "failed_checks": sorted(k for k, ok in checks.items() if not ok), "placement": valid,
        "four_cpu_mismatches": sorted(mismatches), "files": legacy["raw_file_sha256"],
        "outcomes": legacy["outcomes"], "interval": run["provider_phase_windows"]["sustained"],
    }


def preflights(root):
    names = ("a/optimized-smoke", "b/fixed-smoke")
    folder = root/"preflight"
    entries = [f for f in folder.rglob("*") if f.is_dir()]
    require(not folder.is_symlink() and not any(f.is_symlink() for f in entries)
            and {f.relative_to(folder).as_posix() for f in entries} == {"a", "b", *names},
            "unexpected preflight directory")
    rows = {name: preflight(folder/name) for name in names}
    a, b = rows.values()
    require(a["interval"]["end_ns"] < b["interval"]["start_ns"] and a["inputs"] == b["inputs"],
            "unmatched or reversed preflights")
    return {"status": "PASS" if not any(r["failed_checks"] for r in rows.values()) else "FAIL",
            "trials": rows, "managed_p04_credit": False, "go_enabled_by_default": False, "release": "BLOCKED"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="isolated study directory containing the preflight traces")
    summary = preflights(parser.parse_args().root)
    print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))
    raise SystemExit(int(summary["status"] != "PASS"))
