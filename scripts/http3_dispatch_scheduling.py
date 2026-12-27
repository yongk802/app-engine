"""Align independent timers and Linux runnable wait with client misses.

All bins are half-open. Timer observations are attributed to their actual
wake-up, and counter deltas crossing bins are interpolated and flagged.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
from itertools import pairwise
from statistics import mean

from http3_dispatch_analysis import LANES, LOCAL, NS, STEP, is_slow, require, stats

PERIOD = 20_000_000
WAIT = 50_000_000
ROLES = {"engine", "edge", "app", "client", "sampler"}


def offset(rows):
    require(len(rows) == 6 and all(0 < a < b and h > 0 for a, h, b in rows), "incomplete clock exchange")
    require(all(a[2] <= b[0] and a[1] < b[1] for a, b in pairwise(rows)), "clock order")
    low, high = max(a-h for a, h, _ in rows), min(b-h for _, h, b in rows)
    require(low <= high, "inconsistent clock bounds")
    return {"guest_minus_host_ns": (low+high)//2, "host_ns": round(mean(r[1] for r in rows)),
            "half_width_ns": (high-low+1)//2, "best_roundtrip_ns": min(b-a for a, _, b in rows)}


def calibration(start, stop):
    first, last = offset(start), offset(stop)
    delta = last["guest_minus_host_ns"] - first["guest_minus_host_ns"]
    elapsed = last["host_ns"] - first["host_ns"]
    require(elapsed > 0 and elapsed + delta > 0, "clock exchange reversed")

    def convert(timestamp):
        return timestamp + first["guest_minus_host_ns"] + round((timestamp-first["host_ns"]) * delta / elapsed)

    return convert, {"start": first, "end": last, "offset_change_ns": delta}


def placed(masks, profile):
    if profile in ("private", "private-control"):
        expected = {"engine": 8, "edge": 2, "app": 4, "sampler": 1, "client": 1, "nginx": 1, "heartbeat": 1}
        return masks.keys() == expected.keys() and all(set(masks[k]) == {v} for k, v in expected.items())
    if masks.keys() != ROLES or profile not in ("shared", "split", "wire", "paired"):
        return False
    for role, group in masks.items():
        expected = (8 if role == "engine" else 7) if profile == "split" else 15
        if set(group) != {expected}:
            return False
    return True


def audit(vm, profile, left, right):
    masks = [(x[0], x[6]) for x in vm if len(x) == 7 and left <= x[0] < right]
    gaps = [b-a for a, b in pairwise([left, *(t for t, _ in masks), right])]
    return {"observations": len(masks), "max_gap_ms": round(max(gaps) / 1e6, 3),
            "mismatches": sum(not placed(m, profile) for _, m in masks),
            "masks": {k: sorted({v for _, m in masks for v in m.get(k, ())}) for k in sorted(set(ROLES).union(*(m.keys() for _, m in masks)))}}


def timer_bins(rows, left, duration):
    result = [None] * duration
    last = -1
    for t, late, *_ in rows:
        require(t > last and late >= 0, "invalid timer record")
        last = t
        index = (t-left) // NS
        if 0 <= index < duration:
            result[index] = max(late, result[index] or 0)
    return result


def indicators(values, threshold, counts):
    require(len(values) == len(counts), "misaligned clocks")
    high = {i for i, v in enumerate(values) if v is not None and v >= threshold}
    low = {i for i, v in enumerate(values) if v is not None and v < threshold}
    unknown = set(range(len(values))) - high - low
    result = {}
    for key, selected in (("high", high), ("low", low), ("unknown", unknown)):
        result[key+"_seconds"] = len(selected)
        result[key+"_misses"] = sum(counts[i] for i in selected)
    result["high_or_adjacent_misses"] = sum(n for i, n in enumerate(counts) if high.intersection((i-1, i, i+1)))
    return result


def counter_bins(vm, left, duration):
    """Bracket each second and retain uncertainty in engine runnable wait."""
    times = [r[0] for r in vm]
    require(all(a[i] <= b[i] for a, b in pairwise(vm) for i in range(2, 6)), "scheduler counters decreased")
    points, bins, uncertain = [], [], 0
    for index in range(duration+1):
        t = left + index * NS
        lo, hi = bisect_right(times, t)-1, bisect_left(times, t)
        if lo < 0 or hi >= len(vm):
            points.append(None)
            continue
        a, b = vm[lo], vm[hi]
        weight = (t-a[0]) / (b[0]-a[0]) if hi != lo else 0
        points.append(([a[i]+round((b[i]-a[i])*weight) for i in range(2, 6)], a[3], b[3]))
    for first, last in pairwise(points):
        if first is None or last is None:
            bins.append([None]*4)
            continue
        bins.append([b-a for a, b in zip(first[0], last[0])])
        uncertain += (last[1]-first[2] < WAIT <= last[2]-first[1])
    result = dict(zip(("engine_cpu", "engine_wait", "fixture_cpu", "fixture_wait"), map(list, zip(*bins))))
    return result, uncertain


def series(rows, left, duration):
    right = left + duration * NS
    samples = [(r[0], r[1]) for r in rows if left <= r[0] < right]
    gaps = [b-a for a, b in pairwise([left, *(t for t, _ in samples), right])]
    return {"lateness_ms": stats(v for _, v in samples), "max_gap_ms": round(max(gaps)/1e6, 3),
            "skipped_periods_at_observed_wakes": sum(v//PERIOD for _, v in samples),
            "bracketed": rows[0][0] <= left and rows[-1][0] >= right}


def group_seconds(events, left_s, end_s):
    """Local releases use their scheduled second, workers their observed start."""
    counts = {k: [0] * (end_s-left_s) for k in ("miss", "slow", "short", "late")}
    for row in events:
        i = int(row["start_s"])-left_s
        if row["op"] not in STEP or not 0 <= i < len(counts["miss"]):
            continue
        if row["outcome"] in LOCAL:
            counts["miss"][i] += 1
            counts["late"][i] += int(row["outcome"] == "schedule_miss")
        elif row["op"] == "short":
            counts["short"][i] += 1
            t = row["dispatch_ns"]
            counts["slow"][i] += int(is_slow("short", t["end"]-t["start"]))
    return counts


def summarize_bins(indices, metrics, counts):
    result = {"seconds": len(indices), **{k: sum(c[i] for i in indices) for k, c in counts.items()}}
    result["per_second_ms"] = {k: stats(c[i] for i in indices if c[i] is not None) for k, c in metrics.items()}
    return result


def conditional(events, start, readings, threshold):
    """Describe short latency by start-second context, without imputing missing reads."""
    groups = {k: {lane: [] for lane in LANES} for k in ("high", "low", "unknown")}
    for r in events:
        i = int(r["start_s"]) - start
        if r["op"] != "short" or r["outcome"] != "ok" or not 0 <= i < len(readings):
            continue
        v = readings[i]
        key = "unknown" if v is None else "high" if v >= threshold else "low"
        t = r["dispatch_ns"]
        groups[key][r["lane"]].append(t["end"] - t["start"])
    return {k: {lane: stats(samples) for lane, samples in lanes.items()} for k, lanes in groups.items()}


def relative_host(rows, convert):
    """Validate all raw samples, then align only ticks after guest boot."""
    last = -1
    aligned = []
    for stamp, late in rows:
        require(stamp > last and late >= 0, "invalid host timer record")
        last = stamp
        current = convert(stamp)
        if current >= 0:
            aligned.append((current, late))
    require(aligned, "no host observations during guest lifetime")
    return aligned


def summarize(events, clocks, vm, loop, host, epoch, start, end):
    convert, sync = calibration(clocks["clock_start"], clocks["clock_stop"])
    readings = {"guest": vm, "loop": loop, "host": relative_host(host, convert)}
    left, right, duration = epoch + start * NS, epoch + end * NS, end-start
    require(convert(sync["start"]["host_ns"]) < left < right < convert(sync["end"]["host_ns"]),
            "trial outside clock calibration")
    metrics = {k: timer_bins(rows, left, duration) for k, rows in readings.items()}
    counters, uncertain = counter_bins(vm, left, duration)
    metrics.update(counters)
    counts = group_seconds(events, start, end)
    conditions = {k: indicators(metrics[k], PERIOD if k in readings else WAIT, counts["miss"])
                  for k in ("guest", "loop", "host", "engine_wait", "fixture_wait")}
    split = {"miss": [], "clean": [], "high_engine_wait": [], "low_engine_wait": [], "unobserved_wait": []}
    for i, wait in enumerate(counters["engine_wait"]):
        split["miss" if counts["miss"][i] else "clean"].append(i)
        split["unobserved_wait" if wait is None else "high_engine_wait" if wait >= WAIT else "low_engine_wait"].append(i)
    return {
        "clock": sync, "placement": audit(vm, clocks["placement"], left, right),
        "timers": {k: series(rows, left, duration) for k, rows in readings.items()},
        "one_second": {k: summarize_bins(indices, metrics, counts) for k, indices in split.items()},
        "thresholds_ns": {"timer": PERIOD, "wait": WAIT}, "indicators": conditions,
        "engine_wait_threshold_ambiguous_seconds": uncertain,
        "misses_by_joint_signal": joint_signal(counts, metrics),
        "successful_short_ms_by_start_second": {
            k: conditional(events, start, metrics[k], PERIOD if k in readings else WAIT) for k in conditions
        },
    }


def joint_signal(counts, metrics):
    observed = Counter()
    keys = ("host", "guest", "loop", "engine_wait")
    for i, n in enumerate(counts["miss"]):
        if n:
            if any(metrics[k][i] is None for k in keys):
                observed["unknown"] += n
            else:
                hit = [k for k in keys if metrics[k][i] >= (WAIT if k == "engine_wait" else PERIOD)]
                observed["+".join(hit) if hit else "none"] += n
    return dict(observed)
