"""Replay synchronized pressure, two sustained runs and the same-build sampler control."""
import argparse
import hashlib
import json
from bisect import bisect_right
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import http3_joint_accounting as account
import summarize_http3_backpressure as baseline
import summarize_http3_live_buffers as buffers
import summarize_http3_producer_queues as eager

LONG = ("full", "control", "repeat")
ALL = {"pilot", "pressure", "rollback", *LONG}
COMPONENTS = ("engine", "app", "edge", "nginx")
RSS_GROWTH_FLOOR = 10 << 20
START, END = 300, 2100


def window(t):
    return "warmup" if t < START else ("measured" if t < END else "drain")


def outcome_windows(events):
    result = {}
    for name in ("warmup", "measured", "drain"):
        rows = [r for r in events if window(r["start_s"]) == name]
        bad = [r for r in rows if r["outcome"] != "ok"]
        result[name] = {
            "offered": len(rows), "ok": len(rows)-len(bad),
            "failures": dict(Counter(f'{r["lane"]}/{r["op"]}/{r["outcome"]}' for r in bad)),
            "failure_counts_by_start_second": dict(sorted(Counter(int(r["start_s"]) for r in bad).items())),
        }
    return result


def selected(rows, left, right):
    return [r for r in rows if left <= r["elapsed_s"] < right]


def rss(row, name):
    groups = COMPONENTS if name == "sum" else (name,)
    return sum(item["rss_bytes"] for key in groups for item in row["roles"][key])


def component(rows, name):
    medians = [median(rss(row, name) for row in selected(rows, t, t+300)) for t in range(START, END, 300)]
    first, last = medians[0], medians[-1]
    limit = max(RSS_GROWTH_FLOOR, first * 0.05)
    return {
        "first": first, "last": last, "growth": last-first, "limit": limit,
        "medians": medians, "passed": last-first <= limit, "peak": max(rss(r, name) for r in rows),
    }


def plateau(samples):
    period = selected(samples, START, END)
    counts = [len(selected(period, t, t+300)) for t in range(START, END, 300)]
    stamps = [START, *[r["elapsed_s"] for r in period], END]
    gaps = [b-a for a, b in pairwise(stamps)]
    # Supplement the frozen RSS calculation with a coverage guard. Each bin
    # spans five minutes. Never certify a gap longer than two sample periods.
    valid = (min(counts) > 0 and min(gaps) >= 0 and max(gaps) <= 10
             and all(r["roles"].keys() == set(COMPONENTS) and all(
                 r["roles"][k] and all(v["rss_bytes"] > 0 for v in r["roles"][k]) for k in COMPONENTS
             ) for r in period))
    roles = {k: component(period, k) for k in (*COMPONENTS, "sum")} if valid else {}
    return {"observations": len(period), "bin_samples": counts, "coverage": valid, "max_gap_s": max(gaps),
            "roles": roles, "passed": valid and all(v["passed"] for v in roles.values())}


def proportional(samples):
    # The sampler-off control deliberately omits smaps_rollup. Permission
    # failures on individual workers never contribute a zero to a median.
    period = selected(samples, START, END)
    if not any("resident" in r for r in period):
        return {"status": "not_collected"}
    report = {}
    for key in COMPONENTS:
        series = [(r["elapsed_s"], r.get("resident", {}).get(key, [])) for r in period]
        missing = sum(len(row) != len(r["roles"][key]) or any(item is None for item in row)
                      for (_, row), r in zip(series, period, strict=True))
        data = {"samples": len(series), "incomplete_samples": missing}
        if not missing and selected(period, START, START+300) and selected(period, END-300, END):
            for i, name in enumerate(("proc_rss", "pss", "private_clean_dirty")):
                data[name] = {
                    label: median(sum(item[i] for item in row) for t, row in series if left <= t < left + 300)
                    for label, left in (("first", START), ("last", END-300))
                }
        report[key] = data
    return report


def agreement(memory, resources):
    if not memory["coverage"] or resources.get("roles", {}).keys() != memory["roles"].keys():
        return False
    for key, checked in memory["roles"].items():
        old = resources["roles"][key]
        if not all(old[field] == checked[name] for field, name in (
            ("initial_median_rss_bytes", "first"), ("final_median_rss_bytes", "last"),
            ("growth_bytes", "growth"), ("allowed_growth_bytes", "limit"), ("rss_gate_pass", "passed"),
        )):
            return False
    return True


