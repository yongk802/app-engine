"""Replay the six registered pairs. Thread CPU is a component measurement."""
import hashlib
import json
from pathlib import Path
from statistics import median

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
REVISIONS = {
    "original": "51e8098ba8c7406e61a0f3d462f2a2aa9a0e5907",
    "candidate": "1e80dd215b7ee9a5525802741b0464bb15c9bcc9",
}


def read(name, digest):
    path = RESULTS / f"{name}.json"
    assert not path.is_symlink()
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    return json.loads(raw)


def check_trial(record, arm, pair, pins):
    assert record["schema"] == "app-engine.request-cost.v1" and record["status"] == "MEASURED"
    assert record["release"] == "BLOCKED" and record["go_default"] is False
    assert (record["pair"], record["cycles"], record["chunks"], record["chunk_bytes"]) == (pair, 20, 64, 16384)
    lanes = ["plain", "limited"]
    assert record["order"] == ["accounts", *(lanes if pair % 2 else reversed(lanes))]
    source = record["source_inputs"]
    assert source["source"] == REVISIONS[arm] and source["python"] == "3.15.2" and source["starlette"] == "1.10.0"
    assert source == pins.setdefault(arm, source)
    assert record["calls_per_cycle"] == {
        "player_session": 102, "json_decode": 102,
        "account_refresh": 204 if arm == "original" else 102,
        "length_check": 128 if arm == "original" else 2,
    }
    for phase in ("cold", "warm"):
        for lane in record["order"]:
            row = record[phase][lane]
            count = 2 if phase == "cold" else (2040 if lane == "accounts" else 40)
            assert row["operations"] == count and row["cpu_ns"] > 0 and row["elapsed_ns"] > 0
            assert row["cpu_ns_per_op"] == row["cpu_ns"] // count


def costs(record, phase):
    times = {key: val["cpu_ns"] / val["operations"] for key, val in record[phase].items()}
    return times["accounts"], times["limited"] - times["plain"]


def test_paired_costs_and_calibration():
    calibration = read("request-calibration-51e8098", "154cd21327c98c5f5e6909eeda7551e3f8b3f39bd1c9796d304eb805622446e8")
    pairs = read("request-pairs-1e80dd2", "0e17afde971bd39a52a7703802dc050ff49fd4827c99816fe48b7421df05c7e9")
    assert pairs["schema"] == "app-engine.request-pairs.v1" and pairs["release"] == "BLOCKED"
    assert pairs["go_default"] is False and len(pairs["cases"]) == 12
    pins, savings = {}, []
    check_trial(calibration, "original", 1, pins)
    for pair in range(1, 7):
        index = 2 * (pair - 1)
        trials = pairs["cases"][index:index + 2]
        order = ["original", "candidate"]
        assert [item["arm"] for item in trials] == (order if pair % 2 else order[::-1])
        by_arm = {}
        for item in trials:
            arm, trial = item["arm"], item["raw"]
            raw = (json.dumps(trial, sort_keys=True) + "\n").encode()
            assert hashlib.sha256(raw).hexdigest() == item["sha256"]
            assert trial != calibration
            check_trial(trial, arm, pair, pins)
            by_arm[arm] = trial
        for phase in ("warm", "cold"):
            a, b = [costs(by_arm[arm], phase) for arm in order]
            lookup, upload = [x - y for x, y in zip(a, b)]
            assert lookup > 0 and upload > 0
            if phase == "warm":
                savings.append((lookup, upload, 102 * lookup + 2 * upload))
    original, candidate = [pins[arm] for arm in order]
    assert original["fixture_sha256"] == candidate["fixture_sha256"]
    assert original["sha256"].keys() == candidate["sha256"].keys()
    changed = {key for key, value in original["sha256"].items() if candidate["sha256"][key] != value}
    assert changed == {"app_engine/account_lock.py", "app_engine/public_origin.py", "app_engine/request_limits.py"}
    assert [round(median(column), 2) for column in zip(*savings)] == [9481.62, 44759.89, 1051902.10]


def test_candidate_compatibility_receipt():
    data = read("request-tests-5b29575", "c81c54653ed302fb480f349503714e82355fc5c584d18093bc139156cbb06567")
    assert data["source"] == "5b295753d332e2c08a6c5b873aecb13cfb12f632" and data["unchanged_source"]
    assert data["python"] == "3.15.2" and data["result"].startswith("172 passed, 1 warning")
