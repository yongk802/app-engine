"""Diagnose one long fixed guest. Offset fractions never change its original gate."""
import argparse
import gzip
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path

import http3_periodic_analysis as periods
from http3_dispatch_analysis import require
from http3_periodic_analysis import account, analysis, survey
from summarize_http3_private_tcp import buffers, joint, read
import joint_probe

START, END = joint.START, joint.END
WINDOW = 300
BINS = (END - START) // WINDOW
REASONS = ("contended", "second_contended", "socket_state_race", "no_backlog", "ack_only",
           "moving_backlog", "inactive", "overlap", "missing_hops")
COLUMNS = ("attempts", "witnesses", "paired", "wide", "paired_wide", "moving", "unavailable")


def empty_phase():
    return {**{k: [0]*BINS for k in COLUMNS}, "skipped": 0,
            "rejected": {name: [0]*BINS for name in REASONS}}


def rejection(row, probes):
    """Attribute each complete scan to its first failed condition, if any."""
    if not periods.backlog(row):
        # A nonempty transmit queue can be waiting only for acknowledgements.
        return "ack_only" if row["stable"] and account.simultaneous(row) else "no_backlog"
    if not row["stable"]:
        return "moving_backlog"
    if not account.private_backlog(row):
        return "inactive"
    if probes is not None:
        if analysis.overlaps(probes, row["time_ns"][0], row["time_ns"][-1]):
            return "overlap"
        if not analysis.REQUIRED <= row["kernel"].keys():
            return "missing_hops"
    return None


def backlog_revisions(rows):
    """The extra table copy falls between the first group and the kernel read."""
    counts = dict.fromkeys(("unavailable", "unchanged", "before_only", "after_only", "both"), 0)
    for row in rows:
        if not periods.backlog(row):
            continue
        if row["changes"] is None:
            counts["unavailable"] += 1
            continue
        middle = tuple(row["changes"]["versions"])
        before = account.revisions(row["first"]) != middle
        after = account.revisions(row["last"]) != middle
        counts[("unchanged", "before_only", "after_only", "both")[before + 2 * after]] += 1
    return counts


