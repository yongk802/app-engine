"""Recheck scheduler parallelism and timing against the pinned source."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/mac-scheduling"
PINS = (
    ("plan.json.gz", "b26c04a972780d202d0c921738aaea0ad8aef2a99b8e4816ac13c20e925a8dad"),
    ("block-01.json.gz", "a05068387a79af30a5b01e25678709dbba403f948ab8d9f5d41113a428f741c0"),
    ("block-02.json.gz", "1b985c6b7330037dd4812e21ea6e821af401cc60160194b2eb98d18c637cb185"),
    ("block-03.json.gz", "d0de9506d3ee3d9537bd5b184f4d2e57f213b7880f317f5302a9762ddd7e3041"),
    ("block-04.json.gz", "be2d3a8ccb25def48df872e8e26101a8ad26d21031c141dc88814a05212876fa"),
    ("block-05.json.gz", "e13fa265c134f208f04a380458cce57f3b620532a642faad39dcd8722baed111"),
    ("block-06.json.gz", "7bea0d23902db860584e44bdc411b6ea3f761dd58bb472670350e29f435d1041"),
    ("block-07.json.gz", "f5a084cd052cae0a4fdcafd520fdd586378faa540f7c587bee1725bebd95d339"),
    ("block-08.json.gz", "79b4db16a93690217b6787b52bbd4f8ff09384d5c28ab93c84aaf367a43da46b"),
    ("block-09.json.gz", "51fe1efae8f59441d346a41fe02b7ba8d1cddc91575d045d192bcab4ee359ace"),
    ("block-10.json.gz", "566a2a36ae026d0e26413beef690f3fa32f417c80bc8d632fd2dadc8b36d8d0e"),
    ("block-11.json.gz", "f1c16b2133a9e73fa854b49d41bd0c3ad3b0e70e849e2717e01f4b0f5e028b0f"),
    ("block-12.json.gz", "f9f37c85e14d0c197f23d9458908dcff893b68558a1385df31ffe2ad83ff6f6b"),
    ("summary.json.gz", "05bae6049b7da330109cb9fb2261aa3760eef7a042828bd4e864c3f6a793bbe4"),
    ("probe-warm.json.gz", "712bcb53530a41cf945bed1d24f6808acce15f403974701a86e71b1204f90477"),
    ("probe-fresh.json.gz", "0cb404efdef9bb58a2ca405b5dec39f65d5751698002b5a2000ee7e50b18b932"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_delivery_scheduling
    return run_http3_delivery_scheduling


def test_scheduling_replay(study):
    assert {p.name for p in TRIAL.glob("*.json.gz")} == {n for n, _ in PINS}
    for file, digest in PINS:
        assert hashlib.sha256((TRIAL / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(TRIAL / "plan.json.gz")
    assert plan["environment"]["source"] == "abab55b4cb7d450d8b07ded32ea19e393e29ef24"
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 147456 and saved["primes"] == 1728
    assert saved["probe"] == {"successes": 2304, "primes": 144}
    assert len(saved["comparisons"]) == 3
    for comparison in saved["comparisons"].values():
        assert len(comparison) == 12
        for cell in comparison.values():
            for field in ("throughput", "cpu", "first_p95", "p95"):
                assert len(cell[field]["ratios"]) == 12


def test_scheduling_rejects_mismatched_policy_or_missing_work(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for group, key, bad in (
            ("parallelism", "final", 4), ("parallelism", "automatic", 2), ("parallelism", "selected", 1),
            ("workers", "completed", 1), ("workers", "fallback", 1), ("workers", "active", 1),
            ("counters", "max_request_streams_per_connection", 17), ("counters", "response_copy_chunk_bytes", 65536)):
        changed = copy.deepcopy(block)
        changed["arms"][0][group][key] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    for field, bad in (("alpn", "h2"), ("tls", {}), ("reused", 0), ("issued", 255), ("successes", 255),
                       ("expected_sha256", "d" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
        changed = copy.deepcopy(block)
        next(c for c in changed["arms"][0]["cells"] if c["protocol"] == "h3" and c["mode"] == "warm")[field] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    for key in ("late_empty_fresh", "late_identity_fresh", "hits", "dials", "identity_hits", "remaining_sockets"):
        changed = copy.deepcopy(block)
        lease = changed["arms"][0]["counters"]["private_reads"]
        lease[key] = lease.get(key, 0) + 1
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    changed["arms"][0]["cells"][0]["cpu"]["processes"]["edge"]["user_ticks"] += 10000000
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    for key, value in (("advertise", True), ("udp", False), ("release", "PASS")):
        with pytest.raises(ValueError):
            study.check_plan(plan | {key: value})
    changed = copy.deepcopy(plan)
    changed["builds"]["four"]["option"] = "auto"
    with pytest.raises(ValueError):
        study.check_plan(changed)
