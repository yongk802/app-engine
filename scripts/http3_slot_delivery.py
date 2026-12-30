#!/usr/bin/env python3
"""Recount one private slot diagnostic. No qualification, series edits or recovery claims."""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
import gzip
import hashlib
from itertools import pairwise
import json
import math
from operator import itemgetter
from pathlib import Path
import re
import zlib

import http3_dispatch_analysis as timing
import http3_dispatch_scheduling as scheduling
import http3_queue_accounting as ledger
import summarize_http3_backpressure as policy
from http3_dispatch_analysis import FULL, LANES, LATE, LOCAL, NS, SLOTS, STEP, ordered, require, stats
from http3_private_backhaul import socket_policy
from summarize_http3_resource_policy import CAPACITY_MODES, capacity, concurrency, quantiles
from summarize_http3_private_tcp import PINNED

OLD, NEW = "dispatch_ns", "short_slot_wait_v1_ns"
STAMPS = ("due", "wake", "wait", "admission", "start", "send", "receive", "body", "timeout", "end")
COLUMNS = (*STAMPS, "elapsed_ns", "client_end_ns", "outcome", "visible_at_wake")
ERRORS = {"timeout", "transport", "request", "negotiation", "status"}
SPECIFIC = {"short": {"short_integrity"}, "upload": {"upload_integrity"},
            "sse": {"media_type", "stream_integrity", "stream_incomplete"}}
BRIDGE_NS = 1_000_000  # same Go-to-Linux clock tolerance as check_tick
REVISION = "9589f65c40949a3ed2d305f96f1dba2dc4c067bd"
EDGE = "4d6302363a4c1a631999e2d9a48c72a7b9f7cd4a92f8265f6a55332739fb5380"
CLIENT = {"control": "9194aa734443a224cda83d4fb3b2b7c35b7763a64a7c17339eb6d4aecc7491eb",
          "wait": "c817f91cd7e90d461202391ab42940fbf28f17347cd24441ea8b89a14f1f4d7b"}
IMAGE = "sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff"
PHASES = {*CAPACITY_MODES, "pressure-h2", "pressure-h3", "pressure-aggregate", "pressure-duplex", "sustained"}
MASKS = {"engine": 8, "edge": 2, "app": 4, "client": 16, "sampler": 1, "heartbeat": 1, "nginx": 1}
SAFETY = {"diagnostic_only": True, "go_default": False, "managed_p04": "INELIGIBLE", "release": "BLOCKED"}


def _tick(row, arm, epoch):
    op, outcome = row["op"], row["outcome"]
    variant = arm == "wait" and op == "short"
    key = NEW if variant else OLD
    require(row.keys() & {OLD, NEW} == {key}, "unexpected scheduler")
    d = row[key]
    require(type(d) is dict and {"wake", "due"} <= d.keys() <= set(STAMPS) | {"span"}
            and all(type(v) is int and 0 < v < 2**63 for k, v in d.items() if k != "span"), "bad clock")
    if "span" in d:
        require(type(d["span"]) is list and len(d["span"]) == 9, "invalid response span")
        ordered(d["send"], *d["span"], d["receive"])
    require(d["wake"] + BRIDGE_NS >= d["due"], "early wake")
    cutoff = d["due"] + STEP[op]
    start, end = (epoch + round(row[k]*NS) for k in ("start_s", "end_s"))
    if not variant:
        require(not d.keys() & {"wait", "timeout", "admission"}, "variant timestamp on control")
        timing.check_tick(row, epoch)
    else:
        ordered(*(d[k] for k in ("wake", "wait", "admission", "start") if k in d))
        require(("admission" in d) == ("start" in d) and d.get("admission", 0) < cutoff
                and d.get("send", 0) < cutoff, "late admission or dispatch")
        require(end + BRIDGE_NS >= d["end"], "terminal stamp mismatch")
    if outcome in LOCAL:
        require(start == d["due"] and not row.keys() & {"connection_reused", "connection_local_port",
                "protocol", "group", "alpn", "status"}, "local miss has transport evidence")
        if variant:
            require(not d.keys() & {"send", "receive", "body", "span"} and d["timeout"] + BRIDGE_NS >= cutoff,
                    "invalid cutoff")
            ordered(d.get("start", d.get("wait", d["wake"])), d["timeout"], d["end"])
            require((outcome == FULL) == ("wait" in d and "admission" not in d), "wrong wait classification")
    else:
        require("timeout" not in d and ("admission" in d) == variant, "unexpected local deadline")
        require(d["wake"] - BRIDGE_NS <= start <= d["start"] + BRIDGE_NS, "worker clock mismatch")
        ordered(d["wake"], d["start"], *(d[k] for k in ("send", "receive", "body") if k in d), d["end"])
        require(("send" in d) == ("receive" in d) == (outcome != "request"), "incomplete attempt")
        if outcome == "ok":
            require("body" in d and "span" in d, "missing delivery evidence")
    return d


