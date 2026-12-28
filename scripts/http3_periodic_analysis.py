"""Explain moving legacy scans and compare paired full dumps on a fixed schedule."""
import gzip
import json
from collections import Counter
from itertools import pairwise
from statistics import median

import http3_queue_survey_analysis as analysis
from http3_dispatch_analysis import require
from http3_queue_survey_analysis import account, survey

DOMAINS = ("edge", "app", "tls", "quic", "engine")
PHASES = {"first": (0, 1), "kernel": (1, 2), "last": (2, 3), "total": (0, 3)}


def backlog(row):
    return any(v[1] or v[3] for k, v in row["kernel"].items() if k in account.PRIVATE)


def durations(rows, phases=PHASES):
    return {key: median(row["time_ns"][b]-row["time_ns"][a] for row in rows) if rows else None
            for key, (a, b) in phases.items()}


def diagnosis(rows, start, duration):
    """Do not assume all providers replied at the same instant."""
    measured = [r for r in rows if start <= r["elapsed_s"] < start+duration]
    queued = [r for r in measured if backlog(r)]
    complete = [r for r in queued if r.get("changes") is not None]
    changed = Counter(dict.fromkeys(DOMAINS, 0))
    for row in queued:
        left, right = (account.revisions(row[key]) for key in ("first", "last"))
        changed.update(name for name, a, b in zip(DOMAINS, left, right, strict=True) if a != b)

    def differs(key):
        return sum(account.revisions(r[key]) != tuple(r["changes"]["versions"]) for r in complete)

    return {"observations": len(measured), "private_backlog": len(queued), "phase_median_ns": durations(measured),
            "backlogged_median_ns": durations(queued), "stable_backlog": sum(r["stable"] for r in queued),
            "witnesses": sum(account.private_backlog(r) for r in queued), "changed_by_role": dict(changed),
            "pre_kernel_available": len(complete), "pre_kernel_changed": differs("first"),
            "after_copy_changed": differs("last")}


def revisions(state):
    if state is None:
        return None
    return [state["steps"], *state["versions"], state["managed"], state["app_steps"]]


def advance(before, current):
    if current is None:
        return before
    require(account.numbers(current, 8), "invalid outer revision layout")
    steps, edge, fixture, tls, quic, engine, managed, app_steps = current
    require(steps == edge+tls+quic+engine+managed+app_steps and app_steps <= fixture, "incorrect transition total")
    if before is not None:
        require(all(a <= b for a, b in zip(before, current, strict=True)), "backward queue publication")
        # A fixture revision includes byte amounts. Every fixture publish
        # increments the revision, potentially by more than one.
        turns = app_steps - before[7]
        require((fixture == before[2] and not turns) or 0 < turns <= fixture-before[2],
                "fixture version and publication count disagree")
    return current


def timeline(entry, origin, previous_tick, previous_end, last):
    outer = entry["outer_ns"]
    require(account.numbers(outer, 4) and all(a < b for a, b in pairwise(outer))
            and previous_end < outer[0] and len(entry["outer"]) == 2, "invalid outer bracket")
    tick = entry["tick"]
    require(account.numbers([tick], 1) and tick == (outer[0]-origin)//survey.PERIOD_NS
            and tick > previous_tick, "unexpected periodic tick")
    first, final = entry["outer"]
    last = advance(last, first)
    if "skip" in entry:
        require(entry["skip"] == "contended" and set(entry) == {"skip", "time", "tick", "outer", "outer_ns"}
                and account.numbers([entry["time"]], 1), "fixed schedules cannot drop inactive scans")
        left = right = entry["time"]
    else:
        require(entry["regular"] is True and account.numbers([entry["raced"]], 1), "expected scheduled scan")
        left, *_, right = entry["time_ns"]
        for key in ("first", "last"):
            last = advance(last, revisions(entry[key]))
    require(left-outer[1] >= survey.PAD_NS and outer[2]-right >= survey.PAD_NS, "truncated comparison span")
    return tick, outer[3], advance(last, final)


