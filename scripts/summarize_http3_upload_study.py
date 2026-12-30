#!/usr/bin/env python3
"""Paired upload comparison. The resampling unit is one complete A/B guest pair."""
import argparse
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import http3_upload_diagnostic as diag
import http3_upload_trace as trace
from http3_dispatch_analysis import LANES, LOCAL, require
from http3_periodic_proof import p

ORDER = (
    "ab", "ab", "ba", "ab", "ba", "ba", "ab", "ab",
    "ba", "ab", "ab", "ba", "ba", "ab", "ab", "ab",
    "ba", "ba", "ba", "ba", "ab", "ba", "ab", "ba",
)
COUNT = 20
METRICS = ("p50", "p95", "mean")
ROOT = Path(__file__).resolve().parents[1]
QUALIFICATION_SHA256 = "5925ddd3c92b8f4cd20135f59240cdf8fb2ef22f38527aa3332d539418b3de21"
ARCHIVE_SHA256 = "bb9dd91449701f87732a779535301178196c014bb757a03a2d85968357b92477"
# Independent incident receipts only. Never infer invalidity from a workload result.
INCIDENTS = {}


def labels(count=COUNT):
    require(0 <= count <= len(ORDER), "out of reserve pairs")
    names = ["repeat-1/optimized", "repeat-2/optimized"]
    for i, order in enumerate(ORDER[:count], 1):
        names.extend(f"pair-{i:02}/"+("optimized" if k == "a" else "fixed") for k in order)
    return names


def exclusions(root, incidents):
    for number, incident in incidents.items():
        require(incident.get("category") in {"instrumentation", "guest"}, "invalid exclusion category")
        evidence = root/f"incident-{number:02}.json"
        require(evidence.is_file() and not evidence.is_symlink()
                and p.joint.digest(evidence) == incident["sha256"], "missing independent incident receipt")
    return set(incidents)


def schedule(names, *, partial=False, excluded=frozenset()):
    expected = labels(COUNT+len(excluded))
    order = expected[:len(names)]
    require(set(order) == names, "unexpected arm or gap in trial sequence")
    completed = max(0, len(order)-2)//2
    require(excluded <= set(range(1, completed+1)), "invalid replacement")
    counted = [i for i in range(1, completed+1) if i not in excluded]
    done = len(counted) == COUNT
    require(partial or done, "missing trial")
    return {"order": order, "counted": counted, "excluded": sorted(excluded), "complete": done,
            "next": None if done else expected[len(order)]}


def check_sequence(records, order=None):
    require(list(records) == (labels() if order is None else order) and records, "missing or unordered trial")
    entries = list(records.values())
    require(len({v["source_run_sha256"] for v in entries}) == len(entries)
            and all(row["inputs"] == entries[0]["inputs"] for row in entries)
            and all(v["trace"]["fixed"] == k.endswith("/fixed") for k, v in records.items()),
            "unmatched, swapped or duplicated trial")
    spans = [v["interval"] for v in entries]
    require(all(a["start_ns"] < a["end_ns"] < b["start_ns"] < b["end_ns"] for a, b in pairwise(spans)),
            "overlapping or reversed guests")


def effects(pairs):
    """Only full block sets earn an interval. Never drop a zero or missing arm."""
    if not pairs or any(x is None or y is None for x, y in pairs):
        return {"pairs": len(pairs), "b_over_a": None, "b_minus_a": None, "increased": None,
                "median_ratio": None, "median_difference": None}
    ratios = [y/x for x, y in pairs if x > 0]
    diffs = [y-x for x, y in pairs]
    return {
        "pairs": len(pairs), "median_ratio": median(ratios) if len(ratios) == len(pairs) else None,
        "median_difference": median(diffs),
        "a_median": median(x for x, _ in pairs), "b_median": median(y for _, y in pairs),
        "increased": sum(y > x for x, y in pairs),
        "b_over_a": trace.interval(ratios) if len(ratios) == len(pairs) else None,
        "b_minus_a": trace.interval(diffs),
    }


