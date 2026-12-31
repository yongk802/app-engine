"""Independently recheck the delivery screen and estimate paired effects."""
from __future__ import annotations

import argparse
from pathlib import Path
from statistics import median

import http3_static_cells as cells
from http3_static_cells import require
import http3_static_verdict as frozen
import run_http3_delivery_screen as screen
from run_http3_delivery_screen import lab, ref

METRICS = ("throughput", "cpu", "engine_cpu", "edge_cpu", "first_p50", "first_p95", "p50", "p95")
PAIRS = [(a, "nginx") for a in screen.ARMS[1:]] + [
    ("batch", "stock"), ("lease", "stock"), ("both", "stock"), ("both", "batch"), ("both", "lease")]


def cell_key(spec):
    return "-".join(str(spec[k]) for k in ("protocol", "workload", "mode", "workers"))


def timings(row, spec, n, *, wire=cells.WIRE):
    require(spec.items() <= row.items() and row["n"] == n)
    if not lab.complete(row):
        return None
    size, digest = cells.PAYLOADS[spec["workload"]]
    require(row["expected_bytes"] == size and row["expected_sha256"] == digest and not row["failures"])
    require((row["http"], row["alpn"]) == wire[spec["protocol"]] and row["tls"] == frozen.TLS)
    warm = spec["mode"] == "warm"
    require(len(row["primes"]) == (spec["workers"] if warm else 0))
    require(all(frozen._prime_ok(p, i, size, True) for i, p in enumerate(row["primes"])))
    require(row["reused"] == (n if warm else 0) and row["dials"] == row["handshakes"] == n - row["reused"])
    require(not row["resumed"] and cells.integer(row["elapsed_ns"], 1))
    samples = [row[k] for k in cells._TIMES]
    require(all(len(x) == n for x in samples))
    for latency, first, connect, handshake in zip(*samples, strict=True):
        require(all(cells.integer(x) for x in (latency, first, connect, handshake)))
        require(connect + handshake < first <= latency <= row["elapsed_ns"])
        require((connect == 0) == warm and (handshake == 0) == warm)
    stats = cells._stats(samples[0])
    require(stats.items() <= row.items() and row["rps"] == n * 1_000_000_000 / row["elapsed_ns"])
    first = cells._stats(samples[1])
    return {"throughput": row["rps"], "first_p50": first["p50_ns"], "first_p95": first["p95_ns"],
            "p50": stats["p50_ns"], "p95": stats["p95_ns"]}


def observe(row, spec, n, calibration, *, wire=cells.WIRE):
    result = timings(row, spec, n, wire=wire)
    if result is None:
        return None
    cpu = frozen._cpu(row, ("engine", "edge"), calibration)
    require(cpu is not None and cpu > 0 and result["p95"] is not None)
    top, bottom = calibration["timebase"]
    result["cpu"] = cpu
    for role, part in row["cpu"]["processes"].items():
        result[role + "_cpu"] = (part["system_ticks"] + part["user_ticks"]) * top / bottom / n
    return result


def interval(name, ratios, *, count=screen.BLOCKS):
    require(len(ratios) == count)
    if None in ratios:
        return {"verdict": "FAILED_WORK", "ratios": ratios}
    require(all(x > 0 for x in ratios))
    low, high = frozen._interval(ratios)
    better = low > 1 if name == "throughput" else high < 1
    worse = high < 1 if name == "throughput" else low > 1
    return {"verdict": "better" if better else "worse" if worse else "uncertain",
            "median": median(ratios), "lower": low, "upper": high, "ratios": ratios}


