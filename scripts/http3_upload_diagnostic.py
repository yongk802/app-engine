"""Collect a replayable upload diagnostic, explicitly outside full P04 qualification."""
import argparse
import gzip
import json
import sys
from itertools import pairwise
from pathlib import Path
from statistics import median

import http3_client_placement as placement
import http3_periodic_proof as proof
import http3_upload_trace as trace
import summarize_http3_p04 as qualification
from http3_dispatch_analysis import require
from http3_periodic_proof import p

DURATION_GATE = "sustained_rss_and_offered_work"
PRIOR = p.study.prior
POLICY = qualification.study


def expected_workload():
    return {**POLICY.reference(qualification.REFERENCE)["workload"], "measure_s": 1200}


def identify(run, *, preflight=False):
    mode = run.get("upload_diagnostic")
    periodic = mode == "fixed"
    expected = expected_workload()
    if preflight:
        expected.update(warmup_s=2, measure_s=20, sample_s=0.5)
    require(mode in ("fixed", "control") and ("queue_survey" in run) == periodic
            and "mcp_discovery" not in run and "mcp_queue_profile" not in run
            and run["queue_changes"]["fast"] is True and run["workload"] == expected,
            "wrong upload diagnostic or workload")
    if periodic:
        survey = run["queue_survey"]
        require(survey["profile"] == "periodic" and survey["step_ns"] == trace.PERIOD,
                "wrong diagnostic reader")
    return periodic


def status(checks):
    # A diagnostic never satisfies the original duration check. Leave it intact.
    require(checks.get(DURATION_GATE) is False, "unexpected full-duration eligibility")
    missed = {k for k, v in checks.items() if v is not True}
    return {"managed_p04": "INELIGIBLE", "failed_checks": sorted(missed),
            "diagnostic_failures": sorted(missed-{DURATION_GATE})}


