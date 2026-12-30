"""Synthetic, in-memory conventional comparison receipts."""
from functools import lru_cache
import json
from pathlib import Path

import pytest


@pytest.fixture
def grade(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_static_verdict
    return http3_static_verdict


@lru_cache(None)
def example(arm, protocol, mode, workload, workers, elapsed, latency, cost):
    from http3_static_cells import PAYLOADS, WIRE
    n = 1024
    size, digest = PAYLOADS[workload]
    tls = protocol != "plain"
    fresh = mode == "fresh"
    roles = ["engine", "edge"] if tls else ["engine"]
    processes = {k: {"user_ticks": cost // len(roles), "system_ticks": 0,
                     "rss_before": 128, "rss_after": 256} for k in roles}
    return {
        "arm": arm, "protocol": protocol, "mode": mode, "workload": workload, "workers": workers,
        "n": n, "expected_bytes": size, "expected_sha256": digest, "elapsed_ns": elapsed,
        "successes": n, "issued": n, "errors": 0, "failures": [], "exit": 0,
        "prime_errors": 0, "primes": [] if fresh else [
            {"worker": i, "status": 200, "error": "", "dials": 1, "handshakes": int(tls),
             "bytes": size, "latency_ns": 41, "ttfb_ns": 22, "connect_ns": 5,
             "handshake_ns": 7 if tls else 0} for i in range(workers)],
        "http": WIRE[protocol][0], "alpn": WIRE[protocol][1],
        "tls": {"version": "TLS1.3", "cipher": "TLS_AES_128_GCM_SHA256", "group": "X25519MLKEM768"}
        if tls else None,
        "dials": n if fresh else 0, "handshakes": n if fresh and tls else 0,
        "reused": 0 if fresh else n, "resumed": 0, "rps": n * 10**9 / elapsed,
        "latency_ns": [latency] * n, "ttfb_ns": [23] * n, "connect_ns": [5 if fresh else 0] * n,
        "handshake_ns": [7 if fresh and tls else 0] * n, "p50_ns": latency, "p95_ns": latency,
        "p99_ns": latency, "p999_ns": None, "sampling_ns": 20, "bracket_ns": elapsed + 20,
        "cpu": {"processes": processes, "cpu_ns": cost * 2, "valid": True},
    }


def block(number, control=False, compared=(1024000, 1000, 100000)):
    from http3_static_cells import schedule
    arms = []
    for plan in schedule(number, control):
        arm = plan["arm"]
        secured = arm.startswith("nginx") or arm in ("hidden_h3", "tcp_only")
        incumbent = arm.startswith(("direct", "nginx"))
        perf = (1024000, 1000, 100000) if arm.endswith("_a") else compared
        stack = ["engine", "edge"] if secured else ["engine"]
        arms.append({
            "arm": arm, "stack": stack, "released": True, "tcp_released": len(stack),
            "udp_rebound": arm == "hidden_h3",
            "source": "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445" if incumbent
            else "e9502dd0d6167bb3336f3373a328b7415c17e69c",
            "cells": [dict(example(arm, p["protocol"], p["mode"], p["workload"], p["workers"], *perf))
                      for p in plan["cells"]],
        })
    return {"number": number, "control": control, "requests": 1024, "status": "complete",
            "calibration": {"samples": 128, "timebase": [2, 1], "measured_ns": 14000,
                            "reference_ns": 14000, "minimum_increment_ns": 100},
            "arms": arms}


def fault(n):
    return {"number": n, "control": False, "requests": 1024, "status": "fault",
            "fault_sha256": f"{n:064x}", "arms": []}


def test_repeatability_is_descriptive_and_exact(grade):
    a = block(1, True)
    b = block(2, True, (2048000, 1500, 300000))
    result = grade.summarize([a, b], control=True)
    assert len(result["cells"]) == 54 and result["complete_blocks"] == 2
    assert result["P01"] == result["P03"] == "BLOCKED"
    for row in result["cells"]:
        assert row["throughput"]["confidence_interval"] == [0.5, 1.0]
        assert row["p99"]["confidence_interval"] == [1.0, 1.5]
        assert row["cpu"]["confidence_interval"] == [1.0, 3.0]
        assert row["throughput"]["median"] == 0.75
        assert {row[k]["verdict"] for k in ("throughput", "p99", "cpu")} == {"BLOCKED"}
    json.dumps(result, allow_nan=False)


def test_paired_intervals_use_frozen_resamples(grade):
    import benchmark_asgi_waypoint
    for n in (2, 7, 20):
        ratios = tuple(((i * 31 + 5) % 23 + 1) / 17 for i in range(n))
        expected = benchmark_asgi_waypoint.interval(list(ratios))
        assert grade._interval(ratios) == expected["confidence_interval"]


def test_first_twenty_complete_blocks_and_missing_claims(grade):
    records = [fault(i) for i in range(1, 5)] + [block(i) for i in range(5, 25)]
    result = grade.summarize(records, control=False)
    assert result["attempts"] == 24 and result["complete_blocks"] == 20
    assert len(result["cells"]) == 90 and len(result["faults"]) == 4
    assert result["observed"]["P01"] == result["observed"]["P03"] == "PASS"
    assert result["P01"] == result["P03"] == "BLOCKED"
    assert set(result["missing"].values()) == {"BLOCKED"}
    assert all(row["cpu"]["samples"] == 20 for row in result["cells"])


@pytest.mark.parametrize("metric,lower,upper,want", [
    ("throughput", .95, 1.2, "PASS"), ("throughput", .91, .95, "BLOCKED"),
    ("throughput", .94, .949, "FAIL"), ("p99", 1.0, 1.10, "PASS"),
    ("p99", 1.10, 1.2, "BLOCKED"), ("p99", 1.101, 1.2, "FAIL"),
    ("cpu", .85, 1.1, "PASS"), ("cpu", 1.0, 1.2, "BLOCKED"), ("cpu", 1.11, 1.2, "FAIL"),
])
def test_exact_bounds(grade, metric, lower, upper, want):
    assert grade._verdict(metric, lower, upper) == want


@pytest.mark.parametrize("change", [
    {"number": 2}, {"control": 0}, {"requests": 1000}, {"status": "failed"},
    {"status": "fault"}, {"status": "fault", "fault_sha256": "A" * 64},
])
def test_rejects_unregistered_attempts(grade, change):
    with pytest.raises(ValueError):
        grade.summarize([{**block(1), **change}], control=False)


def test_rejects_extra_attempts_and_out_of_order_evidence(grade):
    with pytest.raises(ValueError):
        grade.summarize([fault(i) for i in range(1, 26)], control=False)
    for mutate in (
        lambda arms: arms.reverse(),
        lambda arms: arms[0]["cells"].reverse(),
        lambda arms: arms[0].update(source="a" * 40),
        lambda arms: arms[0]["cells"][0].update(arm="nginx_a"),
        lambda arms: arms[0]["cells"][0].update(workers=True),
        lambda arms: arms[0]["cells"][0].update(p99_ns=1),
        lambda arms: arms[0]["cells"][0].update(rps=0.3),
        lambda arms: arms[0]["cells"][0].update(cpu={"valid": True, "cpu_ns": 17, "processes": {}}),
    ):
        b = block(1)
        mutate(b["arms"])
        with pytest.raises(ValueError):
            grade.summarize([b], control=False)


@pytest.mark.parametrize("change", [
    {"exit": 1, "errors": 1, "failures": [{"index": 0, "reason": "timeout", "status": 0}]},
    {"prime_errors": 1, "exit": 1}, {"expected_sha256": "0" * 64},
    {"expected_bytes": 9}, {"resumed": 1}, {"http": "HTTP/3.0"},
])
def test_outcomes_override_partial_intervals_and_faults(grade, change):
    b = block(1)
    b["arms"][0]["cells"][0].update(change)
    for status in ["complete", "fault"]:
        b.update(status=status)
        if status == "fault":
            b["fault_sha256"] = "e" * 64
        result = grade.summarize([b], control=False)
        assert result["P01"] == result["P03"] == "FAIL"


def test_missing_and_short_evidence_cannot_score(grade):
    for change in ({"latency_ns": [1000] * 999}, {"issued": 999, "successes": 999, "p99_ns": None}):
        b = block(1)
        b["arms"][0]["cells"][0].update(change)
        result = grade.summarize([b], control=False)
        assert result["P01"] == result["P03"] == "BLOCKED"
        assert all(row["p99"]["median"] is None for row in result["cells"])
    a = grade.summarize([], control=False)
    assert len(a["cells"]) == 90 and a["complete_blocks"] == 0


def test_incomplete_evidence_stays_in_the_ordered_run(grade):
    a, b, c = [block(i, True) for i in (1, 2, 3)]
    b["arms"][0]["cells"][0]["ttfb_ns"] = []
    r = grade.summarize([a, b, c], control=True)
    assert r["partial"] and r["complete_blocks"] == 2 and r["attempts"] == 3
    assert all(row["p99"]["confidence_interval"] is None for row in r["cells"])
    b["arms"][0]["cells"][0]["resumed"] = 1
    assert grade.summarize([a, b, c], control=True)["P01"] == "FAIL"


def test_zero_counters_block_cpu_only(grade):
    a, b = block(1, True), block(2, True)
    cell = a["arms"][0]["cells"][0]
    cell["cpu"] = {"valid": False, "cpu_ns": 0, "processes": {
        "engine": {"user_ticks": 0, "system_ticks": 0, "rss_before": 12, "rss_after": 34}}}
    results = grade.summarize([a, b], control=True)
    affected = [r for r in results["cells"] if r["cpu"]["confidence_interval"] is None]
    assert len(affected) == 1 and affected[0]["throughput"]["confidence_interval"] == [1.0, 1.0]
    assert affected[0]["cpu"]["verdict"] == "BLOCKED"


def test_fault_with_retained_rows_needs_no_usable_cpu_clock(grade):
    b = block(1)
    b.update(status="fault", fault_sha256="7" * 64)
    del b["calibration"]
    b["arms"] = b["arms"][:1]
    result = grade.summarize([b, block(2)], control=False)
    assert result["attempts"] == 2 and result["complete_blocks"] == 1
    assert not result["partial"] and result["P03"] == "BLOCKED"
    b["arms"][0]["cells"][0]["errors"] = 1
    assert grade.summarize([b], control=False)["P03"] == "FAIL"


def test_failures_cannot_buy_a_twenty_first_attempt(grade):
    records = [block(i) for i in range(1, 21)]
    for b in records:
        for arm in b["arms"]:
            for observation in arm["cells"]:
                observation["exit"] = 1
    with pytest.raises(ValueError):
        grade.summarize([*records, fault(21)], control=False)


def test_only_complete_valid_pairs_can_change_an_observed_gate(grade):
    records = [block(i, compared=(2048000, 1000, 100000)) for i in range(1, 21)]
    for b in records:
        for arm in b["arms"]:
            for observation in arm["cells"]:
                if arm["arm"] == "hidden_h3" and observation["protocol"] == "h2":
                    observation["cpu"] = example("hidden_h3", "h2", "fresh", "small_json",
                                                  1, 2048000, 1000, 130000)["cpu"]
    result = grade.summarize(records, control=False)
    assert result["P01"] == result["P03"] == "FAIL"
    assert result["observed"]["p99"] == "PASS"
    failures = [c for c in result["cells"] if c["cpu"]["verdict"] == "FAIL"]
    assert len(failures) == 18 and all(c["cpu"]["median"] == 1.3 for c in failures)


def test_malformed_calibration_or_stack_evidence_is_refused(grade):
    for change in ({"timebase": [1, 0]}, {"measured_ns": 20000}, {"minimum_increment_ns": 0}, {"samples": 127}):
        b = block(1)
        b["calibration"].update(change)
        with pytest.raises(ValueError):
            grade.summarize([b], control=False)
    for change in ({"released": False}, {"tcp_released": True}, {"udp_rebound": True}, {"stack": ["engine", "edge"]}):
        b = block(1)
        b["arms"][0].update(change)
        with pytest.raises(ValueError):
            grade.summarize([b], control=False)
