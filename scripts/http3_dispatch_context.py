"""Check original timer neighborhoods and independent activity during host delays."""
import argparse
import json
from bisect import bisect_left, bisect_right
from collections import Counter
from itertools import pairwise
from pathlib import Path

import summarize_http3_upload_study as study
from http3_dispatch_analysis import LOCAL, NS, STEP, require, schedule_origin
from http3_periodic_proof import p

THRESHOLD = STEP["short"]
TIMERS = ("host", "guest", "engine_loop")


def neighborhood(rows):
    stamps = [row[0] for row in rows]
    high = [t for t, lag, *_ in rows if lag >= THRESHOLD]
    require(all(b > a for a, b in pairwise(stamps)), "invalid timer order")

    def classify(wake):
        left, right = wake-NS, wake+NS//5
        if bisect_left(high, left) < bisect_right(high, right):
            return "late"
        return "below" if bisect_left(stamps, left) < bisect_right(stamps, right) else "unknown"

    return classify


def host_gaps(host, events, left, right, uncertainty):
    guard = max(5_000_000, uncertainty)
    ordered = sorted(events, key=lambda e: e["dispatch_ns"]["due"])
    due = [e["dispatch_ns"]["due"] for e in ordered]
    rows = []
    for t, late in host:
        if late < THRESHOLD or not left <= t < right:
            continue
        begin, end = t-late+guard, t-guard
        selected = ordered[bisect_right(due, begin):bisect_left(due, end)]
        finished = sum(r["outcome"] == "ok" and begin < r["dispatch_ns"]["start"] <= r["dispatch_ns"]["end"] < end
                       for r in selected)
        rows.append({"wake_ns": t, "lateness_ns": late, "scheduled": len(selected),
                     "misses": sum(r["outcome"] in LOCAL for r in selected), "completed_inside": finished})
    return {"observed": len(rows), "guard_ns": guard,
            "scheduled": sum(row["scheduled"] for row in rows),
            "local_misses": sum(row["misses"] for row in rows),
            "completed_inside": sum(row["completed_inside"] for row in rows),
            "with_progress": sum(row["completed_inside"] > 0 for row in rows),
            "longest": max(rows, key=lambda row: row["lateness_ns"], default=None)}


def engine_delays(rows, left, right):
    observed = cpu = elapsed = 0
    for (previous, _, before), (stamp, lag, after) in pairwise(rows):
        require(stamp > previous and after >= before, "invalid engine timer counters")
        if left <= stamp < right and lag >= THRESHOLD:
            observed += 1
            cpu += after-before
            elapsed += stamp-previous
    return {"observed": observed, "thread_cpu_ns": cpu, "elapsed_ns": elapsed,
            "cpu_fraction": round(cpu/elapsed, 6) if elapsed else None}


def signals(rows, events):
    classify = neighborhood(rows)
    groups = Counter()
    misses = Counter()
    for row in events:
        code = classify(row["dispatch_ns"]["wake"])
        groups[code] += 1
        if row["outcome"] in LOCAL:
            misses[code] += 1
    return {"scheduled": dict(groups), "missed": dict(misses)}


def guest(path, compact):
    study.verify_files(path, compact["files"])
    run = p.read(path/"run.json")
    events = p.buffers.load_prefixed(path, "sustained")
    epoch = schedule_origin(events, 1500)
    require(epoch == compact["trace"]["epoch_ns"] and p.dispatch.baseline.outcomes(events, 300, 1200)
            == compact["outcomes"] and not compact["outcomes"]["invalid_successes"], "unexpected guest outcomes")
    left, right = epoch+300*NS, epoch+1500*NS
    selected = [r for r in events if r["op"] == "short" and left <= r["dispatch_ns"]["due"] < right]
    require(len(selected) == 24000, "incomplete short schedule")
    clocks = run["dispatch"]
    convert, sync = p.dispatch.scheduling.calibration(clocks["clock_start"], clocks["clock_stop"])
    uncertainty = max(sync[k]["half_width_ns"] for k in ("start", "end"))
    vm, loop, host = (p.buffers.load_prefixed(path, k) for k in p.dispatch.PULSES[:3])
    mapped = [[convert(t), convert(t)-convert(t-lag)] for t, lag in host]
    groups = {k: signals(rows, selected) for k, rows in zip(TIMERS, (mapped, vm, loop), strict=True)}
    return {"timers": groups, "clock_uncertainty_ns": uncertainty, "epoch_ns": epoch,
            "engine": engine_delays(loop, left, right),
            "host_gaps": host_gaps(mapped, selected, left, right, uncertainty),
            "source_run_sha256": run["source_run_sha256"], "archive_sha256": study.diag.POLICY.sha_table(compact["files"])}


def totals(guests):
    timers = {}
    for k in TIMERS:
        timers[k] = {name: dict(sum((Counter(r["timers"][k][name]) for r in guests.values()), Counter()))
                     for name in ("scheduled", "missed")}
    gaps = {k: sum(r["host_gaps"][k] for r in guests.values())
            for k in ("observed", "completed_inside", "local_misses", "with_progress", "scheduled")}
    engine = {k: sum(r["engine"][k] for r in guests.values())
              for k in ("observed", "elapsed_ns", "thread_cpu_ns")}
    return {"timers": timers, "host_gaps": gaps, "engine": engine, "guests": len(guests)}


def replay(root, archives, *, isolate_client):
    plan, guests, _ = study.diagnostic_guests(root, partial=False, isolate_client=isolate_client)
    records = {}
    for name in plan["order"]:
        record = study.diag.read(root/"diagnostic"/(name+".json.gz"))
        rows = guest(archives/name, record)
        require(rows["archive_sha256"] == guests[name]["archive_sha256"], "archive mismatch")
        records[name] = rows
    return {"isolated": isolate_client, "guests": records, "summary": totals(records)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--isolate-client", action="store_true")
    args = parser.parse_args()
    print(json.dumps(replay(args.root, args.archives, isolate_client=args.isolate_client),
                     sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
