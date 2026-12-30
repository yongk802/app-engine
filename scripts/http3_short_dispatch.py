"""Replay client dispatch from complete guest archives without changing the workload."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

import http3_dispatch_analysis as timing
import summarize_http3_upload_study as study
from http3_dispatch_analysis import LANES, LATE, LOCAL, NS, SLOTS, STEP, require
from http3_periodic_proof import p

ORIGINAL = study.ROOT/"benchmarks/results/2026-12-29-http3-p04-upload"
DELIVERY = "d3cdcdac4329a3fb7832e4b263a7cfff741ab06c83de9ea2f8bf91441af261a9"


def visible(rows, left, right):
    """Count previous same-lane workers visible at a wake. A slot also covers emit."""
    active, histogram = [], Counter()
    due = woke = -1
    for row in rows:
        d = row["dispatch_ns"]
        require(due < d["due"] and woke <= d["wake"], "worker schedule reversed")
        due, woke = d["due"], d["wake"]
        active = [entry for entry in active if entry["end"] > woke]
        count = sum(entry["start"] <= woke for entry in active)
        require(count <= SLOTS["short"], "too many concurrent workers")
        if left <= due < right:
            histogram[str(count)] += 1
        if row["outcome"] not in LOCAL:
            active.append(d)
    return dict(histogram)


def attribution(misses):
    """Count slot snapshots separately from unique workers, grouped by originating guest."""
    hits, late, largest = Counter(), [], Counter()
    shared, workers = defaultdict(set), {}
    timers = defaultdict(list)
    full = accounted = 0
    for r in misses:
        require(r["op"] == "short" and r["outcome"] in LOCAL and r["sent"] is False, "not an unsent short")
        guest = r.get("guest", "")
        for clock, value in r["timing"]["max_lateness_ms"].items():
            if value is not None:
                timers[clock].append(value)
        if r["outcome"] == LATE:
            late.append(r["wake_late_ms"])
            shared[guest, r["at_s"]].add(r["lane"])
            continue
        full += 1
        active = [c for c in r["concurrent_successes"] if c["lane"] == r["lane"]]
        require(len(active) <= SLOTS["short"], "unexpected same-lane occupancy")
        accounted += int(len(active) == SLOTS["short"])
        for c in active:
            hits[c["phase_at_wake"]] += 1
            key = guest, c["lane"], c["start_s"], c["end_s"]
            phases = c["phase_ms"]
            require(workers.setdefault(key, phases) == phases, "worker duration changed")
    for phases in workers.values():
        largest[max(phases, key=phases.get)] += 1
    durations = Counter()
    for phases in workers.values():
        durations.update(phases)
    return {
        "misses": full+len(late), "queue_full": full, "late": len(late), "full_with_six": accounted,
        "both_late_targets": sum(group == set(LANES) for group in shared.values()),
        "late_wake_ms": sorted(late), "slot_hits": dict(hits), "distinct_workers": len(workers),
        "worker_largest_phase": dict(largest), "unique_worker_ms": {k: round(v, 6) for k, v in durations.items()},
        "timer_context_ms": {k: {"samples": len(v), "median": median(v), "max": max(v),
                                  "at_least_100_ms": sum(t >= 100 for t in v)} for k, v in timers.items()},
    }


def original():
    path = ORIGINAL/"delivery.json"
    require(p.joint.digest(path) == DELIVERY, "changed prior delivery report")
    prior = p.read(path)
    require(prior["complete"], "prior study incomplete")
    examples = []
    for name, row in prior["failures"].items():
        data = row["local_misses"]
        require(len(data["examples"]) == data["count"] == row["outcomes"]["all_unexpected"]
                and row["only_unsent_short_calls"], "prior local loss mismatch")
        examples.extend({**m, "guest": name} for m in data["examples"])
    return attribution(examples)


def details(path, run, events):
    """Replay every miss, including any beyond the historical 32-example display limit."""
    misses = [r for r in events if r["op"] == "short" and r["outcome"] in LOCAL]
    if not misses:
        return []
    engine, edge = (p.buffers.load_prefixed(path, k) for k in p.dispatch.BODIES)
    engines = timing.body_index(engine)
    edges, _ = timing.edge_index(events, edge)
    vm, loop, host = (p.buffers.load_prefixed(path, k) for k in p.dispatch.PULSES[:3])
    dispatch = run["dispatch"]
    adjust, _ = p.dispatch.scheduling.calibration(dispatch["clock_start"], dispatch["clock_stop"])
    timers = vm, loop, [(adjust(t), gap) for t, gap in host]
    return [p.periods.miss_detail(m, events, engines, edges, timers) for m in misses]


def lane_stats(events, epoch, lane):
    rows = sorted((r for r in events if r["lane"] == lane and r["op"] == "short"),
                  key=lambda r: r["dispatch_ns"]["due"])
    left, right = epoch + 300*NS, epoch + 1500*NS
    selected = [r for r in rows if left <= r["dispatch_ns"]["due"] < right]
    measured = [r for r in rows if 300 <= r["start_s"] < 1500]
    workers = [r["dispatch_ns"] for r in selected if r["outcome"] == "ok"]
    lag = [r["dispatch_ns"]["wake"]-r["dispatch_ns"]["due"] for r in selected]
    counts = visible(rows, left, right)
    require(len(rows) == 15_000 and len(selected) == 12_000 == sum(counts.values()), "wrong short workload")
    return {
        "scheduled": len(selected), "by_due": dict(Counter(r["outcome"] for r in selected)),
        "by_start": dict(Counter(r["outcome"] for r in measured)),
        "all_outcomes": dict(Counter(r["outcome"] for r in rows)),
        "visible_at_wake": counts, "wake_lag_ms": timing.stats(lag),
        "wake_at_least_5ms": sum(v >= 5_000_000 for v in lag),
        "wake_at_least_100ms": sum(v >= STEP["short"] for v in lag),
        "worker_ms": timing.stats(d["end"]-d["start"] for d in workers),
        "due_to_end_ms": timing.stats(d["end"]-d["due"] for d in workers),
        "worker_at_least_600ms": sum(timing.is_slow("short", d["end"]-d["start"]) for d in workers),
    }


def guest(path, compact):
    study.verify_files(path, compact["files"])
    run = p.read(path/"run.json")
    events = p.buffers.load_prefixed(path, "sustained")
    epoch = timing.schedule_origin(events, 1500)
    outcomes = p.dispatch.baseline.outcomes(events, 300, 1200)
    require(epoch == compact["trace"]["epoch_ns"] and outcomes == compact["outcomes"]
            and run["source_run_sha256"] == compact["source_run_sha256"], "guest recount mismatch")
    misses = details(path, run, events)
    lanes = {lane: lane_stats(events, epoch, lane) for lane in LANES}
    require(len(misses) == sum(row["all_outcomes"].get(k, 0) for row in lanes.values() for k in LOCAL),
            "missing short outcome")
    return {"outcomes": outcomes, "lanes": lanes, "misses": misses,
            "source_run_sha256": run["source_run_sha256"], "archive_sha256": study.diag.POLICY.sha_table(compact["files"])}


def summary(rows):
    def total(field):
        return sum(r["outcomes"][field] for r in rows.values())

    lanes = {}
    for lane in LANES:
        records = [r["lanes"][lane] for r in rows.values()]
        counts = {k: dict(sum((Counter(row[k]) for row in records), Counter()))
                  for k in ("by_due", "by_start", "all_outcomes", "visible_at_wake")}
        tails = {}
        for key in ("wake_lag_ms", "worker_ms", "due_to_end_ms"):
            values = [r[key]["p95"] for r in records]
            tails[key] = median(values) if values and None not in values else None
        lanes[lane] = {
            **counts, "median_guest_p95_ms": tails,
            **{k: sum(r[k] for r in records)
               for k in ("scheduled", "wake_at_least_5ms", "wake_at_least_100ms", "worker_at_least_600ms")},
        }
    observed = attribution([{**r, "guest": name} for name, guest in rows.items() for r in guest["misses"]])
    return {"guests": len(rows), "lanes": lanes, "attribution": observed,
            "delivery": {key: total(key) for key in (*study.DELIVERY, "all_offered")}}


def replay(root, archives, *, isolate_client):
    plan, guests, _ = study.diagnostic_guests(root, partial=False, isolate_client=isolate_client)
    rows = {}
    for name in plan["order"]:
        record = study.diag.read(root/"diagnostic"/(name+".json.gz"))
        rows[name] = guest(archives/name, record)
        require(rows[name]["archive_sha256"] == guests[name]["archive_sha256"], "different guest inputs")
    overall = summary(rows)
    if not isolate_client:
        require(overall["attribution"] == original(), "recount differs from the original 36 misses")
    return {
        "isolated": isolate_client, "guests": rows, "overall": overall,
        "paired": summary({k: v for k, v in rows.items() if k.startswith("pair-")}),
        "arms": {arm: summary({k: v for k, v in rows.items() if k.startswith("pair-") and k.endswith("/"+arm)})
                 for arm in ("optimized", "fixed")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--isolate-client", action="store_true")
    args = parser.parse_args()
    data = replay(args.root, args.archives, isolate_client=args.isolate_client)
    print(json.dumps(data, indent=2, sort_keys=True, allow_nan=False))
    result = data["overall"]["delivery"]
    return int(bool(result["all_unexpected"] or result["invalid_successes"]))


if __name__ == "__main__":
    raise SystemExit(main())