def sensitivity(a, b):
    left, right = (v["leave_one_window_out_p95_ms"] for v in (a, b))
    require(len(left) == len(right), "different omission windows")
    if len(left) != 6 or None in left+right:
        return None
    base = b["latency_ms"]["p95"] - a["latency_ms"]["p95"]
    diffs = [round(y-x, 3) for x, y in zip(left, right, strict=True)]
    return {"delta_ms": diffs, "reversals": sum(d*base < 0 for d in diffs)}


def direction(effect, clean):
    if not clean:
        return "FAILED_CHECKS"
    if not effect:
        return "INSUFFICIENT"
    low, high = effect["confidence_interval"]
    if low > 1:
        return "HIGHER"
    if high < 1:
        return "LOWER"
    return "UNRESOLVED"


def verify_files(path, expected):
    files = list(path.iterdir())
    require(not path.is_symlink() and all(f.is_file() and not f.is_symlink() for f in files)
            and {f.name: p.joint.digest(f) for f in files} == expected, "guest archive mismatch")


def lane_effects(blocks, lane, clean):
    def pairs(metric, order=None):
        samples = [b["lanes"][lane] for b in blocks if order is None or b["order"] == order]
        return effects([(s["a"][metric], s["b"][metric]) for s in samples])

    results = {k: pairs(k) for k in METRICS}
    phases = [b["lanes"][lane]["matched"]["phases_ms"] for b in blocks]
    medians = {k: median(row[k]["mean"] for row in phases) for k in phases[0]} if all(phases) and phases else {}
    return {**results, "order_p95": {order: pairs("p95", order) for order in ("ab", "ba")},
            "direction": direction(results["p95"]["b_over_a"], clean),
            "median_paired_mean_change_ms": medians}


def guest_summary(row, evidence):
    """Recount upload outcomes and nearest ranks directly from the retained timing rows."""
    stats = trace.describe(evidence)
    for lane, measured in stats["lanes"].items():
        canon = row["lanes"][lane]["upload"]
        require(all(measured["latency_ms"][k] == v for k, v in canon["latency_ms"].items())
                and measured["success"] == canon["completed_ok"] and measured["offered"] == canon["offered"],
                "retained upload counts or percentiles differ")
    return {**stats, "source_run_sha256": row["source_run_sha256"], "interval": row["interval"],
            "cpu": {key: row["cost"].get("overall", row["cost"])[key]
                    for key in ("guest_cpu_cores", "server_cpu_cores")},
            **{k: row["outcomes"][k] for k in DELIVERY}, "all_failures": row["outcomes"]["all_failures"]}


def block(guests, traces, a, b):
    left, right = guests[a], guests[b]
    lanes = {}
    for lane in LANES:
        x, y = left["lanes"][lane], right["lanes"][lane]
        lanes[lane] = {
            "a": x["latency_ms"], "b": y["latency_ms"],
            "matched": trace.paired_targets(traces[a], traces[b], lane), "omission": sensitivity(x, y),
        }
    return {"a": a, "b": b, "order": "ab" if left["interval"]["end_ns"] < right["interval"]["start_ns"] else "ba",
            "lanes": lanes}


def full_runs(root, report, pairs):
    """Only the paired non-MCP sustained trials belong to the upload contrast."""
    guests, traces = {}, {}
    for a, b in pairs:
        for name, fixed in ((a, False), (b, True)):
            row = report["trials"][name]
            require("mcp" not in row and row["role"] == "sustained" and ("periodic" in row) == fixed,
                    "unmatched full upload guest")
            verify_files(root/name, row["raw_file_sha256"])
            traces[name] = trace.extract(root/name)
            require(traces[name]["measure_s"] == 1800 and traces[name]["fixed"] == fixed,
                    "wrong upload profile in full pair")
            guests[name] = guest_summary(row, traces[name])
    return {"guests": guests, "blocks": [block(guests, traces, a, b) for a, b in pairs]}