def examine(entry, seq, origin, counts):
    row = analysis.observation(entry, seq, origin)
    require(row["stack"].keys() == account.NETWORK and account.numbers(row["stack"].values(), len(account.NETWORK))
            and all(account.numbers(v, len(account.KERNEL)) and v[0] for v in row["kernel"].values()),
            "invalid kernel metrics")
    counts["dumps"] += 1
    counts["counterexamples"] += int(analysis.exposure(row))
    counts["second_contended"] += int(entry["last"] is None)
    counts["socket_state_races"] += int(entry["raced"] > 0)
    if not analysis.complete(entry):
        return None
    row.update(regular=True, tick=entry["tick"], outer=entry["outer"], outer_ns=entry["outer_ns"])
    return row


def decode(path, receipt, *, final=None):
    require(receipt["profile"] == "periodic" and receipt["step_ns"] == survey.PERIOD_NS
            and receipt["pad_ns"] == survey.PAD_NS and receipt["stride"] == 1
            and path.stat().st_size == receipt["bytes"] <= survey.MAX_OUTPUT, "unexpected fixed observation profile")
    counts = Counter()
    rows = []
    tick = end = -1
    last = None
    origin = receipt["origin_ns"]
    with gzip.open(path, "rt") as source:
        for line in source:
            entry = json.loads(line)
            previous = tick
            tick, end, last = timeline(entry, origin, tick, end, last)
            counts["skipped"] += tick-previous-1
            counts["ticks"] += 1
            counts["outer_contended"] += int(None in entry["outer"])
            if "skip" in entry:
                counts["contended"] += 1
            elif (row := examine(entry, len(rows)+1, origin, counts)) is not None:
                rows.append(row)
            require(counts["ticks"] <= survey.MAX_TICKS and counts["dumps"] <= survey.MAX_DUMPS, "observer overflow")
    require(all(counts[k] == receipt[k] for k in ("ticks", "dumps", "skipped")), "missing periodic observations")
    advance(last, revisions(final))
    counts["complete"] = len(rows)
    account.validate(rows, "sustained")
    return rows, dict(counts)


