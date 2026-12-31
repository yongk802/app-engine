"""Pin every identity-study block and independently verify successful wire delivery."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "benchmarks/results/http3-static-delivery/identity-probe"
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/identity-timing"
PROBE_PINS = (
    ("plan.json.gz", "913d1670869b7d685c6710be0665771d6234aecffbd0ab3af99b1b7bf9f0267a"),
    ("block-01.json.gz", "5f619f3f46e6f238cf75d95040bfc322cea062bddfb3492ad0be8fea09bc024a"),
)
PINS = (
    ("plan.json.gz", "0c95eb811fa8b0b257827d753a85a417a9f0773053cccbdd4500b534288da626"),
    ("block-01.json.gz", "05a535cb24822672ef882853627ff6ab50e27cc325a67a563f7cbdf475fb1194"),
    ("block-02.json.gz", "d9a74424a8511139f2afb4f414ba12a241cc2ffea0bfc88c6ff7d17ed39aa37f"),
    ("block-03.json.gz", "c868d75f03d6c21f39e4915398cc3a189a4d1a8479214395f87e9afe2ac4ca3f"),
    ("block-04.json.gz", "b71ad2ff43d964aaaa33f6445bc26996acfce3c31d839a7e13f38c75e1be8458"),
    ("block-05.json.gz", "82a96f05d136b219840b76c2964f8b768198e05d320c18d73fa38bdedbb42a33"),
    ("block-06.json.gz", "ed77b9894216a5bd3b40186f492985dda5999e0d0c43e866c09f3a3fde252b81"),
    ("block-07.json.gz", "1cc5eedc78dc56faf5d68db0e646e58763f3531c7ab4ce8704a82a31ff061603"),
    ("block-08.json.gz", "48f855db4d8914375a048343297fe26fe0efadb37ed1908778b9a2eabcb057ae"),
    ("block-09.json.gz", "5109baee5a677967f988e538129d98f6b9318673d5282b5f3baeeee01636794f"),
    ("block-10.json.gz", "5a0aa73a0a4c54dc45cab7997e71359650a7393daa786ae45e08a8daae046ad2"),
    ("block-11.json.gz", "598fd6ab9aa57bd8d7506e8967b8191597b327603f55141faec8095bdd989f5c"),
    ("block-12.json.gz", "c3b56b2e6ab96648310c9ab57adfe4a26b20cc637023123d6396db415bd5d27b"),
    ("block-13.json.gz", "8ba93e0c6614517cbfa560bce180e0bb276a4819a81c8b04d0b03560113e61f5"),
    ("block-14.json.gz", "5154e8eea4653630014bd8d0117756cb751cdd87c4b2f1231eaa9b577d595093"),
    ("block-15.json.gz", "52faac4a5ad3283e2cdc05cff36733c45483959f8756c6f08212abb7b88c4568"),
    ("block-16.json.gz", "8328cd56715b426518c200fa513c57249b4746d8422a6130a242acbf4b04dbfd"),
    ("block-17.json.gz", "4ef2f4956ccaee8b91365718a984185a2400d73a2049676858b2fa30bf1059b0"),
    ("block-18.json.gz", "ef5efb4df7b367451a01630da5ca031d688a9292c4116a95eb18eb881c711699"),
    ("block-19.json.gz", "057072307a36ac3e1869d58706625c5621a422626d3231842f9c9b8d34f480c2"),
    ("block-20.json.gz", "e678ccce3ff7ab9e687a2bb569ac1d8286a02cbff0910fc1dc392c690b341946"),
    ("summary.json.gz", "f82fbcc0c127f3a0e1ea364b031047b9808b09646f3a62cf262746f2159ef6ac"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_replay
    return http3_delivery_replay


def test_identity_capture_is_complete(study):
    for folder, pins in ((PROBE, PROBE_PINS), (TRIAL, PINS)):
        for file, digest in pins:
            assert hashlib.sha256((folder / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(TRIAL / "plan.json.gz")
    assert plan["inputs"]["source"] == "ca6dbdfcb174356c63988133b97b159ec7f06d3a"
    assert plan["probe"]["block"] == study.ref.digest(study.ref.load(PROBE / "block-01.json.gz"))
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL, PROBE) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 163840 and saved["primes"] == 320
    assert saved["probe"] == {"successes": 256, "primes": 16}
    assert len(saved["comparisons"]) == len(study.IDENTITY_PAIRS) == 6
    assert all(len(cell["p99"]["ratios"]) == 20 for pair in saved["comparisons"].values() for cell in pair.values())


def test_identity_reject_impossible_measurements(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for field, bad in (("http", "HTTP/2.0"), ("alpn", "h2"), ("tls", {}), ("reused", 0),
                       ("issued", 1023), ("expected_sha256", "c" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
        changed = copy.deepcopy(block)
        row = next(a for a in changed["arms"] if a["name"] == "identity" and a["mode"] == "warm")
        row["cells"][0][field] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    for key in ("hits", "identity_dials", "late_identity_fresh", "remaining_sockets"):
        changed = copy.deepcopy(block)
        next(a for a in changed["arms"] if a["name"] == "identity")["counters"]["private_reads"][key] += 1
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    changed = copy.deepcopy(plan)
    changed["inputs"]["builds"]["identity"]["tags"].pop()
    with pytest.raises(ValueError):
        study.check_plan(changed)