def _groups(events, arm, duration):
    require(arm in ("control", "wait"), "unknown arm")
    groups = {(lane, op): [] for lane in LANES for op in SPECIFIC}
    for row in events:
        op, lane, outcome = row["op"], row["lane"], row["outcome"]
        require((lane, op) in groups and outcome in {"ok"} | ERRORS | SPECIFIC[op] |
                (LOCAL if op in STEP else set()), "unknown operation")
        require(type(row.get("status", 0)) is int and 0 <= row.get("status", 0) <= 999, "invalid status")
        require(all(type(row[k]) in (int, float) and math.isfinite(row[k]) for k in ("start_s", "end_s"))
                and 0 <= row["start_s"] <= row["end_s"] <= duration + 30, "invalid event duration")
        if outcome == "ok":
            require(policy.negotiated(row), "unverified protocol")
        if op == "sse":
            require(not row.keys() & {NEW, OLD}, "unexpected stream trace")
            if outcome == "ok":
                require(row["start_s"] <= row["first_event_s"] <= row["end_s"], "invalid stream")
        else:
            key = NEW if arm == "wait" and op == "short" else OLD
            require(key in row and type(row[key].get("due")) is int, "missing offer")
            # Private view for dispatch body joins only. Never rewrite the input.
            row = {**row, "clock": row[key]}
        groups[lane, op].append(row)
    for (_, op), rows in groups.items():
        if op in STEP:
            rows.sort(key=lambda r: r["clock"]["due"])
    require(groups["h2", "short"], "missing short schedule")
    epoch = groups["h2", "short"][0]["clock"]["due"] - STEP["short"]
    require(epoch > 0, "missing origin")
    for (_, op), rows in groups.items():
        if op in STEP:
            targets = range(epoch+STEP[op], epoch+duration*NS+1, STEP[op])
            require(len(rows) == len(targets), "short schedule")
            for row, due in zip(rows, targets, strict=True):
                require(_tick(row, arm, epoch)["due"] == due, "shifted or duplicated offer")
    return epoch, groups


def _slots(rows, op, variant, bodies):
    # End precedes emission and control admission is unobserved. These
    # intervals are lower bounds. A full channel can have fewer visible users.
    active, changes = [], []
    last = 0
    for r in rows:
        d = r["clock"]
        wake = d["wake"]
        require(last <= wake, "overlapping scheduler decisions")
        last = d.get("admission", d["end"]) if variant else wake
        active = [prior for prior in active if prior["clock"]["end"] > wake]
        require(len(active) <= SLOTS[op], "too many pending workers")
        r["visible"] = [prior for prior in active if prior["slot"] <= wake]
        if "start" not in d:
            continue
        slot = r["slot"] = d.get("admission", d["start"])
        if r["outcome"] == "ok":
            ticks, _, _ = timing.join(d, bodies)
            timing.durations(d["start"], ticks)
        else:
            ticks = {"unsent" if r["outcome"] in LOCAL else "failed": d["end"]}
        r["ticks"] = ticks
        changes.extend(((slot, 1), (d["end"], -1)))
        active.append(r)
    count = 0
    for _, change in sorted(changes):
        count += change
        require(0 <= count <= SLOTS[op], "worker slot count exceeded")
    require(not count, "unterminated worker")


