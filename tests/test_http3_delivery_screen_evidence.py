"""Replay the fixed 10-block Mac timing screen without invoking a listener."""
import copy
import hashlib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/http3-static-delivery/conventional"
PIN = "24a563a26b9e0601f701fcb6cecc005fcb900578c37b321a28a6e01a8df50ea2"
HASHES = {
    "plan.json.gz": "505a895dc032ae1ff0fa91caf7b576b790faa91551ba07dd65daa70b161d52f0",
    "block-01.json.gz": "b94a38181edf5eda968c48991819b916b5ed61e21b24ab298543e005a93eb454",
    "block-02.json.gz": "b970935f617b216d4a0ca94620697d90eee7a9069cad8eb29e08189f13df19bd",
    "block-03.json.gz": "61cc9cc6a390c0ead49277e5cbcf233487722c4a9723dfbb7bf1a0906f9d8128",
    "block-04.json.gz": "77a2207e22fbc66a930d333e9a659e260cf55c14c89645787bb5b0b5bb36acd7",
    "block-05.json.gz": "c1bd4b2966737a7a7e1b6c9806894569ef3782b574d75c498493a33ed9d08402",
    "block-06.json.gz": "4fe8a35ee2e6a6ab71f78fa7395a11951db5b88c85d2aa01ebb85cf81dfe0047",
    "block-07.json.gz": "190f916532f3f6c27d8ed8b6f4c51c55a9d7eca2dba948c8f1b216bcfdf55056",
    "block-08.json.gz": "3b10100e978a0f128eeaef37720b05783a33cc480ab3c89e5d1f5228e5cb027b",
    "block-09.json.gz": "f3011f8bfd8a639b921fa551c2646aac8ba8ccef1fc4be2f830f12c909bdcb2c",
    "block-10.json.gz": "de674afb3cf2e633de84f2a3a4bb7bf8c667af5d65e76049a3b1309586d83d1e",
    "summary.json.gz": "f3ee175272601229a1b57dbbeeab9ce8d95723a96d941b656570126ecfa7695f",
}


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_screen
    return http3_delivery_screen


def test_decision_from_all_saved_pairs(study):
    for file, digest in HASHES.items():
        assert hashlib.sha256((RESULTS / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(RESULTS / "plan.json.gz")
    assert plan["environment"]["source"] == "754f268ef77241c6da7d87142b1fe8915b84f4d4"
    assert study.ref.digest(plan) == PIN
    summary = study.replay(RESULTS)
    assert summary == study.ref.load(RESULTS / "summary.json.gz")
    assert summary["successes"] == summary["expected"] == 76800 and summary["primes"] == 1200
    assert summary["complete"] and summary["release"] == "BLOCKED" and summary["go_default"] is False
    vs = summary["comparisons"]
    static = [v for k, v in vs["both/stock"].items() if "small_json" not in k]
    assert len(static) == 4 and sum(row["throughput"]["lower"] > 1 for row in static) == 3
    assert all(row["cpu"]["upper"] < 1 for row in static)
    assert all(row["cpu"]["lower"] > 1.10 for row in vs["both/nginx"].values())
    assert all(row["cpu"]["lower"] <= 1 <= row["cpu"]["upper"] for row in vs["both/lease"].values())


def test_no_credit_for_modified_measurements(study):
    plan = study.ref.load(RESULTS / "plan.json.gz")
    block = study.ref.load(RESULTS / "block-01.json.gz")
    for field, wrong in [("p99_ns", 5), ("p95_ns", 5), ("http", "HTTP/3.0"), ("reused", 9),
                         ("expected_sha256", "0" * 64), ("latency_ns", [1]), ("cpu", {})]:
        changed = copy.deepcopy(block)
        changed["arms"][0]["cells"][0][field] = wrong
        with pytest.raises((ValueError, KeyError)):
            study.observation(changed, plan["schedule"][0], plan)
    wrong = copy.deepcopy(plan)
    wrong["builds"]["both"]["tags"].append(study.lab.PROFILE)
    with pytest.raises(ValueError):
        study.check_plan(wrong)