def calibration(evidence, environment):
    size = evidence["sizes"]["16384"]
    lengths = size["tls_wire_bytes"]
    if not (evidence["verified_both_peers"] and evidence["alpn"] == "http/1.1"
            and evidence["version"] == "TLSv1.3" and evidence["required_group"] == "X25519MLKEM768"
            and all(evidence[key] == environment[key] for key in ("openssl", "python"))
            and len(lengths) == 16 and len(set(lengths)) == 1 and lengths[0] > size["h11_bytes"] > 16384):
        raise ValueError("invalid frame calibration")
    return lengths[0]-16384


def reconcile(rows, phase, overhead):
    examples = [row for row in rows if account.useful(row, phase)]
    data = [account.private_response(row) for row in examples]
    residuals = Counter(d["residual_bytes"] for d in data)
    return {
        "samples": len(examples), "residual_bytes": dict(residuals), "expected_overhead_bytes": 16 * overhead,
        "example": {"sequence": examples[0]["sequence"], **data[0]} if examples else None,
        "matches": bool(data) and all(d["credit_payload_bytes"] == 8 * 32768
                                      and d["residual_bytes"] == 16 * overhead for d in data),
    }


def measured_joints(rows):
    data = selected(rows, START, END)
    bins = [selected(data, t, t+300) for t in range(START, END, 300)]
    by_bin = [sum(row["stable"] and bool(row["first"]["adapter"]["slots"]) for row in group) for group in bins]
    result = account.analyze(data, "sustained")
    result["stable_active_per_bin"] = by_bin
    result["coincident_per_bin"] = [sum(account.simultaneous(r) for r in group) for group in bins]
    result["private_backlog_per_bin"] = [sum(account.private_backlog(r) for r in group) for group in bins]
    result["covered"] = (result["first_s"] <= START+1 and result["last_s"] >= END-1
                         and 0 < result["max_gap_s"] <= 5 and min(by_bin) > 0)
    return result


def analyze_joints(path, run, overhead):
    phases, ledgers = {}, {}
    previous = None
    timeline = sorted(run["provider_phase_windows"].items(), key=lambda item: item[1]["start_ns"])
    for name, span in timeline:
        if name.startswith("capacity-"):
            continue
        rows = buffers.load_prefixed(path, name+"-joint")
        first = rows[0]
        if (not previous and first["sequence"] != 1) or (previous and not account.successive(previous, first, new_phase=True)):
            raise ValueError("missing joint records between phases")
        previous = rows[-1]
        stats = account.analyze(rows, name)
        duration = (span["end_ns"]-span["start_ns"])/1e9
        stats["covered"] = (stats["first_s"] <= 1 and stats["last_s"] >= duration-1
                            and stats["max_gap_s"] is not None and stats["max_gap_s"] <= 5)
        if name == "sustained" and path.name in LONG:
            stats["measurement"] = measured_joints(rows)
        if name in {"pressure-inline", "pressure-pipe"}:
            ledgers[name] = reconcile(rows, name, overhead)
        phases[name] = stats
    return phases, ledgers


def verify_peaks(path, summary, *, new_gauges):
    gauges = dict(eager.SEND_GAUGES)
    if new_gauges:
        gauges.update(h2_receive_unread="tls", stream_receive_unread="quic")
    last = buffers.last_live_bytes(buffers.load_prefixed(path, "engine-provider"))
    peaks = summary["observed_server_peaks_single_total_bytes"]
    for name, key in gauges.items():
        single, total = peaks.get(key, {}).get(name, (0, 0))
        if not (0 < single <= total <= buffers.ADAPTER_LIMIT and last.get(key, {}).get(name) == 0):
            return False
        if name.endswith("receive_unread") and single > 65536:
            return False
    return True


def host_context(path):
    rows = buffers.load_prefixed(path, "host-context")
    first, last = rows[0], rows[-1]
    return {
        "observations": len(rows), "elapsed_s": (last["start_ns"]-first["start_ns"])/1e9,
        "max_gap_s": max((b["start_ns"]-a["start_ns"])/1e9 for a, b in pairwise(rows)),
        "peak_one_minute_load": max(r["one_minute_load"] for r in rows),
        "median_one_minute_load": median(r["one_minute_load"] for r in rows),
        "swap_in_bytes": (last["swap_ins"]-first["swap_ins"]) * first["page_bytes"],
        "swap_out_bytes": (last["swap_outs"]-first["swap_outs"]) * first["page_bytes"],
    }


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


PRE_DISPATCH = {"client_queue_full", "schedule_miss"}


