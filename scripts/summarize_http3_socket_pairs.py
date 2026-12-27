#!/usr/bin/env python3
"""Replay paired private TCP observations separately from the five-run scheduling series."""
import argparse
import json
import random
from pathlib import Path

import http3_dispatch_analysis as timing
import http3_dispatch_scheduling as scheduling
import summarize_http3_backpressure as baseline
import summarize_http3_dispatch as series
import summarize_http3_joint_memory as joint
import summarize_http3_live_buffers as buffers
import summarize_http3_producer_queues as eager
from http3_dispatch_analysis import require, stats


def sequence(rows):
    numbered = sorted((r[7], r[6]) for r in rows if len(r) == 8)
    require(numbered, "no numbered sockets")
    rng = random.Random(20261227)
    for i in range(0, len(numbered), 2):
        flag = rng.getrandbits(1)
        expected = [(i+1, flag), (i+2, 1-flag)]
        require(numbered[i:i+2] == expected[:len(numbered)-i], "socket assignment changed")
    require(all(len(r) == 8 or (len(r) == 7 and r[6] == 0) for r in rows), "unexpected unassigned socket")
    return len(numbered)


def interval(work):
    start, length, step = work["warmup_s"], work["measure_s"], work["sample_s"]
    require((start, length, step) in ((5, 120, 5), (300, 1800, 5)), "unregistered socket window")
    return start, start+length


def observations(events, engine, edge, start, end):
    numbered = {}
    for r in events:
        if r["op"] == "sse" or r["outcome"] != "ok":
            continue
        t = r["dispatch_ns"]
        s = t["span"]
        eng = engine.pop(s[4])
        ticks, extra = timing.timeline(t, eng[:7], edge.pop((s[0], s[4])))
        if r["op"] == "upload":
            require(len(eng) == 7, "upload altered")
            continue
        require(len(eng) == 8 and s[3] > s[2], "expected a fresh private handshake and assigned short")
        phases = timing.durations(t["start"], ticks)
        if start <= r["start_s"] < end:
            numbered[eng[7]] = {
                "due": t["due"], "bin": int(r["start_s"]) - start,
                "lane": r["lane"], "enabled": eng[6], "unsent": eng[5], "when": s[7],
                "private_body": phases["private_body"], "edge_read": extra["edge_read"],
                "asgi_write": extra["asgi_body_send"], "managed_body": extra["httpx_first_chunk"],
                "headers": extra["client_headers"], "elapsed": t["end"]-t["start"],
            }
    return numbered


def group(rows):
    return {"n": len(rows), "positive_unsent": sum(r["unsent"] > 0 for r in rows),
            "private_body_at_least_30_ms": sum(r["private_body"] >= 30_000_000 for r in rows),
            "ms": {k: stats(r[k] for r in rows) for k in
                   ("private_body", "edge_read", "asgi_write", "managed_body", "headers", "elapsed")}}


def effects(numbered):
    selected = []
    for i, a in numbered.items():
        if i % 2 and i+1 in numbered:
            b = numbered[i+1]
            require(a["when"] <= b["when"] and a["enabled"] != b["enabled"], "bad pair order")
            selected.append((b, a) if a["enabled"] else (a, b))
    return {
        "paired": len(selected), "other_measured": len(numbered) - 2*len(selected),
        "same_lane": sum(a["lane"] == b["lane"] for a, b in selected),
        "same_deadline": sum(a["due"] == b["due"] for a, b in selected),
        "start_separation_ms": stats(abs(a["when"]-b["when"]) for a, b in selected),
        "default_minus_enabled_ms": {k: stats(a[k]-b[k] for a, b in selected)
                                     for k in ("private_body", "headers", "elapsed")},
        "faster_private_body_with_nodelay": sum(b["private_body"] < a["private_body"] for a, b in selected),
    }


def stratify(rows, waits):
    def observed(r):
        wait = waits[r["bin"]]
        return "unknown" if wait is None else "high" if wait >= scheduling.WAIT else "low"

    return {f"{key}/{label}": group([r for r in rows if r["enabled"] == bit and observed(r) == label])
            for bit, key in enumerate(("default", "nodelay")) for label in ("low", "high", "unknown")}


def summarize(path):
    run = json.loads((path / "run.json").read_text())
    build = json.loads((path / "queue-build.json").read_text())
    work = run["workload"]
    start, end = interval(work)
    require(run["dispatch"]["placement"] == "paired" and run["dispatch"]["timing_header"], "not a paired trial")
    summary = baseline.observed(path)
    events = buffers.load_prefixed(path, "sustained")
    epoch = timing.schedule_origin(events, end)
    vm = buffers.load_prefixed(path, "dispatch-vm")
    audit = scheduling.audit(vm, "shared", epoch+start*timing.NS, epoch+end*timing.NS)
    engine = timing.body_index(buffers.load_prefixed(path, "dispatch-engine"))
    edge, ties = timing.edge_index(events, buffers.load_prefixed(path, "dispatch-edge"))
    assigned = sequence(engine.values())
    numbered = observations(events, engine, edge, start, end)
    rows = list(numbered.values())
    split = {f"{lane}/{arm}": group([r for r in rows if r["lane"] == lane and r["enabled"] == flag])
             for lane in timing.LANES for flag, arm in enumerate(("default", "nodelay"))}
    report = {k: summary[k] for k in ("workload", "environment", "outcomes", "loss", "edge_resources",
                                     "private_sockets", "managed_transport_policy", "release", "fixture_sha256",
                                     "credit_fixture_sha256", "reservation", "server_coverage")}
    checks = {**summary["checks"], "clean_build": eager.build_ok(run, build),
              "queue_activity_and_drain": joint.verify_peaks(path, summary, new_gauges=True),
              "complete": len(rows) == (end-start)*20 and all(g["n"] for g in split.values()),
              "placement": not audit["mismatches"] and audit["max_gap_ms"] <= 2000}
    checks.update(joint.joint_trial(path, run, report, 0))
    if start == joint.START:
        checks.update(series.long_checks(path, report, summary))
        loop, host = (buffers.load_prefixed(path, name) for name in ("dispatch-loop", "dispatch-host"))
        context = scheduling.summarize(events, run["dispatch"], vm, loop, host, epoch, start, end)
        report["timing_context"] = context
        checks["pulse_coverage"] = all(s["bracketed"] for s in context["timers"].values())
        counters, _ = scheduling.counter_bins(vm, epoch + start*timing.NS, end-start)
        report["by_start_second"] = stratify(rows, counters["engine_wait"])
    return {
        **report, "checks": checks, "placement": audit, "certificate": run["certificate"], "build": build,
        "resolved_edge_timestamps": ties,
        "assigned_including_preflight_and_drain": assigned, "arms": split, "paired": effects(numbered),
        "raw_file_sha256": series.raw_hashes(path, summary, (*series.PULSES, *series.BODIES)),
        "diagnostic_only": True, "go_default": "off", "full_P04": "BLOCKED",
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    result = summarize(cli.parse_args().root)
    print(json.dumps(result, sort_keys=True, indent=2))
    raise SystemExit(0 if all(result["checks"].values()) else 1)
