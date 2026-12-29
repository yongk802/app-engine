#!/usr/bin/env python3
"""Reconcile bounded authenticated discovery with the managed P04 recordings."""

import argparse
import gzip
import json
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import summarize_http3_periodic as periodic
from http3_dispatch_analysis import NS, require, stats
from summarize_http3_periodic import buffers, joint, read, receipt, study, verdict
from mcp_discovery import GATEWAY, MAX_BODY, VERSIONS

MCP = {"public_mcp:nginx", "public_mcp:client", "mcp_backhaul:nginx", "mcp_backhaul:engine"}
ARMS = ("control", "concurrent")


def periods(run):
    work = run["workload"]
    warmup, duration = work["warmup_s"], work["measure_s"]
    require((warmup, duration) in ((2, 20), (300, 1800)), "wrong discovery duration")
    return warmup, duration


def discovery(run):
    warmup, duration = periods(run)
    probe = run["mcp_discovery"]
    require(probe.keys() == {"versions", "origin_ns", "gateway", "rows", "closed"}
            and probe["versions"] == list(VERSIONS) and type(probe["closed"]) is bool,
            "unexpected discovery metadata")
    gateway, origin, rows = (probe[k] for k in ("gateway", "origin_ns", "rows"))
    require(type(origin) is int and 0 < origin <= run["queue_survey"]["origin_ns"] <= origin + NS//10,
            "discovery and sustained clocks disagree")
    require(isinstance(gateway, dict) and all((key == "unverified" or GATEWAY.fullmatch(key))
            and type(n) is int and n > 0 for key, n in gateway.items()), "unknown gateway receipt")
    require(isinstance(rows, list) and len(rows) == warmup + duration, "missing scheduled attempts")
    previous = origin
    for i, row in enumerate(rows):
        require(isinstance(row, list) and len(row) == 6, "unexpected discovery fields")
        index, version, start, end, status, size = row
        target = origin + NS*i + NS//4
        deadline = target + 3*NS//4
        require(all(type(n) is int for n in (index, version, start, end, size))
                and index == i and version == i % len(VERSIONS) and max(target, previous) <= start <= end
                and (status == "missed") == (start >= deadline), "wrong discovery schedule")
        if status in ("ok", "late"):
            require(0 < size <= MAX_BODY and (status == "ok") == (end <= deadline), "wrong response envelope")
        else:
            require(status in ("missed", "timeout", "transport", "invalid") and size == 0, "unexpected failure")
        previous = end

    def summary(records):
        ok = [r for r in records if r[4] == "ok"]
        counts = Counter(r[1] for r in ok)
        return {
            "scheduled": len(records), "outcomes": dict(Counter(r[4] for r in records)),
            "successes": {name: counts[j] for j, name in enumerate(VERSIONS)},
            "latency_ms": stats(r[3]-r[2] for r in ok),
            "from_target_ms": stats(r[3]-(origin+r[0]*NS+NS//4) for r in ok),
            "launch_delay_ms": stats(r[2]-(origin+r[0]*NS+NS//4) for r in records),
            "max_response_bytes": max(r[5] for r in records),
        }

    return {
        "warmup": summary(rows[:warmup]), "measured": summary(rows[warmup:]), "gateway": gateway,
        "checks": {"closed": probe["closed"], "delivery": all(r[4] == "ok" for r in rows),
                   "gateway": "unverified" not in gateway and sum(gateway.values()) == len(rows)},
    }


def provider_windows(run, rows):
    """Only credit intervals wholly inside a measured bin on the provider's wall clock."""
    warmup, duration = periods(run)
    base = run["provider_phase_windows"]["sustained"]["start_ns"] + warmup*NS
    engine = [r for r in rows if r["kind"] == "buffer" and r["provider"] == "asyncio_ssl"]
    return [
        buffers.meter_windows(engine, base+i*NS, base+min(i+300, duration)*NS)["asyncio_ssl"]["mcp_tls_total"]
        for i in range(0, duration, 300)
    ]


def socket_windows(run, scans):
    """Use the complete monotonic capture bracket, including both queue snapshots."""
    warmup, duration = periods(run)
    base = run["queue_survey"]["origin_ns"] + warmup*NS
    calls = [(r[2], r[3]) for r in run.get("mcp_discovery", {}).get("rows", [])[warmup:] if r[4] == "ok"]
    counts = {key: [0]*((duration+299)//300) for key in (
        "complete_in_call", "stable_in_call", "backlogged_in_call", "stable_backlog", "stable_adapter_mcp_tls_backlog",
    )}
    tls = 2*periodic.survey.q.INDEX["mcp_tls_total"]
    maxima = {hop: [0]*len(periodic.account.KERNEL) for hop in MCP}
    races = exposed = connected = 0
    for scan in scans:
        if "skip" in scan:
            continue
        left, *_, right = scan["time_ns"]
        sides = scan["kernel"]
        present = MCP & sides.keys()
        # Keep adverse evidence even on a race or an incomplete bracket, including warm-up.
        for hop in present:
            maxima[hop] = list(map(max, maxima[hop], sides[hop]))
        exposed += any(sides[k][4] > buffers.STREAM_LIMIT or sides[k][3] > buffers.ADAPTER_LIMIT for k in present)
        if left < base or right > base + duration*NS:
            continue
        races += int(scan["raced"] > 0)
        connected += bool(present)
        j = bisect_right(calls, (left, float("inf"))) - 1
        if (j < 0 or right > calls[j][1] or not periodic.analysis.complete(scan)
                or not (MCP | periodic.analysis.REQUIRED) <= sides.keys()
                or not all({2, 3} <= {s[0] for s in scan[side]["slots"]} for side in ("first", "last"))):
            continue
        i = (left - base)//(300*NS)
        if right > base + (i+1)*300*NS:
            continue
        counts["complete_in_call"][i] += 1
        counts["stable_in_call"][i] += int(scan["same"])
        backlog = any(sides[k][1] or sides[k][3] for k in MCP)
        counts["backlogged_in_call"][i] += backlog
        if backlog and scan["same"]:
            counts["stable_backlog"][i] += 1
            state = scan["first"]
            if state["levels"][tls] and any(sum(slot[1:5]) for slot in state["slots"]):
                counts["stable_adapter_mcp_tls_backlog"][i] += 1
    return {**counts, "raced": races, "counterexamples": exposed, "with_mcp_endpoints": connected,
            "all_scans_peak_by_field": {k: dict(zip(periodic.account.KERNEL, v, strict=True))
                                         for k, v in maxima.items()}}


def evidence(run, engine, sockets):
    enabled = "mcp_discovery" in run
    _, duration = periods(run)
    expected = (duration+299)//300
    counts = sockets["complete_in_call"]
    report = discovery(run) if enabled else {"checks": {}}
    report["checks"].update(
        engine=(len(engine) == expected and all(
            w["windows"] and (w["changes"] > 0) is enabled and (w["peak_all_owners_bytes"] > 0) is enabled
            for w in engine)),
        limits=(sockets["counterexamples"] == 0),
        overlap=(len(counts) == expected and ((duration == 20 or min(counts) > 0) if enabled
                                              else sockets["with_mcp_endpoints"] == 0)),
    )
    return {**report, "engine_tls": engine, "sockets": sockets, "enabled": enabled}


def check_run(path, *, revision, reference):
    require(path.parent.name in ARMS and periodic.profile_for(path.name)[0] == "fixed", "unexpected profile")
    run = read(path/"run.json")
    require("source_run_sha256" in run and receipt.verified(run, reference["certificate"]),
            "expected a verified, redacted receipt")
    result = periodic.replay(path, revision=revision, with_mcp=path.parent.name == "concurrent")
    engine = provider_windows(run, buffers.load_prefixed(path, "engine-provider"))
    with gzip.open(path/periodic.survey.FILE, "rt") as stream:
        sockets = socket_windows(run, (json.loads(line) for line in stream))
    result["mcp"] = evidence(run, engine, sockets)
    return result


def order(root, *, smoke_only=False):
    def folders(parent):
        entries = list(parent.iterdir())
        require(all(p.is_dir() and not p.is_symlink() for p in entries), "unexpected archive entry")
        return {p.name for p in entries}

    require(folders(root) == set(ARMS), "expected both arms")
    found = {arm+"/"+name for arm in ARMS for name in folders(root/arm)}
    sequence = []
    for label in (["fixed-smoke"] if smoke_only else ["fixed-smoke", "fixed"]):
        for arm in ARMS:
            name = arm+"/"+label
            sequence.append(name)
            if name+"-2" in found:
                sequence.append(name+"-2")
    require(found == set(sequence), "missing, additional or out-of-order guests")
    return sequence


def verdicts(trials, matched):
    valid = bool(trials and matched and all(matched.values()))
    previous = {k: t["failed_checks"] for k, t in trials.items()}
    fixed = {k: t["periodic"]["failed_checks"] for k, t in trials.items()}
    mcp = {k: sorted("mcp_"+key for key, ok in t["mcp"]["checks"].items() if not ok)
           for k, t in trials.items()}
    failed = {k: previous[k]+fixed[k]+mcp[k] for k in trials}
    return {
        "original_periodic": verdict(valid and all("joint_measurement" not in f for f in previous.values())),
        "other_checks": verdict(valid and all(not set(f)-{"joint_measurement"} for f in previous.values())),
        "fixed_periodic": verdict(valid and not any(fixed.values())),
        "mcp_checks": verdict(valid and not any(mcp.values())), "failed_checks_by_guest": failed,
        "experiment": verdict(valid and not any(failed.values())),
        "release": "BLOCKED", "go_enabled_by_default": False,
    }


def comparison(root, *, revision, smoke_only=False):
    source = root.parent/study.PRIOR
    require(joint.digest(source) == study.SHA256, "changed managed control")
    reference = read(source)["trials"]["on-1"]
    names = order(root, smoke_only=smoke_only)
    trials = {k: check_run(root/k, revision=revision, reference=reference) for k in names}
    base = {**reference, "certificate": receipt.identity(reference["certificate"])}
    matched = periodic.comparable(trials, base, is_full=lambda k: periodic.profile_for(Path(k).name)[1])
    report = {
        "measured_revision": revision, "reference_sha256": study.SHA256, "order": names,
        "preflight_only": smoke_only, "trials": trials, "matched": matched, **verdicts(trials, matched),
    }
    if smoke_only:
        report["original_periodic"] = "UNMEASURED"
    elif all(matched.values()):
        a, b = trials["control/fixed"], trials["concurrent/fixed"]
        report["first_pair"] = {"latency": study.prior.contrast(a, b), "resources": study.resources(a, b)}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--revision", required=True, help="commit of the clean measurement worktree")
    parser.add_argument("--smoke-only", action="store_true", help="require only the two preflights")
    args = parser.parse_args()
    report = comparison(args.root, revision=args.revision, smoke_only=args.smoke_only)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    raise SystemExit(0 if report["experiment"] == "PASS" else 1)