def verify_series(root, guests):
    """Pin the completed study independently of its self-reported outcome."""
    require(p.joint.digest(root/"p04.json") == QUALIFICATION_SHA256, "changed qualification evidence")
    hashes = {name: row["compact_sha256"] for name, row in guests.items()}
    require(diag.POLICY.sha_table(hashes) == ARCHIVE_SHA256, "changed upload archive")


def correct_lab(row, *, isolate_client):
    build = diag.placement if isolate_client else diag.qualification
    isolation = diag.placement.ISOLATION if isolate_client else diag.POLICY.ISOLATION
    inputs = row["inputs"]
    if (inputs["revision"] != build.REVISION or inputs["build_sha256"] != build.BUILD
            or inputs["isolation_sha256"] != isolation):
        return False
    if not isolate_client:
        return "client_placement" not in row and "four_cpu_placement" not in row
    current, old = row.get("client_placement", {}), row.get("four_cpu_placement", {})
    return (inputs["environment"]["logical_cpus_in_affinity"] == 5 and current.get("passed") is True
            and current["mismatches"] == 0 and current["startup_valid"] and current["declared"]
            and current["thread_masks"] == diag.placement.MASKS and current["max_gap_ns"] <= 2_000_000_000
            and current["startups"] == 8 and current["observations"] >= current["within_schedule"] >= 750
            and not current["four_cpu_compatible"] and old["observations"] == old["mismatches"] > 0
            and old["max_gap_ms"] <= 2000 and row["checks"]["isolated_placement"] is True)


def diagnostic_guests(root, *, partial, archives=None, isolate_client=False):
    folder = root/"diagnostic"
    paths = {}
    for file in folder.rglob("*"):
        require(not file.is_symlink(), "unexpected link")
        if file.is_file():
            name = file.relative_to(folder).as_posix()
            require(name.endswith(".json.gz"), "unknown diagnostic evidence")
            paths[name.removesuffix(".json.gz")] = file
    plan = schedule(set(paths), partial=partial, excluded=exclusions(root, INCIDENTS))
    rows = {name: diag.read(paths[name]) for name in plan["order"]}
    check_sequence(rows, plan["order"])
    guests, traces = {}, {}
    for name, row in rows.items():
        fixed = name.endswith("/fixed")
        record = diag.status(row["checks"])
        require(all(row[k] == v for k, v in record.items()) and row["duration_check"]["status"] == "insufficient_duration"
                and correct_lab(row, isolate_client=isolate_client)
                and row["inputs"]["workload"] == diag.expected_workload()
                and row["trace"]["measure_s"] == 1200 and (row["observer"] is not None) == fixed
                and len(row["files"]) == 44+int(fixed), "unverified diagnostic")
        if archives:
            verify_files(archives/name, row["files"])
        traces[name] = row["trace"]
        guests[name] = {**guest_summary(row, traces[name]), **record, "archive_sha256": diag.POLICY.sha_table(row["files"]),
                        "compact_sha256": p.joint.digest(paths[name])}
    if not partial and not isolate_client:
        verify_series(root, guests)
    return plan, guests, traces


def exposure(groups):
    """Counts over scheduled targets, then a median of within-guest mean differences."""
    diffs = [r["high"]["mean"]-r["low"]["mean"] for r in groups if r["high"]["count"] and r["low"]["count"]]
    counts = {key: sum(r[key]["count"] for r in groups) for key in ("high", "low", "unknown")}
    return {**counts, "guest_pairs": len(diffs), "median_mean_gap_ms": median(diffs) if diffs else None}


