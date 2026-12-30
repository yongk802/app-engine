"""Verify the separate five-vCPU upload comparison against the original paired study."""
import argparse
import json
from pathlib import Path

import http3_client_placement as placement
import http3_dispatch_context as context
import http3_short_dispatch as short
import summarize_http3_upload_study as study
from http3_dispatch_analysis import LANES, require
from http3_periodic_proof import p

PREFLIGHT = "cf1c56813fe1850fda4a86345a0092607df34cdb2a00b53794a44a0ffbd3b4a4"
ORIGINAL = "3c5736aab3d390f73b603a6c818aac27431346085daee2ea17494586bc8b5797"
SHARED = "8443d3c81523c44d0c4902ea8e4357617472cab0104721c5204e4bf469f07f32"
SHARED_CLOCKS = "4518a19947a7fb1ee0c05c18eea4ea922c999f24fe2f171c968fad0d6eed3494"
ROOT = study.ROOT/"benchmarks/results/2026-12-30-http3-isolated-client"


def verified(path, digest):
    require(not path.is_symlink() and p.joint.digest(path) == digest, f"invalid {path.name}")
    return p.read(path)


def previous():
    return verified(short.ORIGINAL/"uploads.json", ORIGINAL)["diagnostic"]


def shared_audit():
    return verified(ROOT/"shared-shorts.json", SHARED)


def paired(report):
    """Run the paired analysis on worker time and wall time from the scheduled offer."""
    guests, blocks = report["guests"], report["blocks"]
    require(len(blocks) == study.COUNT and report["schedule"]["complete"], "missing pairs")
    for i, row in enumerate(blocks, 1):
        require(row["a"] == f"pair-{i:02}/optimized" and row["b"] == f"pair-{i:02}/fixed"
                and row["order"] == study.ORDER[i-1], "swapped or unmatched pair")
    result = {}
    for lane in LANES:
        data = {}
        for name, metric in (("worker", "latency_ms"), ("due_to_finish", "due_to_finish_ms")):
            values = [(guests[r["a"]]["lanes"][lane][metric]["p95"], guests[r["b"]]["lanes"][lane][metric]["p95"])
                      for r in blocks]
            data[name] = study.effects(values)
        require(data["worker"] == report["effects_ms"][lane]["p95"], "paired worker analysis changed")
        result[lane] = data
    return result


def check_counts(audit, report):
    """Reconcile summaries with every guest, including failed offers outside measurement."""
    guests = report["guests"]
    require(audit["guests"].keys() == guests.keys() == set(study.labels()), "missing delivery audit")
    for name, row in audit["guests"].items():
        original = guests[name]
        require(row["source_run_sha256"] == original["source_run_sha256"]
                and row["archive_sha256"] == original["archive_sha256"]
                and all(row["outcomes"][k] == original[k] for k in (*study.DELIVERY, "all_failures")),
                "changed guest or outcome count")
        total = sum(counts["all_outcomes"].get(k, 0) for counts in row["lanes"].values() for k in short.LOCAL)
        require(len(row["misses"]) == total, "incomplete loss report")
    overall = short.summary({k: audit["guests"][k] for k in study.labels()})
    require(overall == audit["overall"] and all(overall["delivery"][k] == report["delivery"][k]
            for k in study.DELIVERY), "inconsistent delivery totals")
    failed = [k for k in study.labels() if guests[k]["all_unexpected"] or guests[k]["invalid_successes"] or
              guests[k]["measured_offered"] != guests[k]["measured_ok"]]
    return {"status": "FAILED_CHECKS" if failed else "PASS", "failed_guests": failed,
            "measured_misses": overall["delivery"]["measured_offered"]-overall["delivery"]["measured_ok"],
            **overall["delivery"]}


def check_clocks(clocks, audit):
    """Use the due-time population even if a worker wakes outside measurement."""
    rows = clocks["guests"]
    require(rows.keys() == audit["guests"].keys() == set(study.labels())
            and clocks["isolated"] is audit["isolated"], "mismatched timing cohort")
    for name, record in rows.items():
        guest = audit["guests"][name]
        require(all(record[k] == guest[k] for k in ("source_run_sha256", "archive_sha256")),
                "mismatched timing source")
        by_due = [lane["by_due"] for lane in guest["lanes"].values()]
        scheduled = sum(sum(v.values()) for v in by_due)
        misses = sum(v.get(key, 0) for v in by_due for key in short.LOCAL)
        require(scheduled == 24000 and set(record["timers"]) == set(context.TIMERS), "incomplete timers")
        for timer in record["timers"].values():
            for key, expected in (("scheduled", scheduled), ("missed", misses)):
                counts = timer[key]
                require(counts.keys() <= {"below", "late", "unknown"}
                        and all(type(v) is int and v >= 0 for v in counts.values())
                        and sum(counts.values()) == expected, "inconsistent timer counts")
            require(all(v <= timer["scheduled"].get(k, 0) for k, v in timer["missed"].items()),
                    "impossible timer misses")
    totals = context.totals(rows)
    require(totals == clocks["summary"], "inconsistent timer totals")
    return totals


