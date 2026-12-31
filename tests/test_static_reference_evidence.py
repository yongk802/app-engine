"""Replay the fixed, counterbalanced reference experiments from the retained requests."""
import gzip
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
REGISTRATION = "4d09621fe5b10c88aed1090624a7bc2c25881ee8a21714389aa215c4830f8177"


def checked(name, digest):
    raw = (RESULTS / f"static-{name}.json.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    data = gzip.decompress(raw)
    assert len(data) <= 16 << 20
    return json.loads(data)


def series(control, digest, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_static_verdict as verifier
    import continue_http3_static_reference as continuation

    ruling = continuation.ruling()

    kind = "control" if control else "comparison"
    name = "repeatability" if control else "verdict"
    plan = checked("registration-4f448d0", REGISTRATION)
    assert plan["requests"] == 1024 and plan["control_blocks"] == 2 and plan["required"] == 20
    assert plan["bootstrap"] == {"samples": 10000, "seed": 20261222}
    assert plan["go_default"] is False and plan["release"] == "BLOCKED"
    inputs = plan["inputs"]
    assert inputs["runner"] == "4f448d0047cd76d6ec53e9a7f930f4c7dada0b84"
    assert inputs["edge_source"] == verifier.CANDIDATE and inputs["reference"] == verifier.REFERENCE
    assert inputs["proof_sha256"] == "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc"
    assert inputs["network"] == "loopback" and inputs["loss"] == 0 and inputs["go"] == "go1.27.5"
    record = checked(name, digest)
    assert record["registration_sha256"] == REGISTRATION
    blocks = []
    for i, sha in enumerate(record["block_sha256"], 1):
        block = checked(f"{kind}-{i:02}", sha)
        if not control:
            block = continuation.reviewed_row(block, i, sha, ruling)
            if i == continuation.STOP:
                assert block["status"] == "fault" and not block["arms"]
                blocks.append(block)
                continue
        assert block["control"] is control and block["status"] == "complete" and block["number"] == i
        assert block["registration_sha256"] == REGISTRATION
        registered = plan["schedule"][kind][i-1]["arms"]
        assert [a["arm"] for a in block["arms"]] == [a["arm"] for a in registered]
        for arm, expected in zip(block["arms"], registered):
            assert len(arm["cells"]) == len(expected["cells"])
            for row, spec in zip(arm["cells"], expected["cells"]):
                assert {k: row[k] for k in spec} == spec
                assert row["p999_ns"] is None
        blocks.append(block)
    assert len(blocks) == (2 if control else 21)
    if not control:
        complete = [b for b in blocks if b["status"] == "complete"]
        assert len(complete) == 20
        assert sum(b["arms"][0]["arm"] == "direct_a" for b in complete) == 11
        assert sum(b["arms"][0]["arm"] == "hidden_h3" for b in complete) == 9
    assert verifier.summarize(blocks, control=control) == record["summary"]
    return [c for block in blocks for arm in block["arms"] for c in arm["cells"]], record["summary"]


def test_same_source_controls_are_complete_but_not_a_transport_grade(monkeypatch):
    cells, summary = series(True, "f34e8b0ba077d69201b30e42d8af286f1c59b4ae9755d263b19d705f19318d78", monkeypatch)
    from http3_timing_audit import static_timing

    timing = static_timing(cells)
    assert {k: [round(v[p], 4) for p in ("median", "p95", "max")]
            for k, v in timing.items() if k != "cells"} == {
        "sampling_percent": [0.0095, 0.1201, 0.1457],
        "excess_percent": [0.0057, 0.0655, 0.1028],
    }
    assert len(cells) == 216
    assert sum(row["successes"] for row in cells) == 221184
    assert all(row["issued"] == row["successes"] == 1024 and row["prime_errors"] == 0
               and row["cpu"]["valid"] for row in cells)
    assert summary["P01"] == summary["P03"] == "BLOCKED"
    assert len(summary["cells"]) == 54
    for row in summary["cells"]:
        for key in ("throughput", "p99", "cpu"):
            assert row[key]["samples"] == 2 and row[key]["median"] > 0
            assert row[key]["verdict"] == "BLOCKED"


VERDICT = "66d8b023e8b5f9b36e23ce475cb9cbcb1b2ded224d18bf90e23615b2bad0f843"


def test_registered_cells_reproduce_the_verdict_and_each_published_row(monkeypatch):
    cells, summary = series(False, VERDICT, monkeypatch)
    from http3_timing_audit import static_timing
    from http3_reference_table import table

    assert len(cells) == 20 * 144
    assert summary["attempts"] == 21 and summary["complete_blocks"] == 20
    assert summary["faults"] == [{
        "number": 12, "fault_sha256": "56610aacdfecf61e436f403bbc8db4e231eae9eb68c7f51dc09a60bd58ccfd00",
    }]
    assert summary["missing"] == {"h3_enabled_plaintext": "BLOCKED", "primary_mixed_cpu": "BLOCKED"}
    assert summary["P01"] == "FAIL"
    assert summary["P03"] == "FAIL"
    assert sum(r["n"] for r in cells) == 2_949_120
    assert sum(len(r["primes"]) for r in cells) == 10_080
    failed, = [i for i, r in enumerate(cells) if r["prime_errors"]]
    # Attempt 12 stopped before any cells. Attempt 17 is completed block 16.
    assert failed == 15 * 144 + 40
    bad = cells[failed]
    assert bad["arm"] == "nginx_a" and bad["exit"] == 1 and bad["prime_errors"] == 2
    assert bad["issued"] == bad["successes"] == bad["errors"] == bad["elapsed_ns"] == 0
    assert not {"cpu", "sampling_ns", "bracket_ns"} & bad.keys()
    assert len(bad["primes"]) == 16
    assert [(p["worker"], p["error"], p["status"]) for p in bad["primes"] if p["error"]] == [
        (8, "status", 502), (13, "status", 502),
    ]
    key = dict(protocol="h2", workers=16, workload="large_json", mode="warm")
    assert key.items() <= bad.items()
    affected = [r for r in summary["cells"] if key.items() <= r.items()]
    assert len(affected) == 2
    assert {r["comparison_arm"] for r in affected} == {"tcp_only", "hidden_h3"}
    for r in summary["cells"]:
        for m in ("throughput", "p99", "cpu"):
            if r in affected:
                assert r["control_arm"] == "nginx_a"
                assert r[m] == dict(samples=19, median=None, confidence_interval=None, verdict="FAIL")
            else:
                assert r[m]["samples"] == 20 and r[m]["confidence_interval"] is not None
    measured = [r for r in cells if not r["prime_errors"]]
    assert all(r["issued"] == r["successes"] == 1024 and r["cpu"]["valid"] for r in measured)
    assert sum(r["successes"] for r in measured) == 2_948_096
    timing = static_timing(measured)
    assert timing["cells"] == 2879
    assert {k: [round(v[p], 4) for p in ("median", "p95", "max")]
            for k, v in timing.items() if k != "cells"} == {
        "sampling_percent": [0.0082, 0.1205, 0.3502],
        "excess_percent": [0.0053, 0.0693, 2.1267],
    }
    assert table(cells, summary) == (ROOT / "docs/transport/http3-reference-cells.md").read_text()


def cell_key(arm, cell):
    return (arm, cell["protocol"], cell["mode"], cell["workload"], cell["workers"])


def paired_observations(record):
    from collections import defaultdict
    import math

    assert record["registration_sha256"] == REGISTRATION
    registered = checked("registration-4f448d0", REGISTRATION)
    assert registered["bootstrap"] == {"seed": 20261222, "samples": 10000}
    series_by_key = defaultdict(list)
    costs = defaultdict(list)
    for number, pin in enumerate(record["block_sha256"], 1):
        block = checked(f"comparison-{number:02}", pin)
        assert block["number"] == number and block["registration_sha256"] == REGISTRATION
        if number == 12:
            assert block["status"] == "stopped" and not block["arms"]
            continue
        assert block["status"] == "complete"
        num, den = block["calibration"]["timebase"]
        for arm in block["arms"]:
            for row in arm["cells"]:
                group = series_by_key[cell_key(arm["arm"], row)]
                if row["prime_errors"]:
                    assert number == 17 and row["issued"] == 0
                    group.append(None)
                    continue
                assert row["successes"] == len(row["latency_ns"]) == 1024
                p99 = sorted(row["latency_ns"])[math.ceil(.99 * 1024) - 1]
                ticks = sum(p["user_ticks"] + p["system_ticks"] for p in row["cpu"]["processes"].values())
                cpu_ns = ticks * num // den
                assert cpu_ns == row["cpu"]["cpu_ns"] and p99 == row["p99_ns"]
                group.append((1024 * 10**9 / row["elapsed_ns"], p99, cpu_ns / 1024))
                if row["protocol"] != "plain":
                    processes = row["cpu"]["processes"]
                    costs[cell_key(arm["arm"], row)].append(tuple(
                        (p["user_ticks"] + p["system_ticks"]) * num / den / 1024 / 1000
                        for p in (processes["engine"], processes["edge"])
                    ))
    assert len(series_by_key) == 144 and all(len(g) == 20 for g in series_by_key.values())
    return series_by_key, costs


def test_recompute_intervals_directly_from_the_pinned_requests():
    """Use only raw records, CPU ticks and the fixed schedule, without the grader."""
    import random

    record = checked("verdict", VERDICT)
    series_by_key, costs = paired_observations(record)

    def middle(values):
        ordered = sorted(values)
        return (ordered[9] + ordered[10]) / 2

    def outcome(name, lo, hi):
        if name == "throughput":
            return "FAIL" if hi < .95 else "PASS" if lo >= .95 else "BLOCKED"
        return "FAIL" if lo > 1.10 else "PASS" if hi <= 1.10 else "BLOCKED"

    # Recreate the stream of block positions without using the original choices implementation.
    rng = random.Random(20261222)
    draws = [[int(20 * rng.random()) for _ in range(20)] for _ in range(10_000)]
    complete, unavailable = 0, 0
    for item in record["summary"]["cells"]:
        control = "direct_a" if item["protocol"] == "plain" else "nginx_a"
        left = series_by_key[cell_key(control, item)]
        right = series_by_key[cell_key(item["comparison_arm"], item)]
        for j, name in enumerate(("throughput", "p99", "cpu")):
            ratios = [b[j] / a[j] for a, b in zip(left, right, strict=True) if a and b]
            if len(ratios) == 19:
                assert left[15] is None and all(right)
                assert item[name] == dict(samples=19, median=None, confidence_interval=None, verdict="FAIL")
                unavailable += 1
                continue
            assert len(ratios) == 20
            bootstrap = sorted(middle(ratios[k] for k in draw) for draw in draws)
            lo, hi = bootstrap[249], bootstrap[9749]
            assert item[name] == dict(samples=20, median=middle(ratios),
                                      confidence_interval=[lo, hi], verdict=outcome(name, lo, hi))
            complete += 1
    assert (complete, unavailable) == (264, 6)
    assert_cpu_deltas(costs)


def assert_cpu_deltas(costs):
    from collections import defaultdict
    from statistics import median

    # Descriptive paired CPU deltas are separate from the frozen decisions.
    deltas = defaultdict(list)
    for (arm, wire, mode, task, workers), candidate in costs.items():
        if arm == "nginx_a":
            continue
        reference = costs["nginx_a", wire, mode, task, workers]
        if len(reference) != 20:
            assert len(reference) == 19 and (wire, mode, task, workers) == ("h2", "warm", "large_json", 16)
            continue
        engine, edge = [median(b[j] - a[j] for a, b in zip(reference, candidate, strict=True))
                        for j in range(2)]
        assert engine > 0 and edge > 0
        deltas[task].append((engine, edge))
    assert sum(b > a for cells in deltas.values() for a, b in cells) == 69
    assert {k: [len(v), *(round(median(column), 3) for column in zip(*v, strict=True))]
            for k, v in deltas.items()} == {
        "small_json": [24, 24.762, 288.767],
        "large_json": [22, 1246.889, 2131.679],
        "file_download": [24, 1261.603, 2798.576],
    }
