"""Recheck warm and cold probes and conventional trials against the pinned source."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/worker-mac-confirm"
PINS = (
    ("plan.json.gz", "befef63308590a837016e506e66590e647bf9e5659cf05b93d1f57240ab5e532"),
    ("block-01.json.gz", "0bbf464139241857ec8fed99f48a9bd513bb095b0fda940372cfef90eeb2d5ed"),
    ("block-02.json.gz", "7012be47ff852e36460e0f1dad7d9fe7d9035f4c1a92774da75579337743e016"),
    ("block-03.json.gz", "0cdfc9c73320082ceb5db2c70d99ce11d1fe165f15e29483c30f957daf9b70a3"),
    ("block-04.json.gz", "c8c59fec99e2304c3d6cffdef284704a3de0552eddb0de3fc6ed7cf8ea156cad"),
    ("block-05.json.gz", "de91d7019cd0cbe761bdd0bcd7182e0601884c1f7ad258d1a694fd08c1c870d1"),
    ("block-06.json.gz", "c9089001e0f7e0c748f887b5d9da07a1cff6ba5cbda7d3c53ded2292004464e4"),
    ("block-07.json.gz", "39a8550997bcd111213d4afa364e78048850923b2fa9a821b0c69341321f70f4"),
    ("block-08.json.gz", "5c9dc74451542b1428269a43884ff22508b0c146dd92f0b4636309f1af6045a1"),
    ("block-09.json.gz", "6a0e6b68480159fea5e4684b21f40d9bdb95938b5eddc10affaa621efac9a747"),
    ("block-10.json.gz", "bcec888c6d65847d43494c30f192a119bb2c731e0ecbef37da6e2c955f9cc026"),
    ("block-11.json.gz", "d8c15986fbfa4eda672e2b30f2f2a08d355f6ac7abea1da111218e8b2f45e7bb"),
    ("block-12.json.gz", "46b503acae93943d92c1a2e2a0dfddf7aa1a60ef89c1984ac70ac3b35457a445"),
    ("block-13.json.gz", "754e3d3fec8e620e7b7dcc9d4d6b70216b34abbeb828679a78183e85c884349d"),
    ("block-14.json.gz", "94068c657331ea30b46a2d043ab8b308a1e360923b7e94e70f41a2bd85fb4565"),
    ("block-15.json.gz", "5bdee609437cf9d47e580c416c9aa0001d53f0e9cb37a408a62d90249f46ed6a"),
    ("block-16.json.gz", "770468350103f6ca41601501b9e29fb8f23846591d8f388904a695c51c99abc3"),
    ("block-17.json.gz", "6198f01545f254a08e28ccce2c5495530ff7c96bc6ad1f923abd9e35e23d078d"),
    ("block-18.json.gz", "7fd87aaccdedf160c68a85bf6b3ffae630d913feae08fcbd5f4a7770f9d3d149"),
    ("block-19.json.gz", "36ff7820a9b98dee2d8f7dbf291d0bb45d2b6e0553f92fd1ae330451943ccddb"),
    ("block-20.json.gz", "5fa0c49dcbaea8d76b189ab8fedcab2af0ee07fc3c0df2c6017ca31ee7c2be7f"),
    ("summary.json.gz", "2424408e6ad65bf8e123883aafbe67c080777d956c0e44b59cb34da479d4bfab"),
    ("probe-warm.json.gz", "ddb5c42290b0c7435792f4c088d4f6673e0de1345eeb602a2dbced2507908349"),
    ("probe-fresh.json.gz", "abcf98101cfa93652bab4a466167d05ed83495b6b6ca0b50c1c96b95afe21fbd"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_worker_confirmation
    return run_http3_worker_confirmation


def test_mac_confirmation_replay(study):
    assert {p.name for p in TRIAL.glob("*.json.gz")} == {n for n, _ in PINS}
    for file, digest in PINS:
        assert hashlib.sha256((TRIAL / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(TRIAL / "plan.json.gz")
    assert plan["environment"]["source"] == "0079c1d3362c285986a0f8975f7c60724615f6d8"
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 491520 and saved["primes"] == 1920
    assert saved["probe"] == {"successes": 1536, "primes": 96}
    assert len(saved["comparisons"]) == 6
    for comparison in saved["comparisons"].values():
        assert len(comparison) == 6
        for cell in comparison.values():
            for field in ("throughput", "cpu", "first_p99", "p99"):
                assert len(cell[field]["ratios"]) == 20


def test_mac_confirmation_reject_changed_delivery(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for field, bad in (("http", "HTTP/3.0"), ("alpn", "h3"), ("tls", {}), ("reused", 0),
                       ("issued", 1023), ("expected_sha256", "d" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
        changed = copy.deepcopy(block)
        next(a for a in changed["arms"] if a["name"] == "worker")["cells"][0][field] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    for key in ("completed", "fallback", "active"):
        changed = copy.deepcopy(block)
        next(a for a in changed["arms"] if a["name"] == "worker")["workers"][key] += 1
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    changed["arms"][0]["cells"][0]["cpu"]["processes"]["edge"]["user_ticks"] += 10000000
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    probe = study.ref.load(TRIAL / "probe-warm.json.gz")
    for key in ("writes", "verified_hybrid", "request_writes", "static_confirmed", "read_bytes"):
        changed = copy.deepcopy(probe)
        next(a for a in changed["arms"] if a["name"] == "worker")["counters"]["delivery"][key] = 0
        with pytest.raises(ValueError):
            study.observation(changed, plan["probes"][0], plan)
    for field, bad in (("tls", "compatibility"), ("loss", 1), ("go_default", True)):
        changed = copy.deepcopy(plan)
        changed["environment"][field] = bad
        with pytest.raises(ValueError):
            study.check_plan(changed)
