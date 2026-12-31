"""Pin every identity-study block and independently verify successful wire delivery."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "benchmarks/results/http3-static-delivery/identity-strict-probe"
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/identity-strict-timing"
PROBE_PINS = (
    ("plan.json.gz", "9c066c41742194de5adf1c3f8ab5877b81c46ad9118a896f0fa04e3ae7af2f62"),
    ("block-01.json.gz", "9f47c4ed0ed473051ca593980d488c31c0d5b99e9e77757e19e3af1f9523d02c"),
)
PINS = (
    ("plan.json.gz", "31d139c6a128d1d7e28eb3c7fbd2ad19db4b7070998c0aa101bf026f74593c67"),
    ("block-01.json.gz", "3fcaa7230398e5de9eaede57c47f422605c1fc3b9ac6b416dff9453fa4859951"),
    ("block-02.json.gz", "4eb6fbaa591e9a4730f2f98a93516a079e26f45e68f7a74872b0bce4518987dd"),
    ("block-03.json.gz", "2efb4c4b88d22ac8baa341e71ced4d1d5f2490fdf0ee691ebb0a03999f4a3676"),
    ("block-04.json.gz", "e9de4d146845fea2a42583875270eb676458bffcaa5e1eb820604a957bbb22ff"),
    ("block-05.json.gz", "e2c8e00c8ae6d9a38eb7cded717cdefed3eef031a28cbe5f4ea76f5229a576af"),
    ("block-06.json.gz", "06864816a7279fd430aa7dd1c40f66c5f53da605c68a3ce37060f9b09be986a5"),
    ("block-07.json.gz", "34e9da190554d2f5fb2211073340fcc7425da3f0844036e0d535fadbc6697386"),
    ("block-08.json.gz", "3054fc02808a4d85be9de83dc0a9ae5139f03127daf784ac34cc1eb9cca6eb1c"),
    ("block-09.json.gz", "f7f00f213aa7ce35d1c661bc057c83787f37a7fca711e20a8d6a56f526b4fce1"),
    ("block-10.json.gz", "2847919b6b9be9982fd825c089996c94bc50df0e48e1d33414bf92306365fcb7"),
    ("block-11.json.gz", "5d13e99c31d2beb315cda118433c73f175ebc98893b0935dea9b55cbfaf82c04"),
    ("block-12.json.gz", "f0d309a71bb35bd5fc735853c4c615b8d9988fb7b97c18bed201a8cef59f9854"),
    ("block-13.json.gz", "a657b7f6e0ca4d94dafd76dbf8248ee6edc0004112b0b11824c6bc799b1f045f"),
    ("block-14.json.gz", "50653082fc39c39deff1fd0d4d74edd082303b3a6d42c509e0c61f895fa6dd93"),
    ("block-15.json.gz", "8b06dbb7b89b02709e414196609f47d43ca14436563296b43fdc1bdff4896549"),
    ("block-16.json.gz", "4ea9b9ebc983db2c5c3c358c8dc08d9e26308a3ba8c1443110220939351e4225"),
    ("block-17.json.gz", "3333daaa83878d61602ca35c42b9dd3cc9cea1f28bde204c5484e0a472212b8d"),
    ("block-18.json.gz", "75e8c4c871ed0150357817520638fe78659d79570d109491a10119c3b9751780"),
    ("block-19.json.gz", "feabd374e77129e345a6fffd2c07e72ff36e41457f99f1bd761f037eabcb2dc8"),
    ("block-20.json.gz", "8bf54383c0b31bd2b20d69d9c7160e79f0da6e9912af618449a2796a7276a4d7"),
    ("summary.json.gz", "50aad6450edb92b2c61dfb2f3611005fc0b996ffe391850f4d7b1b0fcc7135c9"),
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
    assert plan["inputs"]["source"] == "0079c1d3362c285986a0f8975f7c60724615f6d8"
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
