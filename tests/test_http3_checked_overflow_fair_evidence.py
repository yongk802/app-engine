"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-fair"
SOURCE = "f79c0f1de8f13d52d922a2658b324b748de47667"
PINS = [
    ("plan.json.gz", "b58366d8e308564cd86abc996d86027423ff15fbfcf99cdb1ec8756edc1900e1"),
    ("block-01.json.gz", "52af92171ec46e1dea521dd9ff1440bbced6e4f93bbf2ba788b639a4c2849ec6"),
    ("block-02.json.gz", "7176df0c5865028c018e2f60b9bbf7922e80b59424fc4fac557cd77262320c24"),
    ("block-03.json.gz", "8029031b97ba916f76048aeb8a240c1a7bf923521e03929fa23ff9a8e9d22beb"),
    ("block-04.json.gz", "1fe063ebf389efd6a36f67b57fa54e187b859e340d037971dd1bcd31fb18e9f2"),
    ("block-05.json.gz", "ba99896b6222c3e87977be830941ae69ec31ff725742d85d4d6741c7722fca2c"),
    ("block-06.json.gz", "09a26df1e25dfbf28e19b141af8bfcfbace4b54bb8a0081086208f5a5e3335c1"),
    ("block-07.json.gz", "c369068e4aef9573e60f626a7ce1935aeb06431a19081084e1794b809a33d5e0"),
    ("block-08.json.gz", "9414cfdc487ac462391ce2d368c8711784ca7cfd1d226dead5e9c00bf9ec197b"),
    ("block-09.json.gz", "cf3bdc745223a1d7a7d761673a67c1b39898074636d5e34ae000eb16793d9ac2"),
    ("block-10.json.gz", "dda1c36f180f327e18c4ef83697f7b102af2e561d354df6422a5f6ca5a22edb1"),
    ("block-11.json.gz", "e58bde0f24b149a6ac6071f4b2be420696d8ac8e6b7176d70d4e2ddd16ce700e"),
    ("block-12.json.gz", "4fd52ea8397f2fc64e55d4b3a32f9b5a3f647bbc118b02d46678a958b417ba33"),
    ("summary.json.gz", "a4cf9fccf08e8b988b3853feb3c7e376582ac99b8c64b299bf6a2b67688a6f1e"),
    ("probe-warm.json.gz", "dc6688e262b8bb3b9d74e8b9afb5a16876786e40e860272d0fbfbb5e8b98b274"),
]


@pytest.fixture
def experiment(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_checked_overflow
    return run_http3_checked_overflow


def test_checked_and_original_archives_replay(experiment):
    assert {p.name for p in FOLDER.glob("*.json.gz")} == {name for name, _ in PINS}
    for name, digest in PINS:
        assert hashlib.sha256((FOLDER / name).read_bytes()).hexdigest() == digest
    plan = experiment.ref.load(FOLDER / "plan.json.gz")
    assert plan["environment"]["source"] == SOURCE
    result = experiment.replay(FOLDER)
    assert result == experiment.ref.load(FOLDER / "summary.json.gz")
    assert result["release"] == "BLOCKED" and result["go_default"] is False and result["complete"]
    assert result["successes"] == 55296 and result["primes"] == 3456
    assert result["probe"] == {"successes": 576, "primes": 288}
    assert result["schema"] == experiment.FAIR_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/immediate", "immediate/ordinary"}
    for name, pair in result["comparisons"].items():
        a, b = name.split("/")
        assert len(pair) == 6
        for key, metrics in pair.items():
            assert set(metrics) == set(experiment.trial.METRICS)
            for label, effect in metrics.items():
                expected = [block["arms"][a][key][label] / block["arms"][b][key][label]
                            for block in result["blocks"]]
                assert effect["ratios"] == expected


def test_no_credit_for_unaccounted_or_incomplete_delivery(experiment):
    plan = experiment.ref.load(FOLDER / "plan.json.gz")
    spec = plan["schedule"][1]
    block = experiment.ref.load(FOLDER / "block-01.json.gz")
    for patch in ({"shared_active": 1}, {"shared_peak": 0}, {"shared_completed": 0},
                  {"shared_refused": 1}, {"shared_failed": 1}, {"fallback": 0}, {"failed": 1}):
        changed = copy.deepcopy(block)
        arm = next(a for a in changed["arms"] if a["treatment"] == "checked")
        arm["workers"].update(patch)
        with pytest.raises(ValueError):
            experiment.observation(changed, spec, plan)
    for key in ("issued", "successes"):
        changed = copy.deepcopy(block)
        changed["arms"][0]["cells"][0][key] -= 1
        with pytest.raises(ValueError):
            experiment.observation(changed, spec, plan)
    changed = copy.deepcopy(block)
    arm = next(a for a in changed["arms"] if a["treatment"] == "checked")
    for k in experiment.study.SHARED:
        del arm["workers"][k]
    with pytest.raises(ValueError):
        experiment.observation(changed, spec, plan)
    for fields in ({"immediate": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
