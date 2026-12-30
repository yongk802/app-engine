"""Pure grader for the frozen static portion of P01 and P03.

The caller authenticates the run manifest and independent fault evidence.
A fault digest never excuses an observed path or fixture failure.
"""
from __future__ import annotations

from functools import lru_cache
from operator import itemgetter
import random
import re
from statistics import median

import http3_static_cells as cells
from http3_static_cells import integer, require

REFERENCE = "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
CANDIDATE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
REQUESTS = 1024
REQUIRED = 20
METRICS = ("throughput", "p99", "cpu")
TLS = {"version": "TLS1.3", "group": "X25519MLKEM768", "cipher": "TLS_AES_128_GCM_SHA256"}


@lru_cache(maxsize=2)
def _draws(n):
    # choices over positions consumes exactly the same random stream as the
    # waypoint's choices over values. Keep chronological order until resampling.
    rng = random.Random(20261222)
    return tuple(itemgetter(*rng.choices(range(n), k=n)) for _ in range(10_000))


def _interval(ratios):
    require(2 <= len(ratios) <= REQUIRED)
    if min(ratios) == max(ratios):
        return [ratios[0], ratios[0]]
    estimates = sorted(median(pick(ratios)) for pick in _draws(len(ratios)))
    return [estimates[249], estimates[9749]]


def _verdict(metric, lower, upper):
    if metric == "throughput":
        return "FAIL" if upper < 0.95 else "PASS" if lower >= 0.95 else "BLOCKED"
    return "FAIL" if lower > 1.10 else "PASS" if upper <= 1.10 else "BLOCKED"


def _merge(values):
    states = set(values)
    return "FAIL" if "FAIL" in states else "PASS" if states == {"PASS"} else "BLOCKED"


def _metric(name, ratios, blocks, control, failed, intervals):
    complete = len(ratios) == blocks and blocks > 0
    bounds = None
    verdict = "BLOCKED"
    if complete and (blocks == REQUIRED or (control and blocks >= 2)):
        key = tuple(ratios)
        if key not in intervals:
            intervals[key] = _interval(key)
        bounds = intervals[key]
        if not control:
            verdict = _verdict(name, *bounds)
    return {"samples": len(ratios), "median": median(ratios) if complete else None,
            "confidence_interval": bounds, "verdict": "FAIL" if failed else verdict}


def _calibration(row):
    require(type(row) is dict and all(integer(row.get(k), 1) for k in (
        "samples", "measured_ns", "reference_ns", "minimum_increment_ns")))
    scale = row.get("timebase")
    require(type(scale) in (list, tuple) and len(scale) == 2 and all(integer(k, 1) for k in scale))
    require(row["samples"] == 128 and row["minimum_increment_ns"] < 1_000_000)
    require(0.98 <= row["measured_ns"] / row["reference_ns"] <= 1.02)
    require(row["measured_ns"] >= row["samples"] * row["minimum_increment_ns"])
    return tuple(scale)


def _cpu(row, stack, calibration):
    if calibration is None or not {"cpu", "bracket_ns", "sampling_ns"} <= row.keys():
        return None
    require(integer(row["bracket_ns"], row["elapsed_ns"]) and integer(row["sampling_ns"]))
    cpu = row["cpu"]
    require(type(cpu) is dict and type(cpu.get("valid")) is bool and integer(cpu.get("cpu_ns")))
    parts = cpu.get("processes")
    require(type(parts) is dict and set(parts) == set(stack))
    ticks = []
    for proc in parts.values():
        require(type(proc) is dict and integer(proc.get("rss_before"), 1) and integer(proc.get("rss_after"), 1))
        require(integer(proc.get("user_ticks")) and integer(proc.get("system_ticks")))
        ticks.append(proc["user_ticks"] + proc["system_ticks"])
    num, den = calibration["timebase"]
    total = sum(ticks) * num // den
    require(cpu["cpu_ns"] == total and cpu["valid"] == all(ticks))
    # The calibration loop's shortest workload is not the counter's tick period.
    if cpu["valid"] and total > 0:
        return total / row["successes"]
    return None


