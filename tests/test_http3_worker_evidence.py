"""Digest pins, independent replay and invalidation of the sealed H3 evidence."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "benchmarks/results/http3-static-delivery/worker-probe-3"
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/worker-timing-3"
PROBE_PINS = (
    ("plan.json.gz", "a0cd1af1c0a756d39f2c8bc1cc7f32a03ae1b0815f58efdc6fea31742e96af76"),
    ("block-01.json.gz", "1174b0da3dc54dfc8a0a81cb3904debe8a99ca1f1547a7c31253858c65d5a45e"),
)
PINS = (
    ("plan.json.gz", "103490cea977661369f28173fc32dcd187f28af42cb5081fc26b32c800b5a6c0"),
    ("block-01.json.gz", "b880dfd95ab3188b0597c547e5d51c59f6f4a13771316216afcd0553a5013d13"),
    ("block-02.json.gz", "b3d63f8911281a03bed6f8311ad281034735dd407aa11a45928cc4be55c9a584"),
    ("block-03.json.gz", "eaa61b0f6cf91f215f26148ec4613376c3e45441ad6510f2de10b4440422467f"),
    ("block-04.json.gz", "02d6da79e7345293c327cb4dcf47f6263facab2c81603bb03b32f448f02b1168"),
    ("block-05.json.gz", "7ba93d56a45203f0b7da36ef8b6f719afab616f46e8cdbcec4c2c134fdb3dc77"),
    ("block-06.json.gz", "ccc433b26d8b499ce7d8fa2e4af34cdfa9a23ec1a05dde05aa65a9fcaf3c8abe"),
    ("block-07.json.gz", "834332dac03cb1efc3433e37d0007f5a64b33adddd0cdc4b18609360f338a39e"),
    ("block-08.json.gz", "4487bbabefc3e1ecfc0a9358c822846409009e3bd77c9f1f4b810f0ead9655a0"),
    ("block-09.json.gz", "7b5075298bf526a8874fe4a7e784639c63970b99d274ea9d3b2c80bd153fab6a"),
    ("block-10.json.gz", "c27519dee6fe96892f1a7c333fe193d6e703538e8efc1724fc91b1f12a670e17"),
    ("block-11.json.gz", "bf2bb28b3e8fc64c49e09003028f3eb0f1abc40e6dc7bcc18128f66792f5ef98"),
    ("block-12.json.gz", "405597d2b51cbeb43265c61b020075b9accd70da7c4594b7164dd23d26139e17"),
    ("summary.json.gz", "5820746c14eb29e464351f516f391a68b457dac16cb2e5f07e4606a9a62e3e63"),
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
    assert plan["inputs"]["source"] == "c6f12a984b3ad8c9b46425a3fabe1e01899e4853"
    assert plan["inputs"]["builds"]["worker"] == plan["inputs"]["builds"]["identity"]
    assert plan["probe"]["block"] == study.ref.digest(study.ref.load(PROBE / "block-01.json.gz"))
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL, PROBE) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 24576 and saved["primes"] == 384
    assert saved["probe"] == {"successes": 512, "primes": 32}
    assert len(saved["comparisons"]) == len(study.WORKER_PAIRS) == 6


def test_no_credit_for_changed_http_tls_lease_delivery_cpu_or_release(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for field, bad in (("http", "HTTP/2.0"), ("alpn", "h2"), ("tls", {}), ("reused", 0),
                       ("issued", 255), ("expected_sha256", "c" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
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