def dispatch(events):
    """Count local misses separately while retaining every offer in the verdict."""
    measured = [row for row in events if START <= row["start_s"] < END]
    misses = [r for r in measured if r["outcome"] in PRE_DISPATCH]
    dispatched = [r for r in measured if r["outcome"] not in PRE_DISPATCH]
    overlaps = {}
    by_lane = {}
    for lane in sorted(baseline.LANES):
        full = [r for r in misses if r["lane"] == lane and r["outcome"] == "client_queue_full"]
        by_lane[lane] = {int(r["start_s"]) for r in full}
        for op in ("short", "upload"):
            # The worker starts after admission and releases its slot after
            # reporting the end. Its measured lifetime is a lower bound.
            live = [r for r in events if r["lane"] == lane and r["op"] == op and r["outcome"] not in PRE_DISPATCH]
            starts = sorted(r["start_s"] for r in live)
            ends = sorted(r["end_s"] for r in live)
            instants = [r["end_s"] for r in full if r["op"] == op]
            overlaps[f"{lane}/{op}"] = dict(Counter(
                bisect_right(starts, t) - bisect_right(ends, t) for t in instants
            ))
    return {
        "offered": len(measured), "dispatched": len(dispatched),
        "dispatched_failures": dict(Counter(r["outcome"] for r in dispatched if r["outcome"] != "ok")),
        "before_dispatch": dict(Counter(r["outcome"] for r in misses)),
        "in_progress_during_queue_full": overlaps,
        "seconds_with_queue_full_either": len(set.union(*by_lane.values())),
        "seconds_with_queue_full_both": len(set.intersection(*by_lane.values())),
    }


def load_group(samples, beats, scans):
    result = {"resource_samples": len(samples), "heartbeat_intervals": len(beats)}
    if samples:
        total_rss = [rss(r, "sum") for r in samples]
        result.update(median_rss_bytes=median(total_rss), peak_rss_bytes=max(total_rss))
    ticks = sum(b["vm_total_ticks"] - a["vm_total_ticks"] for a, b in beats)
    if ticks:
        idle = sum(b["vm_idle_ticks"] - a["vm_idle_ticks"] for a, b in beats)
        result["vm_idle_percent"] = round(idle * 100 / ticks, 3)
    engine = [(a, b) for a, b in beats if "engine_runnable_wait_ns" in a and "engine_runnable_wait_ns" in b]
    duration = sum(b["monotonic_s"] - a["monotonic_s"] for a, b in engine)
    if duration > 0:
        wait = sum(b["engine_runnable_wait_ns"] - a["engine_runnable_wait_ns"] for a, b in engine)
        result.update(engine_wait_ms_per_s=wait / 1e6 / duration, sampled_engine_s=duration)
    if scans:
        stable = [r for r in scans if r["stable"] and r["first"]["adapter"]["slots"]]
        result.update(brackets=len(scans), stable_active=len(stable),
                      max_stable_charges=account.maxima([account.screen(r["first"]) for r in stable]))
    return result


