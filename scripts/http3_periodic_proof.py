"""Offline evidence for the original and fixed P04 periodic readers.

Neither the guest nor the original checks import this module.
"""
import gzip
import json
from collections import Counter
from itertools import pairwise
from statistics import median

import http3_periodic_cadence as cadence
import summarize_http3_periodic as p

WINDOWS = (p.joint.END - p.joint.START) // 300


def control(path, run):
    if run["joint"] != {"version": 1, "pressure_interval_s": 0.041,
                        "sustained_interval_s": 0.487, "remaining_endpoints": 0}:
        raise ValueError("original control settings changed")
    result = {}
    for phase in ("sustained", "pressure-h2", "pressure-h3", "pressure-duplex", "pressure-aggregate"):
        rows = p.buffers.load_prefixed(path, phase+"-joint")
        gaps = [b["time_ns"][0]-a["time_ns"][-1] for a, b in pairwise(rows)]
        # joint_probe.observe waits for completion OR a timeout after each scan.
        # The terminal wake can legally interrupt the final sleep.
        delay = 487_000_000 if phase == "sustained" else 41_000_000
        if len(gaps) < 2 or min(gaps[:-1]) < delay or gaps[-1] <= 0:
            raise ValueError("original reader cadence changed")
        result[phase] = {"scans": len(rows), "minimum_delay_ns": min(gaps[:-1]),
                         "median_delay_ns": median(gaps[:-1]), "final_delay_ns": gaps[-1]}
    return result


def calibrated(run):
    checks = run["queue_changes"]["calibration"]
    return (p.analysis.ledger.calibrated(checks)
            and run["queue_survey"]["calibration"] == p.joint_probe.kernel_stats(checks["full"]))


def original(measurement):
    """The joint_measurement predicate in summarize_http3_dispatch.long_checks."""
    counts = measurement["private_backlog_per_bin"]
    if len(counts) != WINDOWS or WINDOWS != 6:
        raise ValueError("P04 requires six measured windows")
    return (measurement["covered"] and measurement["valid"]
            and min(counts) > 0 and measurement["fully_paired_samples"] > 0)


class Exclusions:
    """Search each ordered set independently. Spans can nest across readers."""

    def __init__(self, exact, legacy):
        for spans in exact, legacy:
            if (not spans or any(a >= b for a, b in spans)
                    or any(a[1] >= b[0] for a, b in pairwise(spans))):
                raise ValueError("missing, intersecting or unordered intervals")
        self.exact = exact
        self.legacy = legacy

    def reason(self, start, end):
        if p.analysis.overlaps(self.exact, start, end):
            return "exact"
        if p.analysis.overlaps(self.legacy, start, end):
            return "legacy"
        return None


def compact_table(state):
    """Project a cumulative ledger to the anonymous, live columns actually sampled."""
    live = {k: state[k] for k in ("steps", "versions", "managed", "app_steps", "slots", "unmatched")}
    live["levels"] = [v for gauge in state["gauges"] for v in gauge[:2]]
    return live


def _shared(snapshot):
    # The compact reader never measures worker memory. Normalize lazy zero gauges.
    adapter = snapshot["adapter"]
    return (adapter["slots"], adapter["unmatched"], *(
        {name: pair for name, pair in snapshot[key]["bytes"].items() if pair != [0, 0]}
        for key in p.analysis.ledger.GROUP
    ))


class Agreement:
    """Compare only at identical revisions. Socket queues change independently."""

    def __init__(self, legacy):
        self.states = {}
        self.tables = {}
        self.counts = Counter()
        self.revisions = set()
        self.steps = set()
        for row in legacy:
            for key in ("first", "last"):
                state = row[key]
                revision = p.account.revisions(state)
                if _shared(self.states.setdefault(revision, state)) != _shared(state):
                    raise ValueError("conflicting original snapshots at one revision")
            if row["changes"] is not None:
                table = compact_table(row["changes"])
                if self.tables.setdefault(table["steps"], table) != table:
                    raise ValueError("conflicting queue tables at one step")

    def observe(self, raw, *, credit=False):
        revision, step = tuple(raw["versions"]), raw["steps"]
        if revision in self.states:
            levels = raw["levels"]
            data = {**raw, "gauges": [levels[j:j+2] for j in range(0, len(levels), 2)]}
            equal = p.analysis.ledger.aligned(self.states[revision], data)
            self.counts["equal_snapshots" if equal else "different_snapshots"] += 1
            if equal and credit:
                self.revisions.add(revision)
        if step in self.tables:
            equal = self.tables[step] == raw
            self.counts["equal_tables" if equal else "different_tables"] += 1
            if equal and credit:
                self.steps.add(step)

    def report(self):
        c = self.counts
        return {
            "equal_snapshots": c["equal_snapshots"], "different_snapshots": c["different_snapshots"],
            "equal_tables": c["equal_tables"], "different_tables": c["different_tables"],
            "measured_unique_revisions": len(self.revisions), "measured_unique_steps": len(self.steps),
            "verified": bool(self.revisions and self.steps and not c["different_tables"]
                             and not c["different_snapshots"]),
        }


def sufficient(group):
    witnesses, paired = group["witnesses"], group["paired"]
    return (len(witnesses) == len(paired) == WINDOWS and min(witnesses) > 0
            and sum(paired) > 0 and all(0 <= p <= n for p, n in zip(paired, witnesses, strict=True)))


