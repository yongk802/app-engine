"""Account for every scheduled offer and partition observed worker time.

All detailed stamps share Linux CLOCK_MONOTONIC. A phase is an elapsed
interval, possibly including waiting or descheduling at either endpoint.
"""
from bisect import bisect_right
from collections import Counter
from itertools import pairwise

import summarize_http3_joint_memory as joint
from summarize_http3_resource_policy import quantiles

NS = 1_000_000_000
STEP = {"short": NS // 10, "upload": 5 * NS}
SLOTS = {"short": 6, "upload": 1}
LANES = ("h2", "h3")
FULL = "client_queue_full"
LATE = "schedule_miss"
LOCAL = {FULL, LATE}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def stats(values):
    ms = [v / 1e6 for v in values]
    return {**quantiles(ms), "n": len(ms), "max": round(max(ms), 3) if ms else None,
            "mean": round(sum(ms) / len(ms), 3) if ms else None}


def is_slow(op, elapsed):
    return elapsed >= STEP[op] * SLOTS[op]


def check_tick(row, epoch):
    # Go records start_s immediately before the worker stamp and end_s
    # immediately after its final stamp. A miss uses the target and wake.
    t = row["dispatch_ns"]
    start = round(row["start_s"] * NS) + epoch
    end = round(row["end_s"] * NS) + epoch
    tolerance = 1_000_000  # bound on the Go to Linux clock bridge
    require(0 < t["due"] <= t["wake"] + tolerance and start <= end, "bad offer timing")
    if row["outcome"] != LATE:
        require(t["wake"] - t["due"] < STEP[row["op"]] + tolerance, "late tick accepted")
    if row["outcome"] in LOCAL:
        require(set(t) == {"due", "wake"} and start == t["due"] and end <= t["wake"] + tolerance,
                "invalid local miss")
    else:
        require(t["wake"] <= t["start"] <= t["end"] and t["wake"] - tolerance <= start <= t["start"] + tolerance
                and end >= t["end"] - tolerance, "invalid worker interval")


def schedule_origin(events, duration):
    groups = {(lane, op): [] for lane in LANES for op in STEP}
    for row in events:
        if row["op"] in STEP:
            groups[row["lane"], row["op"]].append(row["dispatch_ns"]["due"])
        else:
            require(row["op"] == "sse" and "dispatch_ns" not in row, "unexpected schedule")
    epoch = min(groups["h2", "short"]) - STEP["short"]
    for (_, op), stamps in groups.items():
        targets = range(epoch + STEP[op], epoch + duration * NS + 1, STEP[op])
        require(sorted(stamps) == list(targets), "lost, duplicated or shifted offer")
    for row in events:
        if row["op"] in STEP:
            check_tick(row, epoch)
    return epoch


def ordered(*stamps):
    require(all(type(x) is int and x > 0 for x in stamps) and all(a <= b for a, b in pairwise(stamps)),
            "invalid span order")


def timeline(t, engine, edge):
    """Return disjoint intervals (named end stamps), plus overlapping details."""
    ordered(t["start"], t["send"], t["receive"], t["body"], t["end"])
    ticks = {"prepare": t["send"]}
    details = {"client_after_headers": t["body"] - t["receive"], "client_headers": t["receive"] - t["send"]}
    if engine is None and edge is None:
        require("span" not in t, "unexpected response header")
        ticks["to_headers"] = t["receive"]
    else:
        s = t.get("span", [])
        require(len(s) == 9 and engine and edge and engine[0] == s[4] and edge[0] == s[0], "bad span join")
        require(len(engine) == 7 and len(edge) == 3 and engine[5] >= 0 and engine[6] in (0, 1), "bad socket row")
        ordered(t["send"], *s, t["receive"])
        ordered(s[6], *engine[1:5])
        ordered(s[7], engine[3], edge[2], t["body"])
        ordered(s[8], edge[1], edge[2])
        ticks.update(to_edge=s[0], edge=s[1], private_setup=s[2], backhaul_tls=s[3],
                     to_asgi=s[4], asgi=s[5], managed_headers=s[6], asgi_headers=s[7],
                     to_body_send=engine[3], private_body=edge[2])
        details.update(httpx_first_chunk=engine[2]-engine[1], asgi_body_send=engine[4]-engine[3],
                       private_headers=s[8]-s[7], edge_read=edge[2]-edge[1],
                       headers_to_client=t["receive"]-s[8])
    ticks.update(client_body=t["body"], finish=t["end"])
    return ticks, details


def durations(start, ticks):
    elapsed = {}
    for name, end in ticks.items():
        require(end >= start, "negative phase")
        elapsed[name] = end - start
        start = end
    return elapsed


def phase_at(when, ticks):
    return next(name for name, end in ticks.items() if when < end)


def occupancy(times, workers, limit):
    """Lower bound at a recorded wake. A worker retains its slot through emit."""
    order = sorted(range(len(workers)), key=lambda i: workers[i][0])
    visible = Counter()
    phases = Counter()
    seen = set()
    active = set()
    index = 0
    for when in sorted(times):
        while index < len(order) and workers[order[index]][0] <= when:
            active.add(order[index])
            index += 1
        active = {i for i in active if when < workers[i][1]}
        require(len(active) <= limit, "observed more workers than slots")
        seen.update(active)
        visible[str(len(active))] += 1
        phases.update(phase_at(when, workers[i][2]) for i in active)
    return {"visible": dict(visible), "at_limit": visible[str(limit)], "misses": len(times),
            "phase_hits": dict(phases), "unique_workers": len(seen)}, seen


def missing_boundaries(times, calls, cap):
    starts = sorted(a for a, _, _ in calls)
    ends = sorted(b for _, b, _ in calls)
    gaps = []
    for t in times:
        a, b = bisect_right(starts, t), bisect_right(ends, t)
        if a-b < cap:
            gaps.append({"wake_s": t, "visible": a-b,
                         "last_finish_ms_before": round((t-ends[b-1])*1e3, 6) if b else None,
                         "next_start_ms_after": round((starts[a]-t)*1e3, 6) if a < len(starts) else None})
    return gaps


def previous_lane(rows, op, left, right):
    calls = [(r["start_s"], r["end_s"], {"unknown": r["end_s"]}) for r in rows if r["outcome"] not in LOCAL]
    selected = [r for r in rows if left <= r["start_s"] < right]
    blocked = [r["end_s"] for r in selected if r["outcome"] == FULL]
    late = [r for r in selected if r["outcome"] == LATE]
    occupancy_result, _ = occupancy(blocked, calls, SLOTS[op])
    elapsed = [round((b-a) * NS) for a, b, _ in calls if left <= a < right]
    return {"occupancy": occupancy_result, "worker_ms": stats(elapsed),
            "shortfall_context": missing_boundaries(blocked, calls, SLOTS[op]),
            "slow_workers": sum(is_slow(op, v) for v in elapsed), "late_count": len(late),
            "late_start_s": [r["start_s"] for r in late[:8]],
            "late_ms": stats((r["end_s"]-r["start_s"]) * NS for r in late)}


def previous(events):
    result = {}
    for key, start, stop in (("warmup", 0, 300), ("measured", 300, 2100), ("drain", 2100, float("inf"))):
        groups = {f"{lane}/{op}": previous_lane(select(events, lane, op), op, start, stop)
                  for lane in LANES for op in STEP}
        result[key] = {"groups": groups,
                       "queue_full": sum(v["occupancy"]["misses"] for v in groups.values()),
                       "at_limit": sum(v["occupancy"]["at_limit"] for v in groups.values()),
                       "late": sum(v["late_count"] for v in groups.values())}
    result["dispatch"] = joint.dispatch(events)
    return result


def select(events, lane, op):
    return [r for r in events if r["lane"] == lane and r["op"] == op]


def body_index(rows):
    index = {r[0]: r for r in rows}
    require(len(index) == len(rows), "duplicate body timestamp")
    return index


def resolve_tie(requests, probes):
    # The first positive read must start after ModifyResponse and finish
    # before the client observes a body. Reject ambiguous assignments.
    possible = {d["span"][4]: {i for i, p in enumerate(probes) if d["span"][8] <= p[1] <= p[2] <= d["body"]}
                for d in requests}
    require(len(possible) == len(requests) == len(probes), "unmatched edge observation")
    while possible:
        key = next((k for k, choices in possible.items() if len(choices) == 1), None)
        require(key is not None, "ambiguous or impossible edge join")
        index = possible.pop(key).pop()
        yield key, probes[index]
        for choices in possible.values():
            choices.discard(index)


def edge_index(events, rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row[0], []).append(row)
    calls = {}
    for r in events:
        if r["op"] in STEP and r["outcome"] == "ok":
            d = r["dispatch_ns"]
            calls.setdefault(d["span"][0], []).append(d)
    result = {}
    for stamp, probes in grouped.items():
        if stamp not in calls:  # Extra pressure-phase observations precede the schedule.
            for i, row in enumerate(probes):
                result[stamp, -i-1] = row
        else:
            for key, row in resolve_tie(calls[stamp], probes):
                result[stamp, key] = row
    require(len(rows) == len(result), "lost edge observations")
    return result, sum(len(v) > 1 for v in calls.values())


def join(t, bodies):
    if bodies is None:
        return (*timeline(t, None, None), None)
    span = t.get("span")
    require(span and len(span) == 9, "missing hop timing")
    engine = bodies[0].pop(span[4], None)
    edge = bodies[1].pop((span[0], span[4]), None)
    require(engine and edge, "missing or reused body probe")
    return (*timeline(t, engine, edge), engine[5:])


def budget(workers, indices):
    """Attribute totals for unique workers. Do not add marginal percentiles."""
    total = Counter()
    longest = Counter()
    for i in indices:
        a, b, ticks = workers[i]
        phases = durations(a, ticks)
        require(sum(phases.values()) == b-a, "unallocated time")
        total.update(phases)
        longest[max(phases, key=phases.get)] += 1
    return {"workers": len(indices), "worker_ns": sum(total.values()),
            "phase_ns": dict(total), "largest_phase_counts": dict(longest)}


def longest_workers(workers, measured, epoch):
    # Exploratory, selected after shared-1. Do not use as a latency gate.
    ordered_workers = sorted(measured, key=lambda i: workers[i][1] - workers[i][0], reverse=True)
    worst = {}
    if ordered_workers:
        a, b, ticks = workers[ordered_workers[0]]
        worst = {"start_ns_from_origin": a-epoch, "elapsed_ns": b-a, "phase_ns": durations(a, ticks)}
    n = len(ordered_workers) // 100
    return {"worst": worst, "upper_one_percent": budget(workers, ordered_workers[:n]) if n else None}


def worker_details(rows, op, bodies, start, end, epoch):
    workers, measured, slow, details, sockets = [], [], [], [], []
    for row in rows:
        if row["outcome"] in LOCAL:
            continue
        t = row["dispatch_ns"]
        if row["outcome"] == "ok":
            ticks, extra, socket = join(t, bodies)
        else:
            ticks, extra, socket = {"failed": t["end"]}, {}, None
        if start <= row["start_s"] < end:
            measured.append(len(workers))
            if is_slow(op, t["end"]-t["start"]):
                slow.append(len(workers))
            if extra:
                details.append(extra)
            if socket is not None:
                sockets.append(socket)
        workers.append((t["start"], t["end"], ticks))
    full = [r["dispatch_ns"]["wake"] for r in rows if r["outcome"] == FULL and start <= r["start_s"] < end]
    result, seen = occupancy(full, workers, SLOTS[op])
    return {
        "occupancy": result, "in_progress_at_full": budget(workers, sorted(seen)),
        "exploratory": longest_workers(workers, measured, epoch),
        "slow": budget(workers, slow), "total": budget(workers, measured),
        "worker_ms": stats(workers[i][1] - workers[i][0] for i in measured),
        "phase_ms": columns([durations(workers[i][0], workers[i][2]) for i in measured]),
        "overlapping_ms": columns(details),
        "socket": {"probes": len(sockets), "tcp_nodelay": sum(v[1] for v in sockets),
                   "positive_unsent": sum(v[0] > 0 for v in sockets),
                   "max_unsent_bytes": max((v[0] for v in sockets), default=None)},
    }


def columns(rows):
    return {k: stats(r[k] for r in rows if k in r) for k in sorted({k for r in rows for k in r})}


def group(rows, op, bodies, start, end, epoch):
    result = worker_details(rows, op, bodies, start, end, epoch)
    selected = [row for row in rows if start <= row["start_s"] < end]
    due = [r for r in rows if epoch + start * NS <= r["dispatch_ns"]["due"] < epoch + end * NS]
    stamps = [r["dispatch_ns"] for r in selected]
    return {
        **result,
        "outcomes_by_start": dict(Counter(r["outcome"] for r in selected)),
        "outcomes_by_due": dict(Counter(r["outcome"] for r in due)),
        "wake_lag_ms": stats(t["wake"]-t["due"] for t in stamps),
        "local_miss_lag_ms": {k: stats(r["dispatch_ns"]["wake"]-r["dispatch_ns"]["due"]
                                      for r in selected if r["outcome"] == k) for k in sorted(LOCAL)},
        "launch_ms": stats(t["start"]-t["wake"] for t in stamps if "start" in t),
        "due_to_finish_ms": stats(t["end"]-t["due"] for t in stamps if "end" in t),
    }


def parts(t):
    values = {"worker": t["end"] - t["start"]}
    if "span" in t:
        s = t["span"]
        values.update(to_edge=s[0]-t["send"], backhaul_tls=s[3]-s[2],
                      managed_headers=s[6]-s[5], edge_to_header=s[8]-s[0], headers_to_client=t["receive"]-s[8])
    return values


def paired_short(events, epoch, start, end):
    """Match only by common target, retaining one-sided misses and signed differences."""
    lanes = {lane: {r["dispatch_ns"]["due"]: r for r in select(events, lane, "short")
                    if start*NS <= r["dispatch_ns"]["due"] - epoch < end*NS} for lane in LANES}
    require(lanes["h2"].keys() == lanes["h3"].keys(), "unmatched short target")
    outcomes, slow = Counter(), Counter()
    deltas, gaps = [], []
    for due, h2 in lanes["h2"].items():
        h3 = lanes["h3"][due]
        outcomes[h2["outcome"] + "/" + h3["outcome"]] += 1
        if h2["outcome"] == h3["outcome"] == "ok":
            a, b = h2["dispatch_ns"], h3["dispatch_ns"]
            gaps.append(abs(a["wake"]-b["wake"]))
            x, y = parts(a), parts(b)
            deltas.append({k: y[k]-v for k, v in x.items()})
            first, second = (is_slow("short", p["worker"]) for p in (x, y))
            key = "both" if first and second else "h2" if first else "h3" if second else "neither"
            slow[key] += 1
    return {"paired": len(gaps), "joint_outcomes": dict(outcomes), "both_ok_slow": dict(slow),
            "wake_gap_ms": stats(gaps), "h3_minus_h2_ms": columns(deltas)}


def analyze(events, start, end, bodies):
    epoch = schedule_origin(events, end)
    groups = {f"{lane}/{op}": group(select(events, lane, op), op, bodies, start, end, epoch)
              for lane in LANES for op in STEP}
    return epoch, {"paired_short": paired_short(events, epoch, start, end),
                   "scheduled_with_drain": sum(r["op"] in STEP for r in events), "groups": groups,
                   "other_body_records": [len(index) for index in bodies] if bodies is not None else []}