def _cause(row):
    d = row["clock"]
    if row["outcome"] == FULL:
        return "wait_expired" if "wait" in d else "full_immediate"
    if row["outcome"] == LATE:
        if "admission" in d:
            return "presend_expired"
        return "late_wake" if d["wake"]-d["due"] >= STEP["short"] else "expired_before_admission"
    return row["outcome"]


def _miss(row, timers):
    d = row["clock"]
    wake = d["wake"]
    maxima = {}
    for key, pulses in timers.items():
        left = bisect_left(pulses, wake-NS, key=itemgetter(0))
        right = bisect_right(pulses, wake+NS//5, key=itemgetter(0))
        maxima[key] = max((r[1] for r in pulses[left:right]), default=None)
    active = []
    for prior in row["visible"]:
        point = prior["clock"]
        phase = "before_start" if wake < point["start"] else timing.phase_at(wake, prior["ticks"])
        active.append({"due_ns": point["due"], "phase_at_wake": phase})
    return {"due_ns": d["due"], "wake_lag_ns": wake-d["due"], "cause": _cause(row),
            "attempted": "send" in d, "same_lane": active, "max_lateness_ns": maxima}


def _shorts(rows):
    points = [r["clock"] for r in rows]
    # Wait is stamped when the lane is first observed full. Only pre-cutoff
    # observations have any budget left. Neither stamp proves time asleep.
    waiting = [d for d in points if "wait" in d]
    late = sum(d["wait"]-d["due"] >= STEP["short"] for d in waiting)
    good = [r["clock"] for r in rows if r["outcome"] == "ok"]
    return {
        "offered": len(rows), "delivered": len(good), "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "attempted": sum("send" in d for d in points),
        "observed_full": sum("wait" in r["clock"] or r["outcome"] == FULL for r in rows),
        "full_at_or_after_cutoff": late, "waited": len(waiting)-late,
        "expired_waits": sum("admission" not in d for d in waiting),
        "presend_expiries": sum("admission" in d and "timeout" in d for d in points),
        "admitted_on_wait": sum("admission" in d for d in waiting),
        "attempted_on_wait": sum("send" in d for d in waiting),
        "delivered_on_wait": sum("wait" in d for d in good),
        "full_to_admission_ms": stats(d["admission"]-d["wait"] for d in waiting if "admission" in d),
        "full_to_cutoff_ms": stats(d["timeout"]-d["wait"] for d in waiting if "admission" not in d),
        "wake_late": sum(d["wake"]-d["due"] >= STEP["short"] for d in points),
        "attempt_late": sum(d.get("send", 0)-d["due"] >= STEP["short"] for d in points),
        "visible_at_wake": dict(Counter(str(len(r["visible"])) for r in rows)),
        "peak_visible_slots": max((len(r["visible"]) for r in rows), default=0),
        "wake_lag_ms": stats(d["wake"]-d["due"] for d in points),
        "worker_ms": stats(d["end"]-d["start"] for d in good),
        "due_to_end_ms": stats(d["end"]-d["due"] for d in good),
        "completed_after_period": sum(d["end"]-d["due"] >= STEP["short"] for d in good),
    }


def upload_summary(rows, left, right):
    # Preserve the original upload study's start-based cohort and latency definition.
    selected = [r for r in rows if left <= r["start_s"] < right]
    good = [r for r in selected if r["outcome"] == "ok"]
    return {"offered": len(selected), "delivered": len(good),
            "latency_ms": quantiles([(r["end_s"]-r["start_s"])*1000 for r in good]),
            "all_outcomes": dict(Counter(r["outcome"] for r in rows))}


def analyze(events, arm, warmup, measure, engine, edge, timers):
    stop = warmup + measure
    epoch, groups = _groups(events, arm, stop)
    calls = [{"op": op, "outcome": r["outcome"], OLD: r["clock"]}
             for (_, op), rows in groups.items() if op in STEP for r in rows]
    bodies = timing.body_index(engine), timing.edge_index(calls, edge)[0]
    left, right = epoch + warmup*NS, epoch + stop*NS
    lanes = {}
    for lane in LANES:
        for op in STEP:
            _slots(groups[lane, op], op, op == "short" and arm == "wait", bodies)
        rows = groups[lane, "short"]
        selected = [r for r in rows if left <= r["clock"]["due"] < right]
        require(len(selected) == measure*10, "missing measured short offers")
        streams = groups[lane, "sse"]
        peak = concurrency(streams, warmup, stop)["peak"]
        require(peak == 8, "unverified stream workload")
        lanes[lane] = {
            "all": _shorts(rows), "measured": _shorts(selected),
            "by_start": dict(Counter(r["outcome"] for r in rows if warmup <= r["start_s"] < stop)),
            "misses": [_miss(r, timers) for r in rows if r["outcome"] != "ok"],
            "short_rows": [[*(r["clock"].get(k) for k in STAMPS),
                            r["clock"]["end"]-r["clock"]["due"] if "end" in r["clock"] else None,
                            epoch+round(r["end_s"]*NS),
                            r["outcome"], len(r["visible"])] for r in rows],
            "upload": upload_summary(groups[lane, "upload"], warmup, stop),
            "sse": {"peak": peak, "all_outcomes": dict(Counter(r["outcome"] for r in streams))},
        }
    return {"epoch_ns": epoch, "short_fields": list(COLUMNS), "lanes": lanes,
            "outcomes": policy.outcomes(events, warmup, measure)}


def build(arm):
    return {name: {"version": "go1.27.5", "GOOS": "linux", "GOARCH": "arm64", "CGO_ENABLED": "0",
                   "vcs": "git", "vcs.modified": "false", "vcs.revision": REVISION, "sha256": digest}
            for name, digest in (("edge", EDGE), ("resource-client", CLIENT[arm]))}


def _decode(data):
    def unique(items):
        result = dict(items)
        require(len(result) == len(items), "ambiguous record")
        return result

    def invalid(_):
        raise ValueError("invalid number")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def _file(root, name):
    path = root/name
    require(Path(name).name == name and not path.is_symlink() and path.is_file(), "missing regular receipt")
    return path


def read(root, name):
    path = _file(root, name)
    require(0 < path.stat().st_size <= 2 << 20, "invalid receipt size")
    return _decode(path.read_bytes())


def records(root, name):
    files = [name+ext for ext in (".jsonl", ".jsonl.gz") if (root/(name+ext)).exists()]
    require(len(files) == 1, "missing or duplicate measurement file")
    path = _file(root, files[0])
    size = 0
    with (gzip.open if path.suffix == ".gz" else open)(path, "rb") as stream:
        for i, line in enumerate(iter(lambda: stream.readline(1 << 20), b""), 1):
            size += len(line)
            require(i <= 250_000 and size <= 512 << 20 and line.endswith(b"\n"), "invalid measurement extent")
            yield _decode(line)


def _mask(values, expected):
    return type(values) is list and values and all(type(n) is int and n == expected for n in values)


def placement(settings):
    expected = {"placement": "private", "engine": [3], "edge": [1], "app": [2], "other": [0],
                "client": [4], "timing_header": True, "period_ns": scheduling.PERIOD}
    require(all(settings[k] == value for k, value in expected.items()), "wrong placement")
    masks = settings["client_start_masks"]
    require(masks.keys() == PHASES and all(_mask(v, 16) for v in masks.values()), "wrong startup masks")


def timer_evidence(settings, vm, loop, host, left, right):
    placement(settings)
    convert, bounds = scheduling.calibration(settings["clock_start"], settings["clock_stop"])
    require(convert(bounds["start"]["host_ns"]) < left < right < convert(bounds["end"]["host_ns"]),
            "missing clock bracket")
    timers = {"guest": vm, "engine_loop": loop, "host": scheduling.relative_host(host, convert)}
    for pulses in timers.values():
        require(pulses and pulses[0][0] <= left and pulses[-1][0] >= right and
                all(type(r[0]) is int and type(r[1]) is int and r[1] >= 0 for r in pulses)
                and all(a[0] < b[0] for a, b in pairwise(pulses)), "invalid timer coverage")
    require(all(len(row) in (6, 7) for row in vm), "missing CPU audit data")
    audits = [r for r in vm if len(r) == 7]
    for *_, groups in audits:
        require(groups.keys() == MASKS.keys() and all(_mask(groups[k], v) for k, v in MASKS.items()),
                "changed CPU mask")
    times = [t[0] for t in audits if left <= t[0] < right]
    gap = max(b-a for a, b in pairwise([left, *times, right]))
    require(times and gap <= 2*NS, "missing placement coverage")
    return timers, {"audits": len(audits), "max_measured_gap_ns": gap, "masks": MASKS}


def loss(providers):
    drops, last = [], {}
    for row in providers:
        if row["kind"] == "impairment":
            drops.append(row)
        else:
            require(row["kind"] == "buffer" and row["gauges"], "missing provider samples")
            last[row["provider"]] = {k: g["live_bytes"] for k, g in row["gauges"].items()}
    require(policy.all_drained(last, {"tls", "quic"}), "client provider did not drain")
    require(len(drops) == 1 and drops[0]["drop_every"] == 200, "wrong loss policy")
    result = {}
    for direction in ("client_to_server", "server_to_client"):
        packets, lost = (drops[0][direction+suffix] for suffix in ("_datagrams", "_drops"))
        require(type(packets) is type(lost) is int and 0 < lost == packets//200, "missing injected loss")
        result[direction] = {"datagrams": packets, "drops": lost}
    return result


def _queues(path, run):
    data, survey = run["queue_changes"], run["queue_survey"]
    require(data["version"] == 1 and data["size"] == ledger.q.SIZE and data["gauges"] == list(ledger.q.NAMES)
            and data["fast"] is True and ledger.calibrated(data["calibration"]), "wrong queue observer")
    require(survey["profile"] == "periodic" and survey["step_ns"] == 20_291_667
            and survey["stride"] == 1 and survey["pad_ns"] == 3_000_000
            and 0 < survey["dumps"] <= survey["ticks"] <= 455_000 and survey["dumps"] <= 120_000
            and 0 < survey["bytes"] == _file(path, "queue-survey.jsonl.gz").stat().st_size <= 64 << 20,
            "wrong fixed reader")
    final, app = data["final"], run["producer_credits"]
    require(ledger.validate(final) == (0, 0) and not ledger.excess(final) and not final["slots"]
            and not any(g[0] for g in final["gauges"]), "queue limits or drain failed")
    require(policy.credits_ok(run) and policy.producer_ok(app)
            and ledger.credited(app, run["edge_resources"]["credits"], final), "inconsistent terminal credits")
    count = 0
    prior = 0
    for count, event in enumerate(records(path, "queue-kernel"), 1):
        times = event["time_ns"]
        require(event["sequence"] == count and len(times) == 4 and prior < times[0], "lost queue sample")
        ordered(*times)
        prior = times[-1]
        require(ledger.classify(event)[0] != "disagree", "kernel accounting disagrees")
    connections = run["tcp_nodelay"]["engine"]["managed_client"][0]
    require(ledger.conserved(data["probe"], final, connections, count), "unreconciled queue events")
    return {"events": count, "terminal_peak_bytes": final["peak"],
            "fixed_ticks": survey["ticks"], "fixed_scans": survey["dumps"]}


def _identity(path, run, arm, schedule):
    require(read(path, "guest.json") == {"status": 0} and run["status"] == "collected", "incomplete guest")
    isolation = read(path, "isolation.json")
    pins = {**PINNED, "vcpus": 5, "profile": "private"}
    require(all(isolation[k] == v for k, v in pins.items()) and re.fullmatch("[0-9a-f]{64}", isolation["root"])
            and "instrument_cost" not in isolation, "wrong guest")
    env = run["environment"]["declared_vm"]
    require(env["LAB_REVISION"] == REVISION and env["LAB_IMAGE"] == IMAGE
            and env["LAB_GO_VERSION"] == "go version go1.27.5 darwin/arm64"
            and run["environment"]["logical_cpus_in_affinity"] == 5, "wrong source or host")
    require(read(path, "queue-build.json") == build(arm)
            and run["edge_sha256"] == EDGE and run["client_sha256"] == CLIENT[arm], "wrong build")
    fixture = Path(__file__).with_name("transport_benchmark_app.py")
    require(run["fixture_sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest(), "wrong fixture")
    require(run["profile"] == "go-h3-h2-lab" and run["upload_diagnostic"] == "fixed"
            and not run.keys() & {"instrument_cost", "mcp_discovery", "mcp_queue_profile"}
            and run["elapsed"].keys() == PHASES, "wrong diagnostic")
    work = run["workload"]
    require(policy.fixed_workload(work) and tuple(work[k] for k in ("warmup_s", "measure_s", "sample_s")) == schedule,
            "unregistered workload")
    return isolation["root"]


def _checks(path, run):
    evidence = {name: capacity(list(records(path, name)), name) for name in CAPACITY_MODES}
    require(policy.authorization_ok({**run, "capacity": evidence}) and policy.admission_ok(run["edge_resources"]),
            "authorization or capacity failed")
    require(socket_policy(run["tcp_nodelay"], enabled=True), "wrong socket policy")
    require(policy.cleanup_ok(run) and run["joint"]["remaining_endpoints"] == 0, "incomplete cleanup")
    return {"queues": _queues(path, run), "loss": loss(records(path, "sustained-provider")),
            "capacity": True, "cleanup": True}


def guest(path, *, arm, smoke):
    require(path.is_dir() and not path.is_symlink() and arm in CLIENT and type(smoke) is bool,
            "expected a private guest directory")
    schedule = (2, 20, 0.5) if smoke else (300, 1200, 5)
    run = read(path, "run.json")
    root_digest = _identity(path, run, arm, schedule)
    checks = _checks(path, run)
    events = list(records(path, "sustained"))
    field = NEW if arm == "wait" else OLD
    epoch = min(r[field]["due"] for r in events if r["op"] == "short")-STEP["short"]
    timers, placement_info = timer_evidence(
        run["dispatch"], *(list(records(path, "dispatch-"+k)) for k in ("vm", "loop", "host")),
        epoch+schedule[0]*NS, epoch+sum(schedule[:2])*NS,
    )
    report = analyze(events, arm, *schedule[:2],
                     *(list(records(path, "dispatch-"+k)) for k in ("engine", "edge")), timers)
    require(report["epoch_ns"] == epoch, "inconsistent epoch")
    return {**SAFETY, "status": "ANALYZED", "arm": arm, "smoke": smoke,
            "revision": REVISION, "edge_sha256": EDGE, "client_sha256": CLIENT[arm], "root_sha256": root_digest,
            "source_run_sha256": hashlib.sha256(_file(path, "run.json").read_bytes()).hexdigest(),
            "placement": placement_info, "warmup_s": schedule[0], "measure_s": schedule[1], **checks, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guest", type=Path)
    parser.add_argument("--arm", choices=tuple(CLIENT), required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args(argv)
    try:
        data = guest(args.guest, arm=args.arm, smoke=args.smoke)
        print(json.dumps(data, separators=(",", ":"), allow_nan=False))
    except (OSError, EOFError, KeyError, ValueError, TypeError, AttributeError, IndexError,
            ArithmeticError, RecursionError, zlib.error):
        print(json.dumps({**SAFETY, "status": "INVALID"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
