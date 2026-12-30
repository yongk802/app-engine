"""Relate host load snapshots to all offers, without removing or replacing any."""
import argparse
from bisect import bisect_left, bisect_right
from itertools import pairwise
import json
import math
from pathlib import Path
from statistics import median

import summarize_http3_upload_study as study
from http3_dispatch_analysis import FULL, LATE, LOCAL, NS, require, schedule_origin
from http3_periodic_proof import p

BINS = ("lt16", "16to32", "32to64", "ge64", "unknown")
MODES = ("previous", "next", "stable_previous", "stable_next")
LIMIT = 15 * NS


def tables():
    return {view: {band: {"offered": 0, FULL: 0, LATE: 0, "other_failure": 0}
                   for band in BINS} for view in MODES}


def alignment(host, vm):
    if len(host) < 2 or len(vm) < 2:
        return None
    if any(r["start_ns"] > r["end_ns"] for r in host) or any(
            a["end_ns"] >= b["start_ns"] for a, b in pairwise(host)):
        return None
    if any(a[k] >= b[k] for a, b in pairwise(vm) for k in ("time_s", "monotonic_s")):
        return None
    offsets = [round((r["time_s"] - r["monotonic_s"]) * NS) for r in vm]
    if (max(offsets) - min(offsets) > NS // 100
            or abs(host[0]["start_ns"] - vm[0]["time_s"] * NS) > LIMIT
            or abs(host[-1]["end_ns"] - vm[-1]["time_s"] * NS) > LIMIT):
        return None
    return round(median(offsets))


def classify(host, offset, previous):
    stamps = [row["end_ns" if previous else "start_ns"] for row in host]

    def band(t):
        if offset is None:
            return "unknown"
        stamp = t + offset
        index = bisect_right(stamps, stamp) - 1 if previous else bisect_left(stamps, stamp)
        if index < 0 or index >= len(stamps) or abs(stamps[index] - stamp) > LIMIT:
            return "unknown"
        row = host[index]
        if row["end_ns"] - row["start_ns"] > NS:
            return "unknown"
        return BINS[bisect_right((16, 32, 64), row["one_minute_load"])]

    return band


def bin_events(events, host, vm):
    for item in host:
        value = item["one_minute_load"]
        require(type(value) in (int, float) and math.isfinite(value) and value >= 0, "invalid host load")
    offset = alignment(host, vm)
    report = {"invalid_clock": offset is None, **tables()}
    for mode in ("previous", "next"):
        band = classify(host, offset, mode == "previous")
        for event in events:
            due = event["dispatch_ns"]["due"]
            central = band(due)
            stable = central if band(due-NS) == central == band(due+NS) else "unknown"
            for row in (report[mode][central], report["stable_" + mode][stable]):
                row["offered"] += 1
                outcome = event["outcome"]
                if outcome != "ok":
                    row[outcome if outcome in LOCAL else "other_failure"] += 1
    return report


def guest(path, compact):
    study.verify_files(path, compact["files"])
    events = p.buffers.load_prefixed(path, "sustained")
    epoch = schedule_origin(events, 1500)
    require(epoch == compact["trace"]["epoch_ns"] and p.dispatch.baseline.outcomes(events, 300, 1200)
            == compact["outcomes"] and not compact["outcomes"]["invalid_successes"], "invalid delivery ledger")
    selected = [row for row in events if row["op"] == "short"
                and epoch + 300*NS <= row["dispatch_ns"]["due"] < epoch + 1500*NS]
    require(len(selected) == 24000, "missing targets")
    host = p.buffers.load_prefixed(path, "host-context")
    pulses = p.buffers.load_prefixed(path, "observer-heartbeat")
    return {**bin_events(selected, host, pulses), "archive_sha256": study.diag.POLICY.sha_table(compact["files"])}


def total(guests):
    result = tables()
    for record in guests.values():
        for view, bands in result.items():
            for name, row in bands.items():
                for k in row:
                    row[k] += record[view][name][k]
    for table in result.values():
        require(sum(row["offered"] for row in table.values()) == 24000 * len(guests), "offer total changed")
    return {**result, "guests": len(guests), "invalid_clocks": sum(r["invalid_clock"] for r in guests.values())}


def replay(root, archives, *, isolate_client):
    plan, guests, _ = study.diagnostic_guests(root, partial=False, isolate_client=isolate_client)
    records = {}
    for name in plan["order"]:
        compact = study.diag.read(root / "diagnostic" / (name + ".json.gz"))
        rows = guest(archives/name, compact)
        require(rows["archive_sha256"] == guests[name]["archive_sha256"], "archive mismatch")
        records[name] = rows
    return {"isolated": isolate_client, "guests": records, "overall": total(records),
            "scope": "exploratory, one-minute load only, no causal claim or exclusions",
            "arms": {arm: total({k: v for k, v in records.items() if k.startswith("pair-") and k.endswith("/"+arm)})
                     for arm in ("optimized", "fixed")}}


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
