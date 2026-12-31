"""Digest pins, independent replay and invalidation of the sealed H3 evidence."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "benchmarks/results/http3-static-delivery/worker-confirm-probe"
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/worker-confirm-timing"
PROBE_PINS = (
    ("plan.json.gz", "1d768a83305d98db3c7bb775dd81c8ba02535b4511c7601b264a4788f2bb6068"),
    ("block-01.json.gz", "448d5d31858361905a5b94a597940b1b042517691260e234ff79e14153489959"),
)
PINS = (
    ("plan.json.gz", "fa31def410cee2a0bc03527ceda53a7d5780689bf83ca7bb216e78dc1e1f8fee"),
    ("block-01.json.gz", "e3f674798f876a85f01ead2e79445c03c9f13386c693aaacbe167c7d6b2fbb24"),
    ("block-02.json.gz", "fedad9eb15617ad861d1c928b2eceb645665471710932462f976c8bb12b43da2"),
    ("block-03.json.gz", "143e21511c8cb1c5934a0fb27e94f375de91d49955433daf54cd63123516f0c2"),
    ("block-04.json.gz", "b7e9ab459430de4fb6271e4b8f69cfb54f134cb53478006f65ed261b33c1ce81"),
    ("block-05.json.gz", "b46a83325d96c59816aa3bd9e35a13115a5d4c4a9e1a7b2199797aadc3529dac"),
    ("block-06.json.gz", "a098ed7ff191c1793a87b85865903acbaa35f719f079e08d0941f84e93df9fe1"),
    ("block-07.json.gz", "7ccca4149118428800cb7bb67fa4b36a97b13f26112d963e8aaa4254a98d7035"),
    ("block-08.json.gz", "0965830175826fcde21c6f10e6a55c06b5ebe7aa43f7f6decd168dcc9a085a0b"),
    ("block-09.json.gz", "846751f69d251654c7fcf617f752307e0f54a0914a5c20c0d0a605482762863e"),
    ("block-10.json.gz", "7d1a60977a74fbf93da7265f55e2634f708b9d1345f6c8e52f44d8a5371e096c"),
    ("block-11.json.gz", "908ae9524368edbdc9cc3655727da8bbfd4c6506b2fa06940f8091dd2cee0152"),
    ("block-12.json.gz", "81275790295319619687a58d5fadcb1e96e2743b501979a2a908597c7b5f21eb"),
    ("block-13.json.gz", "d9bdb4c66998dfedc5d90d498cedcee923e6bf1b491fe3ce0441c8ecdb64242f"),
    ("block-14.json.gz", "99d2c7f3bf8d1c875f8a9c19a62c69d0f05def184cd12e37cfb6c917fd7266d9"),
    ("block-15.json.gz", "9ef6154316130eec74f6607c0a47abc1304a992f4bc12d52b0a199b7fb750893"),
    ("block-16.json.gz", "6ac622fedfabf99a1841b690b54303ecfe08d359ce1dd358d2611af4a953e9f4"),
    ("block-17.json.gz", "c5f90f0890c5b0efe90e362c2d39681f66b149e6a44e6a9c456c74baa0ca1209"),
    ("block-18.json.gz", "3039ca2038c48eb75ab96ac3bd52be52c080efc82bf1ec7cd3831c50f2dc02a6"),
    ("block-19.json.gz", "e877277a633be51eb7bac04f3ec7cf3472a9488edd8b825882a88c170f47655b"),
    ("block-20.json.gz", "4c8682f22258df1e2ea820cb9134f1be64f6fadde9738238a116d20a35f4bb2b"),
    ("summary.json.gz", "9c547ec4a1dfb756a05c3b06e5ee46c1a7583e0d943f919e19671742012609f0"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_replay
    return http3_delivery_replay


def test_exact_evidence_and_cpu_on_both_processes(study):
    for folder, pins in ((PROBE, PROBE_PINS), (TRIAL, PINS)):
        for file, digest in pins:
            assert hashlib.sha256((folder / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(TRIAL / "plan.json.gz")
    assert plan["inputs"]["source"] == "0079c1d3362c285986a0f8975f7c60724615f6d8"
    assert plan["inputs"]["builds"]["worker"] == plan["inputs"]["builds"]["identity"]
    assert plan["probe"]["block"] == study.ref.digest(study.ref.load(PROBE / "block-01.json.gz"))
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL, PROBE) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 163840 and saved["primes"] == 640
    assert saved["probe"] == {"successes": 512, "primes": 32}
    assert len(saved["comparisons"]) == len(study.WORKER_PAIRS) == 6


def test_no_credit_for_changed_http_tls_lease_delivery_cpu_or_release(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for field, bad in (("http", "HTTP/2.0"), ("alpn", "h2"), ("tls", {}), ("reused", 0),
                       ("issued", 1023), ("expected_sha256", "c" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
        changed = copy.deepcopy(block)
        next(a for a in changed["arms"] if a["name"] == "worker")["cells"][0][field] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    changed["arms"][0]["cells"][1]["cpu"]["processes"]["engine"]["cpu_ns"] += 100_000_000
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    next(a for a in changed["arms"] if a["name"] == "worker")["counters"]["private_reads"]["hits"] -= 1
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    next(a for a in changed["arms"] if a["name"] == "worker")["workers"]["failed"] += 1
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    for field, bad in (("go_default", True), ("release", "PASS"), ("mode", "probe")):
        with pytest.raises(ValueError):
            study.check_plan(dict(plan, **{field: bad}))
