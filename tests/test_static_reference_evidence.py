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
    assert len(blocks) == (2 if control else 20)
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
