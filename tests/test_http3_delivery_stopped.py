"""Retain the failed run. Only explicit fresh dispatch evidence can reconcile the missing decision."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks/results/http3-static-delivery"
PROBE = DATA / "linux-probe-1"
FIRST = DATA / "linux-attempt-1"
PROBE_PINS = (
    ("plan.json.gz", "1a44a628652065f22da7aad12938c43cd0551f3044635c30667d7884c7503ae9"),
    ("block-01.json.gz", "ba3224eac6648fd6c52668952991313d085ccbf2369acb460b504663e8a0178b"),
)
PINS = (
    ("plan.json.gz", "5d521509d82d6061747b964535a2607cd56951b8f646fb3e980e69e7dd54399b"),
    ("block-01.json.gz", "5c9aa7f218913f2b371f883b3469eaf479071a62bc219897003e8381182ac298"),
    ("block-02.json.gz", "611ed26ceddc10602c45176f6c9ccd69f319b2ab93f05fdc354c667a26b311a7"),
    ("block-03.json.gz", "8e7b0a46c6b3c17816a3624c65b55531ccd0e409c56314b3477a2bc2cbdf7299"),
    ("block-04.json.gz", "f072065b7173dc965e026d494af479a03436ed358ba5d9ba2716f2219c6694fd"),
    ("block-05.json.gz", "7d3f41df8f0d959d221c18da7ffa8283b642e5f5193cdacca371c19eb3fa76dd"),
    ("block-06.json.gz", "3c12f040de9d98b0ee4f00b9aac3a8ed298ce9cb8e91751b578e1fae52621a74"),
    ("block-07.json.gz", "ed5b5121ee348e5ae0fef4abd66727359fd197a3557ae8ead3506f9801ed60e7"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_replay
    return http3_delivery_replay


def test_first_run_stops_at_seventh_block(study):
    for folder, pins in ((PROBE, PROBE_PINS), (FIRST, PINS)):
        for file, digest in pins:
            assert hashlib.sha256((folder / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(FIRST / "plan.json.gz")
    assert plan["inputs"]["source"] == "f546ea6a67aa81ac9ce1c507b6d5792e7bbf79c8"
    assert study.runner.prerequisite(PROBE, plan["probe"]["block"], plan["inputs"]) == plan["probe"]
    for i in range(1, 7):
        row = study.observation(study.ref.load(FIRST / f"block-{i:02d}.json.gz"), plan["schedule"][i-1], plan)
        assert not row["errors"] and row["successes"] == 4608 and row["primed"] == 72
    failed = study.ref.load(FIRST / "block-07.json.gz")
    assert failed["end"]["stage"] == "accounting" and failed["end"]["status"] == "FAIL"
    assert failed["cleanup"] == {"app": "absent"}
    with pytest.raises(ValueError):
        study.observation(failed, plan["schedule"][6], plan)
    with pytest.raises(ValueError):
        study.replay(FIRST, PROBE)


def test_unrecorded_dispatch_never_inferred(study):
    row = study.ref.load(FIRST / "block-07.json.gz")["end"]["row"]
    assert row["released"] and row["name"] == "both" and sum(c["successes"] for c in row["cells"]) == 768
    reads = row["counters"]["private_reads"]
    assert reads["dials"] == 9 and reads["hits"] == 510
    with pytest.raises(ValueError):
        study.study.accounting(row, False)
    simulated = copy.deepcopy(row)
    counts = simulated["counters"]
    for n in [0, 2, -1, True]:
        counts["private_reads"]["late_empty_fresh"] = n
        with pytest.raises(ValueError):
            study.study.accounting(simulated, False)
    counts["private_reads"]["late_empty_fresh"] = 1
    assert study.study.accounting(simulated, False)
    packed = study.ref.packed(counts)
    verify = study.counts.verified_counters
    assert verify(packed, False, "both", allow_late=True) == counts
    for probe, allow in ((False, False), (True, True)):
        with pytest.raises((ValueError, KeyError)):
            verify(packed, probe, "both", allow_late=allow)