def _prime_ok(row, index, size, tls):
    require(type(row) is dict and all(integer(row.get(k)) for k in cells._NUMBERS))
    return (row.get("error") == "" and row["status"] == 200 and row["bytes"] == size
            and row["worker"] == index and row["dials"] == 1 and row["handshakes"] == int(tls)
            and row["connect_ns"] > 0 and (row["handshake_ns"] > 0) == tls
            and row["connect_ns"] + row["handshake_ns"] < row["ttfb_ns"] <= row["latency_ns"])


def _observation(row, spec, stack, calibration):
    """Return metric values, None for an incomplete record, or FAIL for a path failure."""
    size, digest = cells.PAYLOADS[spec["workload"]]
    tls = spec["protocol"] != "plain"
    warm = spec["mode"] == "warm"
    if (row.get("exit") or row.get("errors") or row.get("prime_errors") or row.get("failures")
            or (row.get("expected_bytes"), row.get("expected_sha256")) != (size, digest)):
        return "FAIL"
    require(all(integer(row.get(k)) for k in (
        "n", "issued", "successes", "elapsed_ns", "exit", "errors", "prime_errors", "expected_bytes",
        "dials", "handshakes", "reused", "resumed")))
    require(row.get("failures") == [] and type(row.get("primes")) is list and len(row["primes"]) <= spec["workers"])
    if not all(_prime_ok(p, i, size, tls) for i, p in enumerate(row["primes"])):
        return "FAIL"
    if row["resumed"] or (row["successes"] and (
            (row.get("http"), row.get("alpn")) != cells.WIRE[spec["protocol"]]
            or row.get("tls") != (TLS if tls else None))):
        return "FAIL"
    count = row["issued"]
    arrays = [row.get(k) for k in cells._TIMES]
    require(all(type(v) is list and len(v) <= REQUESTS for v in arrays))
    require(count <= REQUESTS and row["n"] <= REQUESTS and row["successes"] <= REQUESTS)
    if (len(row["primes"]) != (spec["workers"] if warm else 0) or count != REQUESTS
            or row["n"] != count or row["successes"] != count or any(len(v) != count for v in arrays)):
        return None
    if (row["reused"] != (count if warm else 0) or row["dials"] != (0 if warm else count)
            or row["handshakes"] != (count if tls and not warm else 0)):
        return "FAIL"
    elapsed = row["elapsed_ns"]
    for latency, first, connect, handshake in zip(*arrays):
        require(type(latency) is type(first) is type(connect) is type(handshake) is int)
        require(0 <= connect and 0 <= handshake and connect + handshake < first <= latency <= elapsed)
        if (connect > 0) == warm or (handshake > 0) != (tls and not warm):
            return "FAIL"
    # Sort once to check all published quantiles, including the null P99.9.
    stats = cells._stats(arrays[0])
    require(all(k in row and type(row[k]) is type(v) and row[k] == v for k, v in stats.items()))
    throughput = count * 1_000_000_000 / elapsed
    require(type(row.get("rps")) in (int, float) and row["rps"] == throughput)
    return throughput, stats["p99_ns"], _cpu(row, stack, calibration)


def _key(arm, spec):
    return arm, spec["protocol"], spec["workload"], spec["mode"], spec["workers"]


def _pairs(control):
    for arm in cells.schedule(1, control):
        name = arm["arm"]
        if name.endswith("_a"):
            continue
        for spec in arm["cells"]:
            reference = "direct_a" if spec["protocol"] == "plain" else "nginx_a"
            yield _key(reference, spec), _key(name, spec), spec


