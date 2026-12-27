"""Verify the independent survey without borrowing credit from one-socket observations."""
import gzip
import json
from bisect import bisect_right
from collections import Counter
from itertools import pairwise

import http3_joint_accounting as account
import http3_queue_accounting as ledger
import queue_survey as survey
from http3_dispatch_analysis import require
from http3_queue_accounting import q

REQUIRED = account.PRIVATE | {"public_tcp:edge", "public_tcp:client", "public_udp:edge"}


def overlaps(probes, start, end):
    index = bisect_right(probes, (end, float("inf")))
    return index > 0 and start <= probes[index-1][1]


def actor(compact):
    levels = compact["levels"]
    require(account.numbers(levels, 2*len(q.NAMES)) and account.numbers(compact["versions"], 5)
            and account.numbers([compact["steps"], compact["managed"]], 2)
            and all(b <= a for a, b in zip(levels[::2], levels[1::2], strict=True)), "bad queue snapshot")
    gauges = [levels[n:n+2] for n in range(0, len(levels), 2)]
    for g, column in enumerate(ledger.COLUMNS):
        sizes = [slot[column] for slot in compact["slots"]]
        require(gauges[g] == [sum(sizes), max(sizes, default=0)], "inconsistent anonymous adapter totals")
    state = ledger.legacy({**compact, "gauges": gauges})
    state["engine"]["ledger_steps"] = compact["steps"]
    state["engine"]["managed_io"] = [compact["managed"], *gauges[-2:]]
    account.check_levels(state, lazy_ingress=False)
    return state


def observation(entry, seq, origin):
    times = entry["time_ns"]
    require(account.numbers(times, 4) and all(a < b for a, b in pairwise(times))
            and "public_udp:edge" in entry["kernel"], "incomplete namespace scan")
    left = actor(entry["first"])
    if not entry["regular"]:
        require(ledger.relevant_legacy(left), "activity trigger absent")
    right = entry["last"]
    row = {"sequence": seq, "time_ns": times, "elapsed_s": (times[0]-origin)/ledger.NS,
           "kernel": entry["kernel"], "stack": entry["stack"], "first": left,
           "last": actor(right) if right is not None else None, "stable": entry["same"]}
    if right is None:
        require(not row["stable"], "unfenced observation marked stable")
    else:
        require(right["steps"] >= entry["first"]["steps"] and right["managed"] >= entry["first"]["managed"]
                and account.coherent(row) is row["stable"]
                and row["stable"] is (right["steps"] == entry["first"]["steps"]), "inconsistent survey stability")
    return row


def counts(entry, start, last_tick, last_period):
    t0 = entry["time"] if "skip" in entry else entry["time_ns"][0]
    t = entry["tick"]
    require(t == (t0-start)//survey.STEP_NS and t > last_tick, "bad survey tick")
    regular = t//survey.STRIDE > last_period
    reason = entry.get("skip")
    if reason == "inactive":
        require(not regular and account.numbers(entry["levels"], 2) and not all(entry["levels"]), "hidden active scan")
    elif reason != "contended":
        require(reason is None and entry["regular"] is regular and account.numbers([entry["raced"]], 1),
                "unexpected activity or incomplete scan")
    return t, survey.advance(last_period, entry)


def complete(entry):
    return entry["last"] is not None and entry["raced"] == 0


def exposure(row):
    # Keep adverse evidence even when the second lock could not be taken.
    return (account.outside_limits(row["first"]) or bool(row["last"] and account.outside_limits(row["last"]))
            or any(v[4] > account.STREAM_LIMIT or v[3] > account.ADAPTER_LIMIT
                   for k, v in row["kernel"].items() if k in account.PRIVATE))


def decode(path, receipt):
    require(receipt["step_ns"] == survey.STEP_NS and receipt["stride"] == survey.STRIDE
            and path.stat().st_size == receipt["bytes"] <= survey.MAX_OUTPUT, "wrong scan settings or truncated file")
    rows = []
    stats = Counter()
    start = receipt["origin_ns"]
    tick = period = -1
    steps = 0
    with gzip.open(path, "rt") as stream:
        for line in stream:
            entry = json.loads(line)
            old = tick
            tick, period = counts(entry, start, tick, period)
            stats["skipped"] += tick-old-1
            stats["ticks"] += 1
            if "skip" in entry:
                stats[entry["skip"]] += 1
                continue
            stats["dumps"] += 1
            row = observation(entry, len(rows)+1, start)
            require(steps <= entry["first"]["steps"], "mutation ledger ran backwards")
            steps = (entry["last"] or entry["first"])["steps"]
            stats["counterexamples"] += int(exposure(row))
            stats["second_contended"] += int(entry["last"] is None)
            stats["socket_state_races"] += int(entry["raced"] > 0)
            if complete(entry):
                row["regular"] = entry["regular"]
                rows.append(row)
                stats["regular" if row["regular"] else "triggered"] += 1
    require(stats["ticks"] <= survey.MAX_TICKS and stats["dumps"] <= survey.MAX_DUMPS
            and all(stats[k] == receipt[k] for k in ("ticks", "dumps", "skipped")), "missing survey activity")
    stats["complete"] = len(rows)
    account.validate(rows, "sustained")
    return rows, dict(stats)


def independent(rows, probes, start, duration, *, guard_ns=0):
    """Exclude brackets that overlap the single-socket read callback or lack live endpoints."""
    bins = (duration+299)//300
    counts, paired, systematic = [0]*bins, [0]*bins, [0]*bins
    overlapping = missing = 0
    for row in rows:
        elapsed = row["elapsed_s"]
        if not start <= elapsed < start+duration or not account.private_backlog(row):
            continue
        if overlaps(probes, row["time_ns"][0]-guard_ns, row["time_ns"][-1]+guard_ns):
            overlapping += 1
            continue
        if not REQUIRED <= row["kernel"].keys():
            missing += 1
            continue
        i = int((elapsed-start)//300)
        counts[i] += 1
        paired[i] += int(not any(row["first"]["adapter"]["unmatched"]))
        systematic[i] += int(row["regular"])
    return {"witnesses": counts, "paired": paired, "regular": systematic, "overlapping": overlapping,
            "incomplete_hops": missing}