def check_plan(plan):
    require(plan["schema"] == screen.SCHEMA and plan["n"] == screen.N and plan["release"] == "BLOCKED")
    require(plan["schedule"] == screen.schedule() and plan["reference"] == screen.server.REFERENCE)
    env = plan["environment"]
    require(env["go_default"] is False and env["tls"] == "hybrid-required" and env["network"] == "loopback")
    require(env["gates"] == ref.GATES and env["loss"] == 0 and env["client"]["sha256"] == lab.CLIENT_SHA)
    require(plan["archives"].keys() == {env["source"], plan["reference"]})
    require(plan["builds"].keys() == lab.BUILDS.keys() and
            all(plan["builds"][k]["tags"] == list(tags) for k, tags in lab.BUILDS.items()))
    require(len({v["sha256"] for v in plan["builds"].values()}) == 4)
    require(plan["paired"] == {"seed": screen.SEED, "resamples": 10000, "estimand": "median of paired ratios"})


def observation(block, spec, plan):
    require(block["schema"] == screen.SCHEMA and block["registration_sha256"] == ref.digest(plan))
    require(block["number"] == spec["number"] and block["status"] in {"failed", "complete"})
    require([a["name"] for a in block["arms"]] == spec["order"])
    require(block["status"] == ("complete" if all(a["accounted"] for a in block["arms"]) else "failed"))
    calibration = block["calibration"]
    frozen._calibration(calibration)
    seen, errors, total, primed = {}, [], 0, 0
    for arm in block["arms"]:
        name = arm["name"]
        require(arm["source"] == (plan["reference"] if name == "nginx" else plan["environment"]["source"]))
        require(arm["released"] and not arm["udp_rebound"] and arm["tcp_released"] == 2)
        require(arm["stack"] == ["engine", "edge"] and screen.accounting(arm) == arm["accounted"])
        readings = seen[name] = {}
        for cell, profile in zip(arm["cells"], spec["cells"], strict=True):
            key = cell_key(profile)
            total += cell["successes"]
            primed += len(cell["primes"]) - cell["prime_errors"]
            readings[key] = observe(cell, profile, screen.N, calibration)
            if readings[key] is None:
                errors.append({"arm": name, "cell": key, "prime_errors": cell["prime_errors"],
                               "errors": cell["errors"], "unissued": cell["n"] - cell["issued"]})
        if not arm["accounted"] and None not in readings.values():
            raise ValueError("unresolved arm accounting")
    return {"arms": seen, "errors": errors, "successes": total, "primed": primed, "number": spec["number"]}


def comparisons(blocks, *, pairs=PAIRS, count=screen.BLOCKS, metrics_list=METRICS):
    results = {}
    for treatment, control in pairs:
        pair = results[treatment + "/" + control] = {}
        for key in blocks[0]["arms"][control]:
            rows = [(b["arms"][treatment][key], b["arms"][control][key]) for b in blocks]
            metrics = pair[key] = {}
            for name in metrics_list:
                ratios = [a[name] / b[name] if a and b else None for a, b in rows]
                metrics[name] = interval(name, ratios, count=count)
    return results


def analyze(plan, blocks):
    check_plan(plan)
    values = [observation(b, spec, plan) for b, spec in zip(blocks, plan["schedule"], strict=True)]
    return {"schema": screen.SCHEMA, "registration_sha256": ref.digest(plan), "go_default": False,
            "release": "BLOCKED", "complete": not any(b["errors"] for b in values),
            "expected": screen.BLOCKS * len(screen.ARMS) * len(plan["schedule"][0]["cells"]) * screen.N,
            "successes": sum(b["successes"] for b in values), "primes": sum(b["primed"] for b in values),
            "blocks": values, "comparisons": comparisons(values)}


def replay(root):
    return analyze(ref.load(root / "plan.json.gz"), [
        ref.load(root / f"block-{i:02d}.json.gz") for i in range(1, screen.BLOCKS + 1)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    options = parser.parse_args()
    summary = replay(options.source)
    ref.save(options.source / "summary.json.gz", summary)
    print("Verified responses", summary["successes"], "of", summary["expected"], "plus", summary["primes"], "primes")
    raise SystemExit(int(not summary["complete"]))