def encode(entry):
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def save(path, entry):
    encoded = encode(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as target, gzip.GzipFile(filename="", mode="wb", fileobj=target, mtime=0) as zipped:
        zipped.write(encoded)


def read(path):
    with gzip.open(path) as source:
        return json.load(source)


def identity(path, run, *, isolate_client=False):
    trusted = POLICY.reference(qualification.REFERENCE)
    expected = p.dispatch.environment(trusted)
    build = placement if isolate_client else qualification
    isolation = placement.ISOLATION if isolate_client else POLICY.ISOLATION
    if isolate_client:
        expected["logical_cpus_in_affinity"] = 5
    qualification.check_helpers(run)
    require("source_run_sha256" in run and p.receipt.verified(run, trusted["certificate"])
            and p.joint.digest(path/"isolation.json") == isolation
            and p.joint.digest(path/"queue-build.json") == build.BUILD
            and run["environment"]["declared_vm"]["LAB_REVISION"] == build.REVISION
            and PRIOR.eager.build_ok(run, p.read(path/"queue-build.json"))
            and run["fixture_sha256"] == trusted["fixture_sha256"]
            and run["mcp_gateway_preflight"] == trusted["gateway"]
            and p.dispatch.environment(run) == expected
            and p.read(path/"guest.json") == {"status": 0} and run["status"] == "collected",
            "incompatible or unverified private trial")
    return {
        "revision": build.REVISION, "build_sha256": build.BUILD,
        "isolation_sha256": isolation, "environment": p.dispatch.environment(run),
        "gateway": run["mcp_gateway_preflight"], "certificate": run["certificate"],
        "workload": run["workload"], "fixture_sha256": run["fixture_sha256"],
        "credit_fixture_sha256": run["credit_fixture_sha256"],
    }


def memory(rows):
    """A four-bin diagnostic only. Never manufacture a six-bin P04 result."""
    period = p.joint.selected(rows, 300, 1500)
    bins = [p.joint.selected(period, t, t + 300) for t in range(300, 1500, 300)]
    stamps = [300, *(r["elapsed_s"] for r in period), 1500]
    gaps = [b - a for a, b in pairwise(stamps)]
    valid = (all(bins) and min(gaps) >= 0 and max(gaps) <= 10
             and all(r["roles"].keys() == set(p.joint.COMPONENTS) and all(
                 group and all(v["rss_bytes"] > 0 for v in group) for group in r["roles"].values()
             ) for r in period))
    roles = {}
    if valid:
        for name in (*p.joint.COMPONENTS, "sum"):
            medians = [median(p.joint.rss(r, name) for r in block) for block in bins]
            first, last = medians[0], medians[-1]
            limit = max(p.joint.RSS_GROWTH_FLOOR, first * 0.05)
            roles[name] = {"first": first, "last": last, "medians": medians, "growth": last - first,
                           "limit": limit, "passed": last - first <= limit}
    return {"observations": len(period), "bin_samples": list(map(len, bins)), "coverage": valid,
            "max_gap_s": max(gaps), "roles": roles, "passed": valid and all(v["passed"] for v in roles.values())}


def dispatch_checks(path, run, state, events, isolate_client):
    checks = p.dispatch.diagnostic(path, run, state, events, profile="private")
    rows = p.buffers.load_prefixed(path, "dispatch-vm")
    if not isolate_client:
        masks = [row[6] for row in rows if len(row) == 7]
        checks["whole_run_masks"] = bool(masks) and all(p.dispatch.scheduling.placed(m, "private") for m in masks)
        return checks, {}
    # The frozen layout requires a co-located client. Report that comparison
    # independently and audit the original coverage rule with the new masks.
    original = state["timing_context"]["placement"]
    common = {key: val for key, val in checks.items() if key != "placement"}
    current = placement.audit(run, rows, events)
    common["isolated_placement"] = (current["passed"] and checks["placement"] is False
                                    and original["mismatches"] == original["observations"] > 0
                                    and original["max_gap_ms"] <= 2000)
    return common, {"client_placement": current, "four_cpu_placement": original}


def collect(path: Path, *, isolate_client=False):
    """Replay security, queue, schedule and delivery independently of duration eligibility."""
    require(not path.is_symlink() and POLICY.locked_inputs() == POLICY.FROZEN, "unverified archive or methods")
    run = p.read(path/"run.json")
    fixed = identify(run)
    require(path.name == ("fixed" if fixed else "optimized"), "mislabelled diagnostic arm")
    inputs = identity(path, run, isolate_client=isolate_client)
    base = p.dispatch.baseline.observed(path)
    checks = dict(base["checks"])
    hashes = PRIOR.files(path, base["raw_file_sha256"])
    require(len(hashes) == 44+int(fixed), "unexpected diagnostic archive")
    state = {}
    checks.update(p.joint.joint_trial(path, run, state, 0, repetitions=0))
    queues, ledger = p.study.account(path, run)
    checks.update(ledger)
    legacy = p.buffers.load_prefixed(path, "sustained-joint")
    cadence = proof.control(path, run)
    checks["queue_activity_and_drain"] = p.joint.verify_peaks(path, base, new_gauges=True)
    checks["socket_policy"] = PRIOR.tcp.socket_policy(run["tcp_nodelay"], enabled=True)
    serial = PRIOR.tcp.serial(path, 0)
    checks["serial_cancel"] = serial["both"]["count"] == 2
    readings = memory(p.buffers.load_prefixed(path, "sustained-resources"))
    require(base["resources"] == {"status": "insufficient_duration", "sample_count": readings["observations"]},
            "diagnostic resource coverage differs")
    checks["rss_diagnostic"] = readings["passed"]
    events = p.buffers.load_prefixed(path, "sustained")
    dispatch, details = dispatch_checks(path, run, state, events, isolate_client)
    checks.update(dispatch)
    checks["offered_diagnostic"] = all(
        lane["short"]["offered"] == 12000 and lane["upload"]["offered"] == 240 and lane["sse"]["offered"] > 0
        and lane["observed_sse"]["peak"] == 8 for lane in base["sustained"].values())
    evidence = trace.extract(path, run=run, events=events, legacy=legacy)
    sample = trace.describe(evidence)
    checks["delivery"] = sample["clean"] and not base["outcomes"]["all_failures"]
    for lane, measured in sample["lanes"].items():
        canonical = base["sustained"][lane]["upload"]
        require(all(measured["latency_ms"][k] == v for k, v in canonical["latency_ms"].items())
                and measured["offered"] == canonical["offered"]
                and measured["success"] == canonical["completed_ok"], "upload latency recount differs")
    observation = None
    if fixed:
        # No 1,800 s judgment here. Still screen every available reading for adverse evidence.
        observation = p.periodic(path, run, legacy, full=False)
        checks["periodic_integrity"] = proof.calibrated(run) and not observation["failed_checks"]
    return {
        **details, "inputs": inputs, "source_run_sha256": run["source_run_sha256"], "files": hashes,
        "interval": run["provider_phase_windows"]["sustained"], "checks": checks, **status(checks),
        "cost": p.costs(path, run, legacy)["overall"], "outcomes": base["outcomes"],
        "loss": base["loss"]["sustained"], "serial_cancel": serial["both"], "rss": readings,
        "duration_check": base["resources"],
        "lanes": base["sustained"], "legacy": p.periods.diagnosis(legacy, 300, 1200), "control": cadence,
        "queue_peak": queues["terminal"]["peak"], "exact": queues["measured"],
        "observer": observation["whole_run"] if observation else None, "trace": evidence,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="scrubbed fixed or optimized guest directory")
    parser.add_argument("output", type=Path, help="new compact .json.gz evidence path")
    parser.add_argument("--isolate-client", action="store_true", help="verify the dedicated fifth guest CPU")
    args = parser.parse_args(argv)
    entry = collect(args.archive, isolate_client=True) if args.isolate_client else collect(args.archive)
    save(args.output, entry)
    # JSON object names are strings, including the integer keys of HTTP status histograms.
    # Compare all decompressed bytes to the original encoding before accepting the archive.
    with gzip.open(args.output) as stream:
        require(stream.read() == encode(entry), "saved diagnostic changed")
    print(json.dumps({"diagnostic_failures": entry["diagnostic_failures"], "managed_p04": entry["managed_p04"]}))
    return int(bool(entry["diagnostic_failures"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, TypeError, IndexError, KeyError, EOFError, ArithmeticError) as err:
        print(f"Unverified upload diagnostic ({type(err).__name__})", file=sys.stderr)
        raise SystemExit(2) from None
