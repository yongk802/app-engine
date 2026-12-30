"""Recount managed upload timings without sampling on the observed request length."""
import gzip
import json
import math
from bisect import bisect_left
from collections import Counter
from itertools import pairwise
from statistics import mean

import benchmark_asgi_waypoint as baseline
import summarize_http3_periodic as p
from http3_dispatch_analysis import (
    LANES,
    NS,
    check_tick,
    ordered,
    quantiles,
    require,
    schedule_origin,
)

PERIOD = p.survey.PERIOD_NS
FIELDS = ("dispatch_ns", "lane", "op", "start_s", "end_s", "status", "protocol", "group", "alpn",
          "connection_reused", "outcome")
TICK = 5*NS
CLOCKS = ("guest", "loop", "host")
DELAY_NS = 5_000_000


def turns(pulses):
    stamps = [row[0] for row in pulses]
    require(all(a < b for a, b in pairwise(stamps)) and all(r[1] >= 0 for r in pulses), "invalid timer")

    def maximum(due):
        start = bisect_left(stamps, due-10_000_000)
        end = bisect_left(stamps, due+90_000_000)
        return max((v[1] for v in pulses[start:end]), default=None)

    return maximum


def fixed_at_due(path, receipt, targets):
    """Inner reads only. The outer guard intervals include two deliberate sleeps."""
    scans = []
    with gzip.open(path/p.survey.FILE) as stream:
        for line in stream:
            row = json.loads(line)
            if "skip" not in row:
                start, _, _, end = row["time_ns"]
                require(start < end and (not scans or scans[-1][1] < start), "invalid read interval")
                scans.append((start, end))
    require(len(scans) == receipt["dumps"] > 0, "missing periodic dump")
    return [int(p.analysis.overlaps(scans, t, t)) for t in targets]


def extract(path, *, run=None, events=None, legacy=None):
    """Keep warmup, measured and drain uploads plus a fixed timing window per target."""
    if run is None:
        run = p.read(path/"run.json")
    if events is None:
        events = p.buffers.load_prefixed(path, "sustained")
    if legacy is None:
        legacy = p.buffers.load_prefixed(path, "sustained-joint")
    work = run["workload"]
    seconds = work["warmup_s"]+work["measure_s"]
    epoch = schedule_origin(events, seconds)
    origin = p.analysis.ledger.origin(legacy)
    observed = run.get("queue_survey")
    if observed is not None:
        require(observed["step_ns"] == PERIOD and abs(observed["origin_ns"]-origin) <= 2,
                "different reader schedule")
        origin = observed["origin_ns"]
    cfg = run["dispatch"]
    convert, _ = p.dispatch.scheduling.calibration(cfg["clock_start"], cfg["clock_stop"])
    timers = []
    for name in CLOCKS:
        samples = p.buffers.load_prefixed(path, "dispatch-" + ("vm" if name == "guest" else name))
        if name == "host":
            samples = p.dispatch.scheduling.relative_host(samples, convert)
        timers.append(turns(samples))
    spans = [(r["time_ns"][0], r["time_ns"][-1]) for r in legacy]
    targets = range(epoch+TICK, epoch+seconds*NS+1, TICK)
    contexts = [[t, int(p.analysis.overlaps(spans, t, t)), *(f(t) for f in timers)] for t in targets]
    uploads = [{k: row[k] for k in FIELDS if k in row} for row in events if row["op"] == "upload"]
    return {"epoch_ns": epoch, "reader_origin_ns": origin, "fixed": observed is not None,
            "fixed_at_due": fixed_at_due(path, observed, targets) if observed is not None else None,
            "warmup_s": work["warmup_s"], "measure_s": work["measure_s"],
            "contexts": contexts, "uploads": sorted(uploads, key=lambda r: (r["dispatch_ns"]["due"], r["lane"]))}


def interval(ratios):
    # The existing helper resets the seed for every call. Matching block order
    # therefore gives the two lanes the same 10,000 bootstrap index vectors.
    require(len(ratios) <= 20 and all(math.isfinite(x) for x in ratios), "invalid block sample")
    return baseline.interval(ratios) if len(ratios) == 20 else None