def stall_context(path, events, resources):
    """Use coarse windows for scheduling context only. These clocks are not request IDs."""
    bad = [r for r in events if r["outcome"] != "ok"]
    beat = buffers.load_prefixed(path, "observer-heartbeat")
    joint = []
    if buffers.observation_path(path / "sustained-joint.jsonl").is_file():
        joint = buffers.load_prefixed(path, "sustained-joint")
        origin = joint[0]["time_ns"][0]/1e9-joint[0]["elapsed_s"]
    else:
        # The control has no joint monotonic timestamps. Anchor its client
        # to the first resource row using the heartbeat's wall-to-boot offset.
        first = resources[0]
        origin = first["sample_time_ns"]/1e9-first["elapsed_s"]-(beat[0]["time_s"]-beat[0]["monotonic_s"])
    missed = {int(r["start_s"] // 5) for r in bad if START <= r["start_s"] < END}
    groups = {}
    for key, bins in (("miss", missed), ("clean", set(range(START//5, END//5)) - missed)):
        readings = [r for r in resources if int(r["elapsed_s"] // 5) in bins]
        scans = [r for r in joint if int(r["elapsed_s"] // 5) in bins]
        pairs = [(a, b) for a, b in pairwise(beat)
                 if int(((a["monotonic_s"] + b["monotonic_s"]) / 2 - origin) // 5) in bins]
        groups[key] = {"windows": len(bins), **load_group(readings, pairs, scans)}
    return {"clusters": cluster_context(bad, beat, origin), "measured_5s_windows": groups}


def cluster_context(bad, beat, origin):
    clusters = []
    for event in sorted(bad, key=lambda e: e["start_s"]):
        t = event["start_s"]
        if not clusters or t-clusters[-1]["last_s"] > 1:
            clusters.append({"first_s": t, "last_s": t, "count": 0})
        clusters[-1]["last_s"] = t
        clusters[-1]["count"] += 1
    for item in clusters:
        selected_beats = [b for b in beat if item["first_s"]-2.1 <= b["monotonic_s"]-origin <= item["last_s"]+2.1]
        if len(selected_beats) < 2:
            continue
        first, last = selected_beats[0], selected_beats[-1]
        total = last["vm_total_ticks"]-first["vm_total_ticks"]
        if total > 0:
            item["vm_idle_percent"] = round(100*(last["vm_idle_ticks"]-first["vm_idle_ticks"])/total, 3)
        if "engine_runnable_wait_ns" in first and "engine_runnable_wait_ns" in last:
            item["engine_wait_ms"] = (last["engine_runnable_wait_ns"]-first["engine_runnable_wait_ns"])/1e6
            item["context_duration_s"] = last["monotonic_s"]-first["monotonic_s"]
    return clusters


def long_trial(path, report, summary):
    rows = buffers.load_prefixed(path, "sustained-resources")
    events = buffers.load_prefixed(path, "sustained")
    counters = outcome_windows(events)
    memory = plateau(rows)
    duration = baseline.full_duration_ok(report["workload"], summary["resources"], summary["sustained"])
    checks = {
        "rss_calculations_agree": agreement(memory, summary["resources"]),
        "sustained_rss_and_offers": duration and memory["passed"],
        "successes_verified_tls": summary["outcomes"]["invalid_successes"] == 0,
        "outcomes_agree": (summary["outcomes"]["measured_offered"] == counters["measured"]["offered"]
                           and summary["outcomes"]["measured_ok"] == counters["measured"]["ok"]),
        "warmup_clean": not counters["warmup"]["failures"],
        "measurement_clean": not counters["measured"]["failures"],
        "drain_clean": not counters["drain"]["failures"],
        "no_oom_kills": summary["pressure_context"].get("oom_kills") == 0,
    }
    report.update(memory=memory, resident_detail=proportional(rows), offered=counters, dispatch=dispatch(events),
                  heartbeat=summary["observer_heartbeat"],
                  scheduling=stall_context(path, events, rows), host_context=host_context(path),
                  measured_provider=summary["sustained_post_warmup"],
                  resources=summary["resources"], lanes=summary["sustained"])
    return checks


def joint_trial(path, run, report, overhead, *, repetitions=0):
    phases, ledgers = analyze_joints(path, run, overhead)
    report.update(joint=phases, private_response=ledgers)
    expected = baseline.PRESSURE | {"pressure-duplex"}
    expected |= {f"repeat-{i:02}-h{p}" for i in range(1, repetitions + 1) for p in (2, 3)}
    if path.name == "pressure":
        expected |= {"pressure-inline", "pressure-pipe"}
    checks = {
        "joint_cleanup": run["joint"]["remaining_endpoints"] == 0,
        "joint_phases": phases.keys() == expected,
        "joint_coverage": all(p["covered"] for p in phases.values()),
        "joint_queue_checks": all(p["valid"] for p in phases.values()),
    }
    if path.name in LONG:
        measured = phases["sustained"]["measurement"]
        checks["joint_measurement"] = (measured["covered"] and measured["valid"]
                                       and min(measured["private_backlog_per_bin"]) > 0
                                       and measured["fully_paired_samples"] > 0)
    if path.name == "pressure":
        checks["framing_agreement"] = len(ledgers) == 2 and all(v["matches"] for v in ledgers.values())
    return checks


def files_for(path, summary):
    hashes = dict(summary["raw_file_sha256"])
    if path.name in LONG:
        filename = buffers.observation_path(path / "host-context.jsonl")
        hashes[filename.name] = digest(filename)
    if hashes.keys() != {p.name for p in path.iterdir() if p.is_file()}:
        raise ValueError(f"unexpected or missing file in {path.name}")
    return hashes


def read_trial(path, overhead):
    run = json.loads((path / "run.json").read_text())
    build = json.loads((path / "queue-build.json").read_text())
    summary = baseline.observed(path)
    report = {k: summary[k] for k in (
        "workload", "environment", "outcomes", "edge_resources", "reservation", "loss", "server_coverage",
        "private_sockets", "observed_server_peaks_single_total_bytes", "pressure_context", "release",
        "managed_transport_errors", "producer_credits", "fixture_sha256", "credit_fixture_sha256",
    )}
    report.update(build=build, certificate=run["certificate"], raw_file_sha256=files_for(path, summary))
    if path.name == "pilot":
        # Do not award credit to the cached selector reading. It could
        # outlive the actual selector backlog until another TLS callback.
        return {**report, "role": "diagnostic_only", "baseline_checks": summary["checks"]}
    checks = {**summary["checks"], "clean_build": eager.build_ok(run, build),
              "queue_activity_and_drain": verify_peaks(path, summary, new_gauges=path.name != "rollback")}
    if path.name == "pressure":
        arms, probes = eager.pair_checks(path, run, summary, "inline-first", True)
        checks.update(probes)
        report.update(arms=arms, queue_exit=run["queue_exit"])
    if path.name in ("control", "rollback"):
        checks["no_joint_sampler"] = "joint" not in run and not any("-joint." in p for p in report["raw_file_sha256"])
    else:
        checks.update(joint_trial(path, run, report, overhead))
    if path.name in LONG:
        checks.update(long_trial(path, report, summary))
    required = baseline.BASE_CHECKS | {
        "edge_credits", "producer_bytes", "managed_duplex", "early_expiry", "no_refusals", "no_private_failures",
    }
    checks["baseline_present"] = required <= checks.keys()
    return {**report, "checks": checks, "failed_checks": sorted(k for k, passed in checks.items() if not passed)}


def comparable(trials):
    first = trials["full"]
    fields = ("environment", "certificate", "fixture_sha256")
    common = eager.BASE_HELPERS
    base = first["credit_fixture_sha256"]
    for name in ALL - {"pilot"}:
        row = trials[name]
        if not all(row[k] == first[k] for k in fields):
            return False
        if name != "rollback" and row["build"] != first["build"]:
            return False
        if name in LONG and row["workload"] != first["workload"]:
            return False
        helpers = row["credit_fixture_sha256"]
        expected = common if name in ("rollback", "control") else common | {"joint_probe.py"}
        if name == "pressure":
            expected |= {"producer_queues.py", "eager_worker.py"}
        if helpers.keys() != expected or not all(helpers[k] == base[k] for k in expected & base.keys()):
            return False
    return trials["rollback"]["build"]["edge"]["sha256"] != first["build"]["edge"]["sha256"]


def compare(root, *, fresh=False):
    expected = ALL - {"pilot"} if fresh else ALL
    if {p.name for p in root.iterdir() if p.is_dir()} != expected:
        raise ValueError(f"expected exactly {sorted(expected)}")
    frame = root / "framing.json"
    calibration_run = json.loads(frame.read_text())
    pressure = json.loads((root / "pressure/run.json").read_text())
    overhead = calibration(calibration_run, pressure["environment"])
    trials = {name: read_trial(root / name, overhead) for name in sorted(expected)}
    checks = {name: not trials[name]["failed_checks"] for name in sorted(ALL - {"pilot"})}
    checks["comparable"] = comparable(trials)
    errors = {name: trials[name]["outcomes"]["all_unexpected"] for name in sorted(ALL - {"pilot"})}
    memory = {k: trials[k]["memory"]["passed"] for k in LONG}
    measured = {k: trials[k]["checks"]["measurement_clean"] for k in LONG}
    return {
        "scope": "Networkless managed legacy fixture on the declared VM only",
        "framing": calibration_run, "framing_sha256": digest(frame),
        "trials": trials, "run_checks": checks, "memory_plateau": memory, "measured_traffic": measured,
        "unexpected_offers": errors,
        "experiment": "FAIL" if any(errors.values()) else ("PASS" if all(checks.values()) else "INCOMPLETE_OR_FAILED"),
        "full_P04": "BLOCKED" if all(memory.values()) else "FAILED_OR_INCOMPLETE",
        "unverified": [
            "Hard cap across provider allocations outside the observed gauges",
            "Execution memory limits for arbitrary uncooperative applications",
            "Sustained outer MCP load and the supported deployment profiles",
        ],
        "go_default": "off",
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fresh", action="store_true", help="replay a new sequence without the historical pilot")
    args = cli.parse_args()
    result = compare(args.root, fresh=args.fresh)
    print(json.dumps(result, sort_keys=True, indent=2))
    raise SystemExit(0 if result["experiment"] == "PASS" else 1)