def eligible(rows, probes, start, duration):
    for row in rows:
        elapsed = row["elapsed_s"]
        if not (start <= elapsed < start+duration and row["stable"] and backlog(row)):
            continue
        left, *_, right = row["time_ns"]
        if not analysis.REQUIRED <= row["kernel"].keys() or analysis.overlaps(probes, left, right):
            continue
        if account.private_backlog(row):
            yield int((elapsed-start)//300), row


def paired(rows, probes, start, duration):
    """Compare only the exact same kernel observation at different widths."""
    bins = (duration+299)//300
    phases = [{key: [0]*bins for key in ("witnesses", "wide", "paired", "paired_wide")} for _ in range(survey.PHASES)]
    totals = {key: [0]*bins for key in (*phases[0], "moving", "unavailable")}
    changes = Counter(dict.fromkeys((*DOMAINS, "managed"), 0))
    inner_times, outer_times = [], []
    for i, row in eligible(rows, probes, start, duration):
        group = phases[row["tick"] % survey.PHASES]
        matched = not any(row["first"]["adapter"]["unmatched"])
        for result in (totals, group):
            result["witnesses"][i] += 1
            result["paired"][i] += int(matched)
        first, last = row["outer"]
        if first is None or last is None:
            totals["unavailable"][i] += 1
            continue
        inner_times.append(row["time_ns"][-1]-row["time_ns"][0])
        outer_times.append(row["outer_ns"][-1]-row["outer_ns"][0])
        if first != last:
            totals["moving"][i] += 1
            changes.update(k for k, a, b in zip(changes.keys(), first[1:7], last[1:7], strict=True) if a != b)
            continue
        for result in (totals, group):
            result["wide"][i] += 1
            result["paired_wide"][i] += int(matched)
    return {**totals, "phases": phases, "movement_by_role": dict(changes),
            "median_narrow_ns": median(inner_times) if inner_times else None,
            "median_wide_ns": median(outer_times) if outer_times else None,
            "phases_covering_every_window": sum(all(p["witnesses"]) for p in phases),
            "wide_phases_covering_every_window": sum(all(p["wide"]) for p in phases)}


def cost(pulses, samples, events, origin, left, right, hz):
    """CPU for the whole guest and for the four server roles over their own sample spans."""
    from summarize_http3_resource_policy import quantiles

    def ticks(row):
        return sum(p["cpu_ticks"] for group in row["roles"].values() for p in group)

    beats = [row for row in pulses if left <= row["monotonic_s"]-origin < right]
    resources = [s for s in samples if left <= s["elapsed_s"] < right]
    require(len(beats) >= 2 and len(resources) >= 2 and hz > 0, "missing CPU measurement")
    require(all(a["monotonic_s"] < b["monotonic_s"] and a["usage_us"] <= b["usage_us"]
                and a["vm_total_ticks"] < b["vm_total_ticks"] and a["vm_idle_ticks"] <= b["vm_idle_ticks"]
                for a, b in pairwise(beats)), "guest CPU counter reset")
    require(all(a["elapsed_s"] < b["elapsed_s"] and ticks(a) <= ticks(b) for a, b in pairwise(resources)),
            "server CPU counter reset")
    first, last = beats[0], beats[-1]
    guest_s = last["monotonic_s"] - first["monotonic_s"]
    server_s = resources[-1]["elapsed_s"] - resources[0]["elapsed_s"]
    idle = last["vm_idle_ticks"]-first["vm_idle_ticks"]
    total = last["vm_total_ticks"]-first["vm_total_ticks"]
    shorts = {}
    for lane in ("h2", "h3"):
        durations = [1000*(r["end_s"]-r["start_s"]) for r in events if r["op"] == "short" and r["lane"] == lane
                     and r["outcome"] == "ok" and left <= r["start_s"] < right]
        shorts[lane] = {**quantiles(durations), "n": len(durations)}
    return {"start_s": left, "end_s": right, "guest_window_s": round(guest_s, 6), "shorts": shorts,
            "guest_cpu_cores": round((last["usage_us"]-first["usage_us"])/1e6/guest_s, 6),
            "server_cpu_cores": round((ticks(resources[-1])-ticks(resources[0]))/hz/server_s, 6),
            "vm_idle_percent": round(100*idle/total, 3), "server_window_s": round(server_s, 6)}


def open_at_miss(events, miss):
    wake = miss["dispatch_ns"]["wake"]
    return [r for r in events if r["op"] == miss["op"] and r["outcome"] == "ok"
            and r["dispatch_ns"]["start"] <= wake < r["dispatch_ns"]["end"]]


def timer_context(wake, vm, loop, host):
    # Timers in a fixed 1.2 s neighborhood. CPU and wait are differences
    # across the actual guest scheduler samples inside this neighborhood.
    left, right = wake-1_000_000_000, wake+200_000_000
    recent = [r for r in vm if left <= r[0] <= right]
    maxima = {}
    for name, sample in (("guest", recent), ("engine_loop", loop), ("host", host)):
        late = [r[1] for r in sample if left <= r[0] <= right]
        maxima[name] = round(max(late)/1e6, 6) if late else None
    result = {"max_lateness_ms": maxima, "guest_samples": len(recent)}
    if len(recent) > 1:
        for j, key in enumerate(("sample_span_ms", None, "engine_cpu_ms", "engine_wait_ms", "app_cpu_ms", "app_wait_ms")):
            if key:
                result[key] = round((recent[-1][j]-recent[0][j])/1e6, 6)
    return result


def miss_detail(miss, events, engine, edge, timers):
    import http3_dispatch_analysis as timing

    wake = miss["dispatch_ns"]["wake"]
    current = []
    for event in open_at_miss(events, miss):
        d = event["dispatch_ns"]
        s = d["span"]
        ticks, _ = timing.timeline(d, engine[s[4]], edge[s[0], s[4]])
        durations = timing.durations(d["start"], ticks)
        current.append({"lane": event["lane"], "start_s": event["start_s"], "end_s": event["end_s"],
                        "elapsed_ms": round((d["end"]-d["start"])/1e6, 6),
                        "phase_at_wake": timing.phase_at(wake, ticks),
                        "phase_ms": {k: round(v/1e6, 6) for k, v in durations.items()}})
    return {"lane": miss["lane"], "op": miss["op"], "outcome": miss["outcome"], "at_s": miss["start_s"],
            "wake_late_ms": round((wake-miss["dispatch_ns"]["due"])/1e6, 6),
            "sent": "send" in miss["dispatch_ns"], "concurrent_successes": sorted(current, key=lambda x: x["start_s"]),
            "timing": timer_context(wake, *timers)}
