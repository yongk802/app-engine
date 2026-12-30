"""Replay one private observer-cost guest. No P04 or registered upload credit."""
import argparse
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path

import http3_upload_diagnostic as diag
from http3_dispatch_analysis import LANES, LOCAL, NS, STEP, require, schedule_origin
from http3_periodic_proof import p
import queue_build

REVISION = "929009dd934dc02292fd53919238b19abf6e66f0"
VARIANTS = ("control", "stream", "tls", "both")
MASKS = {"engine": 8, "edge": 2, "app": 4, "sampler": 1, "client": 16, "nginx": 1, "heartbeat": 1}
PHASES = {*p.dispatch.baseline.policy.CAPACITY_MODES, *p.study.PHASES}
LAYOUT = {"placement", "private_guest", "whole_run_masks"}
LIMITS = {"managed_p04": "INELIGIBLE", "registered_upload_credit": False,
          "go_enabled_by_default": False, "release": "BLOCKED"}


def identity(path, run, variant, edge, client):
    reference = diag.POLICY.reference(diag.qualification.REFERENCE)
    queue_build.confirm_instrument(path, run, (variant, "fixed"))
    build = queue_build.read_receipt(path/"queue-build.json")
    require(variant in VARIANTS and edge != client and run["edge_sha256"] == edge and run["client_sha256"] == client
            and run["environment"]["declared_vm"]["LAB_REVISION"] == REVISION
            and diag.PRIOR.eager.build_ok(run, build), "unexpected pinned build")
    expected = dict(p.dispatch.environment(reference), logical_cpus_in_affinity=5)
    isolation = dict(reference["isolation"], vcpus=5, instrument_cost={"variant": variant, "reader": "fixed"})
    require(queue_build.read_receipt(path/"isolation.json") == isolation
            and queue_build.read_receipt(path/"guest.json") == {"status": 0}
            and run["profile"] == "go-h3-h2-lab" and run["status"] == "collected"
            and p.dispatch.environment(run) == expected and p.receipt.verified(run, reference["certificate"])
            and run["fixture_sha256"] == reference["fixture_sha256"]
            and run["mcp_gateway_preflight"] == reference["gateway"], "unexpected guest identity")
    diag.qualification.check_helpers(run)
    long = dict(reference["workload"], measure_s=1200)
    short = dict(long, warmup_s=2, measure_s=20, sample_s=0.5)
    require(run["workload"] == short or (run["workload"] == long and variant in ("control", "both")),
            "unexpected observer schedule")
    require(not {"mcp_discovery", "mcp_queue_profile", "direct_scan_calibration"} & run.keys()
            and run["queue_changes"]["fast"] is True and run["queue_survey"]["profile"] == "periodic"
            and run["queue_survey"]["step_ns"] == diag.trace.PERIOD, "wrong reader")
    # Existing trace readers derive filenames from the phase keys.
    windows = run["provider_phase_windows"]
    require(windows.keys() == PHASES and all(
        w.keys() == {"start_ns", "end_ns"} and all(type(v) is int for v in w.values())
        and 0 < w["start_ns"] < w["end_ns"] for w in windows.values()), "unexpected guest phase")
    return "short" if run["workload"] == short else "long"


def placement(run, rows, left, right):
    """The fifth CPU must really carry every client thread, including warm-up."""
    settings = run["dispatch"]
    starts = settings["client_start_masks"]
    declared = {"placement": "private", "engine": [3], "app": [2], "edge": [1], "other": [0], "client": [4]}

    def valid(values, expected):
        return isinstance(values, list) and bool(values) and all(type(v) is int and v == expected for v in values)

    startup = (starts.keys() == PHASES == run["provider_phase_windows"].keys()
               and all(valid(v, 16) for v in starts.values()) and all(settings[k] == v for k, v in declared.items()))
    require(all(len(r) in (6, 7) for r in rows), "invalid sampler record")
    audits = [(r[0], r[6]) for r in rows if len(r) == 7]
    failures = sum(m.keys() != MASKS.keys() or any(not valid(m[k], v) for k, v in MASKS.items()) for _, m in audits)
    stamps = [t for t, _ in audits if left <= t < right]
    gaps = [b-a for a, b in pairwise([left, *stamps, right])]
    return {"passed": startup and not failures and bool(stamps) and min(gaps) >= 0 and max(gaps) <= 2*NS,
            "startup": startup, "masks": MASKS, "observations": len(audits), "mismatches": failures,
            "within_schedule": len(stamps), "max_gap_ns": max(gaps)}


def counts(raw):
    """Keep errors countable without copying arbitrary client strings into the receipt."""
    return {**{k: raw.get(k, 0) for k in ("ok", *sorted(LOCAL))},
            "other": sum(v for k, v in raw.items() if k not in LOCAL and k != "ok")}