def arm_stats(guests):
    def center(values):
        return median(values) if values and None not in values else None

    lanes = {}
    for lane in LANES:
        rows = [v["lanes"][lane] for v in guests]
        quarters = [[v["phase_quarters"][i] for v in rows] for i in range(4)]
        lanes[lane] = {
            **{k: sum(v[k] for v in rows) for k in ("offered", "success", "reused")},
            "target_context": {k: exposure([r["target_context_ms"][k] for r in rows])
                               for k in (*trace.CLOCKS, "ss", "fixed")},
            "median_quarter_mean_ms": [center([v["mean"] for v in quarter]) for quarter in quarters],
            "median_wake_p95_ms": center([v["wake_lag_ms"]["p95"] for v in rows]),
            "median_due_to_finish_p95_ms": center([v["due_to_finish_ms"]["p95"] for v in rows]),
            "median_tail_means_ms": {key: center([r["tail_means_ms"].get(key) for r in rows])
                                     for key in rows[0]["tail_means_ms"]},
        }
    return {"lanes": lanes, "common_targets": sum(v["common_targets"] for v in guests),
            "shared_top_five_percent": sum(v["shared_top_five_percent"] for v in guests),
            "tail_size": {k: sum(len(v["lanes"][k]["slow_slots"]) for v in guests) for k in LANES}}


def timer_contrasts(blocks, lane):
    rows = [b["lanes"][lane]["matched"]["timer_strata_ms"] for b in blocks]
    result = {}
    for clock in rows[0] if rows else ():
        result[clock] = {}
        for group in rows[0][clock]:
            cells = [r[clock][group] for r in rows if r[clock][group]["count"]]
            result[clock][group] = {
                "targets": sum(x["count"] for x in cells), "blocks": len(cells),
                "median_mean_delta_ms": median(x["mean"] for x in cells) if cells else None,
            }
    return result


DELIVERY = ("measured_offered", "measured_ok", "invalid_successes", "all_unexpected")


def local_short_only(outcomes, misses):
    rows = misses["examples"]
    return (0 < len(rows) == misses["count"] == outcomes["all_unexpected"]
            and not outcomes["invalid_successes"]
            and all(r["op"] == "short" and r["outcome"] in LOCAL and r["sent"] is False for r in rows)
            and Counter(f'{r["lane"]}/short/{r["outcome"]}/0' for r in rows) == outcomes["all_failures"])


def delivery_audit(root, archives, partial):
    """Recover dispatch context from the verified local sources. Preserve every failure."""
    plan, guests, _ = diagnostic_guests(root, partial=partial, archives=archives)
    evidence = {}
    for name, guest in guests.items():
        if not guest["diagnostic_failures"] and not guest["all_failures"]:
            continue
        path = archives/name
        run = p.read(path/"run.json")
        rows = p.buffers.load_prefixed(path, "sustained")
        outcomes = p.dispatch.baseline.outcomes(rows, 300, 1200)
        require(all(guest[k] == outcomes[k] for k in (*DELIVERY, "all_failures")), "changed delivery counts")
        local = p.local_misses(path, run, rows)
        # The frozen diagnostic gives detailed traces for the first 32 local misses.
        # Reconcile all misses, including any beyond that limit, from raw dispatch records.
        all_local = [{"lane": r["lane"], "op": r["op"], "outcome": r["outcome"],
                      "sent": "send" in r.get("dispatch_ns", {})}
                     for r in rows if r["outcome"] in LOCAL]
        require(len(all_local) == local["count"], "local dispatch count changed")
        evidence[name] = {
            "archive_sha256": guest["archive_sha256"], "compact_sha256": guest["compact_sha256"],
            "checks_failed": guest["diagnostic_failures"], "outcomes": outcomes, "local_misses": local,
            "only_unsent_short_calls": local_short_only(outcomes, {"count": local["count"], "examples": all_local}),
        }
    return {"complete": plan["complete"], "failures": evidence}