def _block(block, plan, fault):
    arms = block.get("arms", [] if fault else None)
    require(type(arms) is list and len(arms) <= len(plan))
    partial = len(arms) != len(plan)
    data, failures = {}, set()
    for arm, expected in zip(arms, plan):
        name = expected["arm"]
        require(type(arm) is dict and arm.get("arm") == name)
        source = REFERENCE if name.startswith(("direct_", "nginx_")) else CANDIDATE
        stack = ["engine"] if expected["cells"][0]["protocol"] == "plain" else ["engine", "edge"]
        require(arm.get("source") == source)
        if not fault or "stack" in arm:
            require(arm.get("stack") == stack)
        if not fault or arm.get("released"):
            require(arm.get("released") is True and integer(arm.get("tcp_released")))
            require(arm["tcp_released"] == len(stack) and arm.get("udp_rebound") is (name == "hidden_h3"))
        rows = arm.get("cells", [])
        require(type(rows) is list and len(rows) <= len(expected["cells"]))
        partial |= len(rows) != len(expected["cells"])
        for row, spec in zip(rows, expected["cells"]):
            require(type(row) is dict and row.get("arm") == name and integer(row.get("workers")))
            require(all(row.get(k) == v for k, v in spec.items()))
            key = _key(name, spec)
            value = _observation(row, spec, stack, None if fault else block["calibration"])
            if value == "FAIL":
                failures.add(key)
            elif value is None:
                partial = True
            else:
                data[key] = value
    return data, failures, partial


def _grade(blocks, control):
    complete, faults, failed, scale = [], [], set(), None
    partial = 0
    for i, block in enumerate(blocks, 1):
        # A truncated record occupies its original slot. Only a verified fault
        # permits a replacement, and no attempt may follow the stopping point.
        require(len(complete) + partial < REQUIRED and i <= 24)
        require(type(block) is dict and integer(block.get("number")) and block["number"] == i)
        require(block.get("control") is control and integer(block.get("requests")) and block["requests"] == REQUESTS)
        require(block.get("status") in ("complete", "fault"))
        fault = block["status"] == "fault"
        if fault:
            digest = block.get("fault_sha256")
            require(type(digest) is str and re.fullmatch("[a-f0-9]{64}", digest))
            faults.append({"number": i, "fault_sha256": digest})
        else:
            require("fault_sha256" not in block)
            current = _calibration(block.get("calibration"))
            require(scale is None or scale == current)
            scale = current
        data, errors, incomplete = _block(block, cells.schedule(i, control), fault)
        failed.update(errors)
        if not fault:
            if incomplete:
                partial += 1
            else:
                complete.append(data)
    return complete, faults, failed, partial


def summarize(blocks, *, control):
    """Return static observations only. Neither full gate can pass from this lane."""
    require(type(control) is bool)
    complete, faults, failures, partial = _grade(blocks, control)
    rows, intervals = [], {}
    for a, b, spec in _pairs(control):
        failed = a in failures or b in failures
        metrics = {}
        for i, name in enumerate(METRICS):
            ratios = [d[b][i] / d[a][i] for d in complete
                      if a in d and b in d and d[a][i] is not None and d[b][i] is not None]
            metrics[name] = _metric(name, ratios, len(complete) + partial, control, failed, intervals)
        rows.append({**spec, "control_arm": a[0], "comparison_arm": b[0], **metrics})
    observed = {k: _merge(r[k]["verdict"] for r in rows) for k in METRICS}
    observed["P01"] = _merge((observed["throughput"], observed["p99"]))
    observed["P03"] = observed["cpu"]
    return {"control": control, "attempts": len(complete) + len(faults) + partial,
            "complete_blocks": len(complete), "faults": faults, "partial": bool(partial),
            "observed": observed, "cells": rows,
            "missing": {"h3_enabled_plaintext": "BLOCKED", "primary_mixed_cpu": "BLOCKED"},
            "P01": _merge((observed["P01"], "BLOCKED")), "P03": _merge((observed["P03"], "BLOCKED"))}