def compare(old, new):
    """Historical before/after, deliberately not a randomized placement effect."""
    require(old["guests"] == new["guests"] == 42 and all(
        old["lanes"][k]["scheduled"] == new["lanes"][k]["scheduled"] == 504000 for k in LANES
    ), "different short workloads")
    before, after = (v["attribution"] for v in (old, new))
    return {"short_misses_delta": after["misses"]-before["misses"],
            "full_delta": after["queue_full"]-before["queue_full"],
            "late_delta": after["late"]-before["late"], "historical": old, "isolated": new}


def verdict(complete, report, delivery):
    if not complete:
        return "INCOMPLETE"
    return "COMPLETE" if (report, delivery) == ("COMPLETE", "PASS") else "FAILED_CHECKS"


def audit_placement(root, names):
    rows = {}
    for name in names:
        row = study.diag.read(root/"diagnostic"/(name+".json.gz"))
        rows[name] = {"isolated": row["client_placement"], "legacy": row["four_cpu_placement"]}
    current = [r["isolated"] for r in rows.values()]
    return {"startups": sum(r["startups"] for r in current),
            "audits": sum(r["observations"] for r in current),
            "mismatches": sum(r["mismatches"] for r in current),
            "max_gap_ns": max(r["max_gap_ns"] for r in current), "guests": rows}


def finalize(root, result, report):
    old = previous()
    shared = shared_audit()
    isolated = p.read(root/"isolated-shorts.json")
    require(isolated["isolated"] is True and shared["isolated"] is False, "wrong delivery cohort")
    delivery = check_counts(isolated, report)
    result["clocks"] = {
        "historical": check_clocks(verified(root/"shared-clocks.json", SHARED_CLOCKS), shared),
        "isolated": check_clocks(p.read(root/"isolated-clocks.json"), isolated),
    }
    result.update(status=verdict(True, report["status"], delivery["status"]),
                  delivery={"historical": check_counts(shared, old), "isolated": delivery},
                  p95={"historical": paired(old), "isolated": paired(report)},
                  dispatch=compare(shared["overall"], isolated["overall"]))
    return result


def summarize(root, *, archives=None, partial=False):
    start = verified(root/"preflight.json", PREFLIGHT)
    require(start["status"] == "PASS" and start == placement.preflights(root), "unverified preflight")
    plan, guests, traces = study.diagnostic_guests(root, partial=partial, archives=archives, isolate_client=True)
    report = study.trial_report(guests, traces, plan)
    require(start["trials"]["b/fixed-smoke"]["interval"]["end_ns"] <
            guests["repeat-1/optimized"]["interval"]["start_ns"], "preflight order changed")
    result = {
        "status": "INCOMPLETE", "diagnostic": report, "placement": audit_placement(root, plan["order"]),
        "managed_p04_credit": False, "release": "BLOCKED", "go_enabled_by_default": False,
        "original_sha256": ORIGINAL, "preflight_sha256": PREFLIGHT,
        "method": {"revision": placement.REVISION, "build_sha256": placement.BUILD,
                   "isolation_sha256": placement.ISOLATION, "a": "ss", "b": "ss plus fixed",
                   "required_pairs": study.COUNT, "timing_s": [300, 1200], "p95_minimum": 200,
                   "primary": "median within-pair B/A worker p95", "sensitivity": "scheduled offer to completion",
                   "pair_bootstrap": {"seed": study.trace.baseline.SEED, "draws": 10000, "interval": 0.95},
                   "placement_contrast": "historical comparison on a shared physical host"},
    }
    if partial:
        return result
    return finalize(root, result, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    results = summarize(args.root, archives=args.archives, partial=args.partial)
    print(json.dumps(results, sort_keys=True, indent=2, allow_nan=False))
    return int(results["status"] != "COMPLETE")


if __name__ == "__main__":
    raise SystemExit(main())