class Windows:
    """Partition the original positive readings. No other reader supplies credit."""

    def __init__(self, start_ns, duration_s, exclusions):
        self.start = start_ns
        self.end = start_ns + duration_s*p.analysis.ledger.NS
        bins = (duration_s+299)//300
        self.exclusions = exclusions
        self.observations = [0]*bins
        self.counts = {name: {"witnesses": [0]*bins, "paired": [0]*bins}
                       for name in ("raw", "outside_exact", "isolated")}
        self.excluded = {reason: {"witnesses": 0, "paired": 0}
                         for reason in ("exact", "missing_endpoint", "legacy", "boundary")}
        self.first_tick = [None]*bins
        self.paired_tick = [None]*bins

    def add(self, row):
        # Only complete, race-free rows returned by periods.examine enter here.
        start, *_, end = row["time_ns"]
        width = 300*p.analysis.ledger.NS
        window = (start - self.start)//width
        if not self.start <= start < self.end:
            return
        self.observations[window] += 1
        if not p.account.private_backlog(row):
            return
        paired = int(not any(row["first"]["adapter"]["unmatched"]))
        reason = self.exclusions.reason(start, end)
        if reason != "exact" and not p.analysis.REQUIRED <= row["kernel"].keys():
            reason = "missing_endpoint"
        if reason is None and end >= min(self.end, self.start + (window+1)*width):
            reason = "boundary"
        if reason:
            self.excluded[reason]["witnesses"] += 1
            self.excluded[reason]["paired"] += paired
        else:
            if self.first_tick[window] is None:
                self.first_tick[window] = row["tick"]
            if paired and self.paired_tick[window] is None:
                self.paired_tick[window] = row["tick"]
        for name, counts in self.counts.items():
            if name == "outside_exact" and reason in ("exact", "missing_endpoint"):
                continue
            if name == "isolated" and reason:
                continue
            counts["witnesses"][window] += 1
            counts["paired"][window] += paired

    def report(self):
        return {**self.counts, "observations": self.observations, "excluded": self.excluded,
                "first_isolated_tick": self.first_tick, "first_isolated_pair_tick": self.paired_tick}


def reconciled(counts, measured, independent, full):
    raw, active, isolated = (counts[k] for k in ("raw", "outside_exact", "isolated"))
    excluded = counts["excluded"]
    return (
        sum(counts["observations"]) == measured["observations"]
        and sum(raw["witnesses"]) == measured["private_backlog_samples"]
        and sum(raw["paired"]) == measured["fully_paired_samples"]
        and (not full or raw["witnesses"] == measured["private_backlog_per_bin"])
        and all(active[k] == independent[k] for k in active)
        and excluded["exact"]["witnesses"] == independent["overlapping"]
        and excluded["missing_endpoint"]["witnesses"] == independent["incomplete_hops"]
        and all(sum(raw[k]) == sum(isolated[k]) + sum(e[k] for e in excluded.values()) for k in raw)
    )


def compare_fixed(path, run, primary):
    """Stream a second count, retaining conflicts even from incomplete observations."""
    legacy = p.buffers.load_prefixed(path, "sustained-joint")
    probes = cadence.probe_times(path, run["queue_changes"]["probe"]["events"])
    exclusions = Exclusions(probes, [(r["time_ns"][0], r["time_ns"][-1]) for r in legacy])
    index = Agreement(legacy)
    warmup, duration = (run["workload"][k] for k in ("warmup_s", "measure_s"))
    full = p.profile_for(path.name)[1]
    if (warmup, duration) != ((300, 1800) if full else (2, 20)):
        raise ValueError("unexpected measured interval")
    origin = run["queue_survey"]["origin_ns"]
    start = origin + warmup*p.analysis.ledger.NS
    end = start + duration*p.analysis.ledger.NS
    windows = Windows(start, duration, exclusions)
    stats = Counter()
    tick = last_end = -1
    state = None
    with gzip.open(path/p.survey.FILE) as source:
        for entry in map(json.loads, source):
            previous = tick
            tick, last_end, state = p.periods.timeline(entry, origin, tick, last_end, state)
            stats["skipped"] += tick-previous-1
            stats["ticks"] += 1
            stats["outer_contended"] += int(None in entry["outer"])
            if "skip" in entry:
                stats["contended"] += 1
                continue
            row = p.periods.examine(entry, stats["complete"]+1, origin, stats)
            credit = row is not None and start <= entry["time_ns"][0] and entry["time_ns"][-1] < end
            for key in ("first", "last"):
                if entry[key] is not None:
                    index.observe(entry[key], credit=credit)
            if row is not None:
                stats["complete"] += 1
                windows.add(row)
    counts, agreement = windows.report(), index.report()
    measured = primary["measurement"]
    checks = {
        "calibrated": primary["checks"]["calibration"] and calibrated(run),
        "trace": dict(stats) == primary["whole_run"] and not stats["counterexamples"],
        "same_counts": reconciled(counts, measured, primary["independent"], full),
        "agreement": agreement["verified"],
        "periodic": all(primary["checks"].values()) and not primary["failed_checks"],
    }
    if full:
        checks.update(original=original(measured), isolated=sufficient(counts["isolated"]))
    return {"checks": checks, "agreement": agreement, "windows": counts}