def legacy_diagnostic(rows):
    account.validate(rows, "sustained")
    measured = joint.measured_joints(rows)
    selected = joint.selected(rows, START, END)
    result = empty_phase()
    for row in selected:
        i = int((row["elapsed_s"] - START) // WINDOW)
        result["attempts"][i] += 1
        reason = rejection(row, None)
        if reason:
            result["rejected"][reason][i] += 1
        else:
            result["witnesses"][i] += 1
            result["paired"][i] += int(not any(row["first"]["adapter"]["unmatched"]))
    require(result["witnesses"] == measured["private_backlog_per_bin"]
            and sum(result["paired"]) == measured["fully_paired_samples"], "legacy recount drift")
    # Exactly the four conditions from summarize_http3_dispatch.long_checks.
    checks = {"covered": measured["covered"], "valid": measured["valid"],
              "all_windows": min(measured["private_backlog_per_bin"]) > 0,
              "paired": measured["fully_paired_samples"] > 0}
    return {k: result[k] for k in ("attempts", "witnesses", "paired")} | {
        "joint_measurement": all(checks.values()), "checks": checks,
        "rejected": {k: result["rejected"][k] for k in ("no_backlog", "ack_only", "moving_backlog", "inactive")},
        "backlog_revisions": backlog_revisions(selected),
        "diagnosis": periods.diagnosis(rows, START, END-START),
    }


def fractions(offsets, witnesses, paired):
    """Exact [numerator, denominator] fractions over every starting offset."""
    pairs = [(o[witnesses], o[paired]) for o in offsets]
    n = len(pairs)
    return {
        "all_windows": [sum(all(w) for w, p in pairs), n],
        "all_windows_and_pair": [sum(all(w) and any(p) for w, p in pairs), n],
        "paired_anywhere": [sum(any(p) for w, p in pairs), n],
        "paired_every_window": [sum(all(p) for w, p in pairs), n],
        "witness_by_window": [[sum(w[i] > 0 for w, p in pairs), n] for i in range(BINS)],
        "paired_by_window": [[sum(p[i] > 0 for w, p in pairs), n] for i in range(BINS)],
    }


def group(phases):
    def totals(columns):
        return [sum(window) for window in zip(*columns, strict=True)]

    return {**{k: totals(p[k] for p in phases) for k in COLUMNS},
            "skipped": sum(p["skipped"] for p in phases),
            "rejected": {k: totals(p["rejected"][k] for p in phases) for k in REASONS}}


def cadences(phases):
    require(len(phases) == survey.PHASES, "expected every fixed phase")
    for p in phases:
        require(all(account.numbers(p[k], BINS) for k in COLUMNS), "invalid phase counts")
        for n, paired, wide, both in zip(p["witnesses"], p["paired"], p["wide"], p["paired_wide"]):
            require(both <= min(paired, wide) and paired + wide - both <= n, "impossible paired widths")
    result = []
    for stride in range(1, survey.PHASES+1):
        if survey.PHASES % stride:
            continue
        offsets = [dict(offset=i, **group(phases[i::stride])) for i in range(stride)]
        result.append({
            "stride": stride, "nominal_ns": stride * survey.PERIOD_NS, "offsets": offsets,
            "narrow": fractions(offsets, "witnesses", "paired"),
            "wide": fractions(offsets, "wide", "paired_wide"),
        })
    return result


def count_ticks(previous, tick, stats, phases):
    stats["ticks"] += 1
    missing = tick - previous - 1
    stats["skipped"] += missing
    if missing:
        # Attribute the skipped slots even across a gap longer than one cycle.
        cycles, extra = divmod(missing, survey.PHASES)
        for i in range(survey.PHASES):
            phases[(previous+1+i) % survey.PHASES]["skipped"] += cycles + int(i < extra)


def concurrence(rows, *, fixed, exact, calls):
    """Count timed intersections only. Residual CPU and scheduling effects are possible."""
    intervals = {"fixed": fixed, "exact": exact, "discovery": calls}
    for spans in intervals.values():
        require(all(a < b for a, b in spans) and all(a[1] <= b[0] for a, b in pairwise(spans)),
                "overlapping or unordered observer spans")
    counts = dict.fromkeys((*intervals, "any"), 0)
    outside, alone = [], []
    for row in rows:
        if not START <= row["elapsed_s"] < END or not periods.backlog(row):
            continue
        left, *_, right = row["time_ns"]
        hits = {k for k, spans in intervals.items() if analysis.overlaps(spans, left, right)}
        for key in hits:
            counts[key] += 1
        counts["any"] += bool(hits)
        if "discovery" not in hits:
            outside.append(row)
        if not hits:
            alone.append(row)
    return {"touching": counts,
            "outside_discovery": periods.diagnosis(outside, START, END-START),
            "outside_all": periods.diagnosis(alone, START, END-START)}


def fixed_rows(source, origin, stats, phases, probes, final, spans=None):
    """Stream the same timeline and queue checks as periods.decode without retaining all dumps."""
    tick = end = -1
    last = prior = None
    for line in source:
        entry = json.loads(line)
        previous = tick
        tick, end, last = periods.timeline(entry, origin, tick, end, last)
        if spans is not None:
            spans.append((entry["outer_ns"][0], end))
        count_ticks(previous, tick, stats, phases)
        stats["outer_contended"] += int(None in entry["outer"])
        phase = phases[tick % survey.PHASES]
        row = None
        if "skip" in entry:
            stats["contended"] += 1
            elapsed = (entry["time"] - origin) / analysis.ledger.NS
            reason = "contended"
        else:
            row = periods.examine(entry, stats["complete"]+1, origin, stats)
            elapsed = (entry["time_ns"][0] - origin) / analysis.ledger.NS
            reason = "second_contended" if entry["last"] is None else "socket_state_race"
        require(stats["ticks"] <= survey.MAX_TICKS and stats["dumps"] <= survey.MAX_DUMPS, "observer overflow")
        if row is not None:
            account.validate([row], "sustained")
            require(prior is None or account.successive(prior, row), "out-of-order fixed scan")
            prior = row
            stats["complete"] += 1
        if not START <= elapsed < END:
            continue
        i = int((elapsed - START) // WINDOW)
        phase["attempts"][i] += 1
        if row is not None:
            reason = rejection(row, probes)
        if reason:
            phase["rejected"][reason][i] += 1
            continue
        first, last_outer = row["outer"]
        if first is None or last_outer is None:
            phase["unavailable"][i] += 1
        elif first != last_outer:
            phase["moving"][i] += 1
        yield row
    periods.advance(last, periods.revisions(final))
    require(prior is not None, "no complete periodic observations")


def probe_times(path, expected):
    require(0 < expected <= analysis.ledger.wire.MAX_EVENTS, "missing exact socket probes")
    archive = buffers.observation_path(path / "queue-kernel.jsonl")
    opener = gzip.open if archive.suffix == ".gz" else open
    probes = []
    with opener(archive, "rt") as stream:
        for seq, row in enumerate(map(json.loads, stream), 1):
            times = row["time_ns"]
            require(row["sequence"] == seq <= expected and account.numbers(times, 4)
                    and all(a < b for a, b in pairwise(times))
                    and (not probes or times[0] > probes[-1][1]), "invalid exact socket ordering")
            probes.append((times[0], times[-1]))
    require(len(probes) == expected, "missing exact socket probes")
    return probes


def analyze(path: Path) -> dict:
    """Compare simultaneous observations at one cadence and every coarser divisor of 24."""
    run = read(path / "run.json")
    require(tuple(run["workload"][k] for k in ("warmup_s", "measure_s", "sample_s")) == (START, END-START, 5),
            "expected a full sustained guest")
    receipt, changes = run["queue_survey"], run["queue_changes"]
    archive = path / survey.FILE
    require(receipt["profile"] == "periodic" and receipt["step_ns"] == survey.PERIOD_NS
            and receipt["stride"] == 1 and receipt["pad_ns"] == survey.PAD_NS
            and archive.stat().st_size == receipt["bytes"] <= survey.MAX_OUTPUT, "expected fixed periodic profile")
    require(receipt["calibration"] == joint_probe.kernel_stats(changes["calibration"]["full"])
            and analysis.ledger.calibrated(changes["calibration"]), "kernel calibration mismatch")
    rows = buffers.load_prefixed(path, "sustained-joint")
    origin = receipt["origin_ns"]
    require(abs(origin-analysis.ledger.origin(rows)) <= 2, "different observer clocks")
    legacy = legacy_diagnostic(rows)
    probes = probe_times(path, changes["probe"]["events"])
    phases = [empty_phase() for _ in range(survey.PHASES)]
    stats = Counter()
    fixed = []
    with gzip.open(archive, "rt") as source:
        candidates = fixed_rows(source, origin, stats, phases, probes, changes["final"], fixed)
        widths = periods.paired(candidates, probes, START, END-START)
    calls = [(r[2], r[3]) for r in run.get("mcp_discovery", {}).get("rows", []) if r[4] != "missed"]
    legacy["concurrence"] = concurrence(rows, fixed=fixed, exact=probes, calls=calls)
    require(legacy["concurrence"]["touching"]["any"] + legacy["concurrence"]["outside_all"]["private_backlog"]
            == legacy["diagnosis"]["private_backlog"], "inconsistent legacy attribution")
    require(all(stats[k] == receipt[k] for k in ("ticks", "dumps", "skipped")), "missing periodic observations")
    for phase, hits in zip(phases, widths.pop("phases"), strict=True):
        phase.update(hits)
        for i, n in enumerate(phase["witnesses"]):
            require(n == phase["wide"][i] + phase["moving"][i] + phase["unavailable"][i]
                    and n + sum(v[i] for v in phase["rejected"].values()) == phase["attempts"][i],
                    "inconsistent cadence denominator")
    return {
        "basis": {
            "offset": "Original absolute tick modulo stride, including skipped ticks. No re-sampling.",
            "width": "Same kernel dump and inner probe exclusions. Only the surrounding revisions change.",
            "fractions": "Offsets meeting the named condition divided by all offsets at that stride.",
            "scope": "Six measured five-minute windows. Skips and whole_run include warm-up and drain.",
            "bias": "Shared observations at nominal cadences do not reproduce the legacy sleep after each scan.",
            "concurrence": "Original backlogged scans touching fixed outer spans, managed exact reads or MCP calls. "
                           "Groups overlap. No inference of idle CPUs outside these intervals.",
        },
        "legacy": legacy,
        "fixed": {**group(phases), **widths, "whole_run": dict(stats)},
        "cadences": cadences(phases),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guest", type=Path)
    print(json.dumps(analyze(parser.parse_args().guest), sort_keys=True, allow_nan=False))