def trial_report(guests, traces, plan):
    counted = plan["counted"]
    blocks = [block(guests, traces, f"pair-{i:02}/optimized", f"pair-{i:02}/fixed") for i in counted]
    require(all(item["order"] == ORDER[i-1] for i, item in zip(counted, blocks, strict=True)), "changed pair order")
    failed = [k for k, row in guests.items()
              if row["diagnostic_failures"] or row["all_failures"] or not row["clean"]]
    clean = not failed
    report = {
        "status": "FAILED_CHECKS" if not clean else "COMPLETE" if plan["complete"] else "INCOMPLETE",
        "failed_guests": failed, "schedule": plan, "guests": guests, "blocks": blocks,
        "delivery": {k: sum(v[k] for v in guests.values()) for k in DELIVERY},
        "control_repeat": block(guests, traces, *labels(0)) if len(guests) >= 2 else None,
        "effects_ms": {lane: lane_effects(blocks, lane, clean) for lane in LANES},
        "timer_contrasts": {lane: timer_contrasts(blocks, lane) for lane in LANES},
        "cpu": {k: effects([(guests[t["a"]]["cpu"][k], guests[t["b"]]["cpu"][k]) for t in blocks])
                for k in ("guest_cpu_cores", "server_cpu_cores")},
        "arms": {k: arm_stats([guests[t[k]] for t in blocks]) for k in ("a", "b")} if blocks else {},
    }
    return report


def summarize(root, *, partial=False, archives=None):
    policy = diag.qualification
    plan, guests, traces = diagnostic_guests(root, partial=partial, archives=archives)
    result = trial_report(guests, traces, plan)
    report = {
        "diagnostic": result, "managed_p04_credit": False, "release": "BLOCKED", "go_enabled_by_default": False,
        "method": {"unit": "matched pair of fresh 300+1200 s guests", "primary": "median within-pair B/A p95",
                   "p95_minimum": 200, "p99_minimum": 1000, "required_pairs": COUNT,
                   "bootstrap": {"draws": 10000, "seed": trace.baseline.SEED, "interval": 0.95},
                   "observer_period_ns": trace.PERIOD, "target_timer_window_ms": [-10, 90], "pulse_threshold_ms": 5,
                   "a": "ss", "b": "ss and fixed", "control_repeat": "two independent ss guests"},
    }
    if not partial:
        here = root/"p04.json"
        require(p.joint.digest(policy.REFERENCE) == policy.REFERENCE_HASH, "changed original evidence")
        previous = p.read(policy.REFERENCE)
        latest = p.read(here)
        require(latest["order"] == list(policy.FRESH) and all(latest["matched"].values())
                and latest["managed_p04"] == "PASS" and latest["release"] == "BLOCKED"
                and not latest["go_enabled_by_default"], "unexpected qualification cohort")
        report.update(prior_sha256=policy.REFERENCE_HASH, qualification_sha256=p.joint.digest(here),
                      prior=full_runs(policy.REFERENCE.with_suffix(""), previous, diag.POLICY.PAIRS),
                      qualification=full_runs(root/"qualification", latest, [("a/optimized", "b/fixed")]))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="study folder with p04.json, qualification and diagnostic")
    parser.add_argument("--archives", type=Path, help="verify each local scrubbed archive against the compact evidence")
    parser.add_argument("--partial", action="store_true", help="show a checkpoint of the completed prefix only")
    parser.add_argument("--delivery-audit", action="store_true", help="recount unsent requests from local archives")
    args = parser.parse_args()
    if args.delivery_audit:
        if args.archives is None:
            parser.error("--delivery-audit requires --archives")
        report = delivery_audit(args.root, args.archives, args.partial)
        print(json.dumps(report, sort_keys=True, allow_nan=False, indent=2))
        return int(bool(report["failures"]) or not report["complete"])
    report = summarize(args.root, partial=args.partial, archives=args.archives)
    print(json.dumps(report, sort_keys=True, allow_nan=False, indent=2))
    return int(report["diagnostic"]["status"] != "COMPLETE")


if __name__ == "__main__":
    raise SystemExit(main())