def delivery(events, groups, start, end):
    """Use the original by-start latency quantiles and retain by-due accounting too."""
    policy = p.dispatch.baseline.policy
    lanes = {lane: {} for lane in LANES}
    for lane in LANES:
        for op in (*STEP, "sse"):
            rows = [r for r in events if r["lane"] == lane and r["op"] == op]
            if not rows:
                continue
            measured = policy.workload(rows, start, end)
            record = {k: measured[k] for k in ("offered", "completed_ok", "latency_ms")}
            record["all"] = counts(Counter(r["outcome"] for r in rows))
            record["by_start"] = counts(measured["outcomes"])
            if op in STEP:
                group = groups[f"{lane}/{op}"]
                require(measured["outcomes"] == group["outcomes_by_start"], "worker recount differs")
                record["by_due"] = counts(group["outcomes_by_due"])
            else:
                record["observed_sse"] = policy.concurrency(rows, start, end)
            # The pinned client verifies the full digest / every indexed 8 KiB frame
            # before returning ok. These are logical payloads, never wire bytes.
            if op in ("upload", "sse"):
                record["verified_payload_bytes"] = record["completed_ok"] * (1048576 if op == "upload" else 24*8192)
            lanes[lane][op] = record
    return lanes


def integrity(events, lanes):
    for r in events:
        if r["lane"] not in LANES or not 0 <= r["start_s"] <= r["end_s"] < math.inf:
            return False
        if r["outcome"] == "ok":
            if not p.dispatch.baseline.negotiated(r):
                return False
            if r["op"] == "sse" and not r["start_s"] <= r["first_event_s"] <= r["end_s"]:
                return False
    return all(group["sse"]["observed_sse"]["peak"] == 8
               and all(group[op]["completed_ok"] > 0 for op in (*STEP, "sse")) for group in lanes.values())


def cost(resources, pulses, loops, events, origin, epoch, work, hz):
    """Resource samples start at launch. Offers and engine timers use the client epoch."""
    left = work["warmup_s"]
    right = left+work["measure_s"]
    result = p.periods.cost(pulses, resources, events, origin/NS, left, right, hz)
    samples = p.joint.selected(resources, left, right)
    beats = [v for v in pulses if left <= v["monotonic_s"]-origin/NS < right]
    server = [r["elapsed_s"] for r in samples]
    guest = [r["monotonic_s"]-origin/NS for r in beats]
    for stamps, interval in ((server, work["sample_s"]), (guest, 2)):
        require(max(b-a for a, b in pairwise([left, *stamps, right])) <= 2*interval, "CPU coverage gap")
    require(all(r["roles"].keys() == set(p.joint.COMPONENTS) for r in samples)
            and not any(v["oom_kills"] for v in pulses), "incomplete server or OOM")
    for role in p.joint.COMPONENTS:
        groups = [r["roles"][role] for r in samples]
        require(all(group and all(x["rss_bytes"] > 0 and x["cpu_ticks"] >= 0 for x in group) for group in groups)
                and all(all(x["cpu_ticks"] <= y["cpu_ticks"] for x, y in zip(a, b, strict=True))
                        for a, b in pairwise(groups)), "server counter reset")
    engine = [sum(v["cpu_ticks"] for v in r["roles"]["engine"]) for r in samples]
    engine_cpu = (engine[-1]-engine[0])/hz/(server[-1]-server[0])
    callbacks = [row for row in loops if epoch+left*NS <= row[0] < epoch+right*NS]
    require(len(callbacks) > 1 and all(a[0] < b[0] and 0 <= a[2] <= b[2] for a, b in pairwise(callbacks)),
            "engine thread counter reset")
    thread_ns = callbacks[-1][0]-callbacks[0][0]
    thread_cpu = (callbacks[-1][2]-callbacks[0][2])/thread_ns
    require(0 < thread_cpu <= 1.01 and 0 < engine_cpu <= result["server_cpu_cores"]+1e-6 <= 5.01
            and 0 < result["guest_cpu_cores"] <= 5.01, "invalid CPU or callback interval")
    return {**result, "engine_cpu_cores": round(engine_cpu, 6), "server_sample_bounds_s": [server[0], server[-1]],
            "guest_sample_bounds_s": [guest[0], guest[-1]], "client_offset_ns": epoch-origin,
            "engine_thread_cores": round(thread_cpu, 6), "engine_thread_window_ns": thread_ns,
            "engine_callbacks": len(callbacks), "late_threshold_ns": p.dispatch.scheduling.PERIOD,
            "late_engine_callbacks": sum(t >= p.dispatch.scheduling.PERIOD for _, t, _ in callbacks)}