def phases(r):
    ticks = r["dispatch_ns"]
    span = ticks["span"]
    require(len(span) == 9 and p.dispatch.baseline.negotiated(r), "invalid successful upload")
    ordered(ticks["start"], ticks["send"], *span, ticks["receive"], ticks["body"], ticks["end"])
    at = (ticks["start"], ticks["send"], *span, ticks["receive"], ticks["body"], ticks["end"])
    names = ("prepare", "to_edge", "edge", "private_setup", "backhaul_tls", "to_asgi", "asgi",
             "managed_exchange", "asgi_headers", "private_headers", "to_client", "client_body", "finish")
    return {key: (b-a)/1e6 for key, (a, b) in zip(names, pairwise(at), strict=True)}


def latency(r):
    return (r["end_s"]-r["start_s"])*1000


def describe_ms(values):
    samples = list(values)
    return {**quantiles(samples), "count": len(samples),
            "mean": round(mean(samples), 6) if samples else None}


def good_groups(rows, contexts, origin):
    """Secondary diagnostics use fixed due times in the same guest clock domain."""
    groups = {k: [] for k in (*CLOCKS, "ss", "fixed")}
    quarters = [[] for _ in range(4)]
    for r in rows:
        due = r["dispatch_ns"]["due"]
        fixed, busy, *timers = contexts[due]
        groups["fixed"].append((None if fixed is None else bool(fixed), latency(r)))
        groups["ss"].append((bool(busy), latency(r)))
        for key, late in zip(CLOCKS, timers, strict=True):
            groups[key].append((None if late is None else late >= DELAY_NS, latency(r)))
        quarters[4*((due-origin) % PERIOD)//PERIOD].append(latency(r))
    return [describe_ms(q) for q in quarters], {
        key: {label: describe_ms(n for hit, n in entries if hit is flag)
              for label, flag in (("high", True), ("low", False), ("unknown", None))}
        for key, entries in groups.items()
    }


def lane_summary(rows, contexts, origin, duration):
    good = [r for r in rows if r["outcome"] == "ok"]
    slow = sorted(good, key=lambda r: (-latency(r), r["dispatch_ns"]["due"]))[:len(good)//20]
    corners, groups = good_groups(good, contexts, origin)
    phases_all = [phases(r) for r in good]
    phases_tail = [phases(r) for r in slow]
    return {
        "offered": len(rows), "success": len(good), "reused": sum(r["connection_reused"] for r in good),
        "failures": dict(Counter(r["outcome"] for r in rows if r["outcome"] != "ok")),
        "latency_ms": describe_ms(map(latency, good)),
        "wake_lag_ms": describe_ms((r["dispatch_ns"]["wake"]-r["dispatch_ns"]["due"])/1e6 for r in rows),
        "due_to_finish_ms": describe_ms((r["dispatch_ns"]["end"]-r["dispatch_ns"]["due"])/1e6 for r in good),
        "phases_ms": {k: describe_ms(v[k] for v in phases_all) for k in phases_all[0]} if phases_all else {},
        "tail_means_ms": {k: round(mean(v[k] for v in phases_tail), 6)
                          for k in phases_tail[0]} if phases_tail else {},
        "slow_slots": [r["dispatch_ns"]["due"] for r in slow],
        "phase_quarters": corners, "target_context_ms": groups,
        "leave_one_window_out_p95_ms": [
            quantiles([latency(r) for r in good if not t <= r["start_s"] < t+300])["p95"]
            for t in range(300, 300+duration, 300)
        ],
    }


def describe(trace):
    warm, duration = trace["warmup_s"], trace["measure_s"]
    require(warm == 300 and duration in (1200, 1800), "unexpected upload schedule")
    epoch, origin = trace["epoch_ns"], trace["reader_origin_ns"]
    due = list(range(epoch+TICK, epoch+(warm+duration)*NS+1, TICK))
    signals = trace["contexts"]
    require([r[0] for r in signals] == due and all(len(r) == 5 and r[1] in (0, 1) and
            all(v is None or type(v) is int and v >= 0 for v in r[2:]) for r in signals), "missing timing window")
    fixed = trace["fixed_at_due"]
    require(type(trace["fixed"]) is bool and (trace["fixed"] is (fixed is not None))
            and (fixed is None or (len(fixed) == len(due) and all(v in (0, 1) for v in fixed))),
            "missing periodic scan timing")
    contexts = {r[0]: (fixed[i] if fixed is not None else None, *r[1:]) for i, r in enumerate(signals)}
    rows = trace["uploads"]
    require(len(rows) == 2*len(due) and all(r["op"] == "upload" for r in rows), "missing uploads")
    lanes = {}
    targets = []
    for lane in LANES:
        offers = [r for r in rows if r["lane"] == lane]
        require([r["dispatch_ns"]["due"] for r in offers] == due, "missing or duplicate target")
        for row in offers:
            check_tick(row, epoch)
            if row["outcome"] == "ok":
                phases(row)
        measured = [r for r in offers if warm <= r["start_s"] < warm+duration]
        targets.append({r["dispatch_ns"]["due"] for r in measured})
        lanes[lane] = lane_summary(measured, contexts, origin, duration)
    common = targets[0] & targets[1]
    shared = set(lanes["h2"]["slow_slots"]) & set(lanes["h3"]["slow_slots"])
    return {"lanes": lanes, "common_targets": len(common), "shared_top_five_percent": len(shared),
            "all_outcomes": dict(Counter(r["outcome"] for r in rows)),
            "clean": len(common) == duration//5 and all(r["outcome"] == "ok" for r in rows)
            and all(r["offered"] == duration//5 for r in lanes.values())}


def matched_timers(a, b, deltas):
    """Keep the primary contrast intact and account for all matched slots separately."""
    left, right = ({r[0]-arm["epoch_ns"]: r[2:] for r in arm["contexts"]} for arm in (a, b))
    require(deltas.keys() <= left.keys() & right.keys(), "missing target timer context")
    result = {}
    for index, clock in enumerate(CLOCKS):
        groups = {k: [] for k in ("quiet", "a_only", "b_only", "both", "unknown")}
        for key, change in deltas.items():
            x, y = left[key][index], right[key][index]
            bucket = "unknown" if x is None or y is None else (
                ("quiet", "a_only", "b_only", "both")[int(x >= DELAY_NS) + 2*int(y >= DELAY_NS)])
            groups[bucket].append(change)
        result[clock] = {k: {"count": len(v), "mean": round(mean(v), 6) if v else None}
                         for k, v in groups.items()}
    return result


def above_p95(left, right):
    """Count strictly slower observations before rounding the display percentile."""
    if len(left) < 200:
        return None
    cutoff = sorted(left)[math.ceil(95*len(left)/100)-1]
    return sum(value > cutoff for value in right)


def paired_targets(a, b, lane):
    """Descriptive contrasts only, paired by scheduled offset within the same workload."""
    def successful(arm):
        start = arm["warmup_s"]
        stop = start + arm["measure_s"]
        return {r["dispatch_ns"]["due"] - arm["epoch_ns"]: r for r in arm["uploads"]
                if r["lane"] == lane and start <= r["start_s"] < stop and r["outcome"] == "ok"}

    require(a["measure_s"] == b["measure_s"], "different trial durations")
    left, right = successful(a), successful(b)
    slots = sorted(left.keys() & right.keys())
    phases_by_slot = [(phases(left[i]), phases(right[i])) for i in slots]
    changes = {i: latency(right[i])-latency(left[i]) for i in slots}
    return {
        "matched_success": len(slots), "a_success_only": len(left)-len(slots), "b_success_only": len(right)-len(slots),
        "above_a_p95": above_p95([latency(r) for r in left.values()], map(latency, right.values())),
        "worker_ms": describe_ms(changes.values()),
        "timer_strata_ms": matched_timers(a, b, changes),
        "phases_ms": {key: describe_ms(y[key]-x[key] for x, y in phases_by_slot)
                      for key in phases_by_slot[0][0]} if slots else {},
    }
