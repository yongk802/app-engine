"""Replay H2 and H3 delivery checks without launching any guest."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

import http3_delivery_counts as counts
import http3_delivery_linux_cpu as cpu
import http3_delivery_protocols as study
import http3_delivery_screen as screen
from http3_static_cells import DELIVERY_WIRE, integer, require
import run_http3_delivery_guest as runner
from run_http3_delivery_guest import inputs, ref

PAIRS = [("caddy", "nginx")] + [(name, "caddy") for name in counts.BUILDS] + screen.PAIRS


def check_plan(plan):
    cfg = plan["inputs"]
    probe = plan["mode"] == "probe"
    require(plan["schema"] == study.SCHEMA and plan["schedule"] == study.schedule(plan["mode"]))
    require(plan["go_default"] is False and plan["release"] == "BLOCKED" and (plan["probe"] is None) == probe)
    require(cfg["gates"] == ref.GATES and cfg["tls"] == "hybrid-required" and cfg["reference"] == inputs.server.REFERENCE)
    require(cfg["image"] == inputs.IMAGE and cfg["nginx"] == study.NGINX and cfg["caddy"] == study.CADDY)
    require(cfg["caddy_source"] == runner.box.IMAGE and cfg["loss"] == 0 and cfg["network"] == "loopback")
    require(cfg["payloads"] == {k: list(v) for k, v in inputs.PAYLOADS.items()})
    require(cfg["go"] == "go1.27.5" and cfg["quic_go"] == "v0.67.0" and re.fullmatch("[0-9a-f]{40}", cfg["source"]))
    require(set(cfg["builds"]) == {"driver", *counts.BUILDS})
    require(set(cfg["scripts"]) == {"scripts/" + s + ".py" for s in inputs.MODULES})
    for name, build in cfg["builds"].items():
        require(build["tags"] == inputs.tags(name, probe) and re.fullmatch("[0-9a-f]{64}", build["sha256"]))


def reading(row, profile, n, hz):
    result = screen.timings(row, profile, n, wire=DELIVERY_WIRE)
    if result is None:
        return None
    require(integer(row["bracket_ns"], row["elapsed_ns"]) and integer(row["sampling_ns"]))
    usage = row["cgroup"]
    require(set(usage) == {"nr_throttled", "throttled_usec", "usage_usec"})
    require(all(integer(v) for v in usage.values()) and usage["usage_usec"] > 0)
    info = row["cpu"]
    require(info["valid"] is True and set(info["processes"]) == {"edge", "engine"})
    for name, part in info["processes"].items():
        cpu.check_process(part, hz)
        result[name + "_cpu"] = part["cpu_ns"] / n
    require(integer(info["cpu_ns"], 1) and info["cpu_ns"] == sum(p["cpu_ns"] for p in info["processes"].values()))
    result["cpu"] = info["cpu_ns"] / n
    return result


def observation(block, spec, plan):
    passed = runner.verify(block, spec, plan)
    probe = plan["mode"] == "probe"
    values, errors, late = {}, [], {}
    total = primed = throttles = usec = 0
    hz = block["ready"]["calibration"]["ticks_per_second"]
    for arm in block["arms"]:
        name = arm["name"]
        if name in counts.BUILDS:
            counts.verified_counters(ref.packed(arm["counters"]), probe, name, allow_late=not probe)
            if "private_reads" in arm["counters"]:
                late[name] = arm["counters"]["private_reads"].get("late_empty_fresh", 0)
        else:
            require("counters" not in arm)
        metrics = values.setdefault(name, {})
        for c, profile in zip(arm["cells"], study.expected(spec, name, arm["mode"]), strict=True):
            key = (arm["mode"] + "-" if probe else "") + profile["workload"]
            require(key not in metrics)
            total += c["successes"]
            primed += len(c["primes"]) - c["prime_errors"]
            metrics[key] = reading(c, profile, spec["n"], hz)
            throttles += c["cgroup"]["nr_throttled"]
            usec += c["cgroup"]["throttled_usec"]
            if metrics[key] is None:
                errors.append({"arm": name, "cell": key, "prime_errors": c["prime_errors"],
                               "errors": c["errors"], "unissued": c["n"] - c["issued"]})
    require(passed == (not errors))
    return {"number": spec["number"], "arms": values, "errors": errors, "successes": total, "late_empty_fresh": late,
            "primed": primed, "throttles": throttles, "throttled_usec": usec}


def replay(root, probe_root):
    probe = ref.load(probe_root / "plan.json.gz")
    check_plan(probe)
    require(probe["mode"] == "probe")
    probe_block = ref.load(probe_root / "block-01.json.gz")
    verified = observation(probe_block, probe["schedule"][0], probe)
    require(not verified["errors"])
    plan = ref.load(root / "plan.json.gz")
    check_plan(plan)
    require(plan["mode"] == "timing")
    require(runner.prerequisite(probe_root.resolve(), plan["probe"]["block"], plan["inputs"]) == plan["probe"])
    blocks = [observation(ref.load(root / f"block-{s['number']:02d}.json.gz"), s, plan) for s in plan["schedule"]]
    return {"schema": study.SCHEMA, "registration_sha256": ref.digest(plan), "go_default": False,
            "release": "BLOCKED", "complete": not any(b["errors"] for b in blocks),
            "probe": {"successes": verified["successes"], "primes": verified["primed"]},
            "expected": 12 * 6 * 3 * 256, "successes": sum(b["successes"] for b in blocks),
            "primes": sum(b["primed"] for b in blocks), "blocks": blocks,
            "throttles": sum(b["throttles"] for b in blocks),
            "throttled_usec": sum(b["throttled_usec"] for b in blocks),
            "comparisons": screen.comparisons(blocks, pairs=PAIRS, count=12)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("probe", type=Path)
    options = parser.parse_args()
    summary = replay(options.source, options.probe)
    ref.save(options.source / "summary.json.gz", summary)
    print("Verified", summary["successes"], "of", summary["expected"], "plus", summary["primes"], "primes")
    print("Throttling events", summary["throttles"], "microseconds", summary["throttled_usec"])
    raise SystemExit(int(not summary["complete"]))