def status(checks, events):
    failed = {key for key, passed in checks.items() if passed is not True}
    losses = [r for r in events if r["outcome"] != "ok"]
    if losses and failed == {"completed_with_verified_tls"} and all(
            r["op"] == "short" and r["outcome"] in LOCAL for r in losses):
        return "SHORT_MISSES"
    return "FAIL" if failed or losses else "OBSERVED"


def diagnostic_checks(replay, profile):
    """Require the expected four-CPU and duration mismatches. Keep all other failures."""
    expected = LAYOUT | ({"duration", diag.DURATION_GATE} if profile == "long" else set())
    require(expected <= set(replay["failed_checks"]), "unexpected historical eligibility")
    return {k: v for k, v in replay["checks"].items() if k not in expected}


def collect(path, variant, edge, client):
    require(not path.is_symlink() and path.is_dir() and diag.POLICY.locked_inputs() == diag.POLICY.FROZEN,
            "unexpected input or scoring code")
    files = list(path.iterdir())
    require(len(files) == 45 and all(not f.is_symlink() and f.is_file() for f in files), "unexpected files")
    run = queue_build.read_receipt(path/"run.json")
    profile = identity(path, run, variant, edge, client)
    # Both schedules are shorter than P04. Keep every original mismatch visible.
    capture = diag.qualification._Capture(path, fixed=True, full=False)
    replay = p.study.replay(capture, changed=True, full=False, revision=REVISION, survey=True)
    checks = diagnostic_checks(replay, profile)
    checks["release_time"] = 0 < run["release"]["elapsed_ms"] <= 10000
    work = run["workload"]
    start, end = work["warmup_s"], work["warmup_s"]+work["measure_s"]
    events = p.buffers.load_prefixed(path, "sustained")
    epoch = schedule_origin(events, end)
    legacy = p.buffers.load_prefixed(path, "sustained-joint")
    origin = p.analysis.ledger.origin(legacy)
    interval = run["provider_phase_windows"]["sustained"]
    checks["client_interval"] = 0 <= epoch-origin <= interval["end_ns"]-interval["start_ns"]-end*NS
    audit = placement(run, p.buffers.load_prefixed(path, "dispatch-vm"), epoch, epoch+end*NS)
    timing = replay["timing_context"]
    measured = timing["placement"]
    checks["isolated_placement"] = (audit["passed"] and measured["mismatches"] == measured["observations"] > 0
                                    and measured["max_gap_ms"] <= 2000)
    lanes = delivery(events, replay["analysis"]["groups"], start, end)
    checks["integrity"] = integrity(events, lanes)
    periodic = p.periodic(path, run, legacy, full=False)
    checks["periodic"] = diag.proof.calibrated(run) and not periodic["failed_checks"]
    coverage = {k: periodic["measurement"][k] for k in ("first_s", "last_s", "max_gap_s", "observations")}
    checks["periodic_coverage"] = coverage["first_s"] <= start+1 and coverage["last_s"] >= end-1
    resources = p.buffers.load_prefixed(path, "sustained-resources")
    memory = diag.memory(resources) if profile == "long" else None
    if memory is not None:
        checks["rss_diagnostic"] = memory["passed"]
    pulses, loops = (p.buffers.load_prefixed(path, k) for k in ("observer-heartbeat", "dispatch-loop"))
    cpu = cost(resources, pulses, loops, events, origin, epoch, work, run["environment"]["clock_ticks_per_second"])
    return {
        **LIMITS, "status": status(checks, events), "variant": variant, "profile": profile, "revision": REVISION,
        "edge_sha256": edge, "client_sha256": client, "run_sha256": replay["raw_file_sha256"]["run.json"],
        "files_sha256": diag.POLICY.sha_table(replay["raw_file_sha256"]), "checks": checks,
        "legacy_failed_checks": replay["failed_checks"], "placement": audit, "host": p.joint.host_context(path),
        "interval": interval, "lanes": lanes, "cost": cpu, "engine_loop": timing["timers"]["loop"], "rss": memory,
        "observer": periodic["whole_run"], "observer_checks": periodic["checks"], "observer_coverage": coverage,
        "cadence": diag.proof.control(path, run),
        "queue_peak": replay["queue_changes"]["terminal"]["peak"], "release_ms": run["release"]["elapsed_ms"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guest", type=Path)
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    parser.add_argument("--edge-sha256", required=True)
    parser.add_argument("--client-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = collect(args.guest, args.variant, args.edge_sha256, args.client_sha256)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError, EOFError) as exc:
        print(json.dumps({**LIMITS, "status": "FAIL", "error": type(exc).__name__}))
        return 2
    return int(result["status"] == "FAIL")


if __name__ == "__main__":
    raise SystemExit(main())
