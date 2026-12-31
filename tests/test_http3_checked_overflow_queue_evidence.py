"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-queued-overflow"
SOURCE = "133a5d6bbc1bc7a4455ab6a62cc4ebd3f667b38c"
PINS = [
    ("plan.json.gz", "c243d00f25ffc4fa20da1f9715c89dae39971d33fa355db192f4e30ce810af18"),
    ("block-01.json.gz", "63ab4fed304c7e3818048656c70deff9723211c25c19d7d80a3e8c0ce089b079"),
    ("block-02.json.gz", "8e41825ed96be3f3f70a8d3b0747a8b04bdf5ca54de68503ee02a7631a8e8116"),
    ("block-03.json.gz", "8543485eecdd6bdb8f8425357c4b71b85098678e3143092806fa7674a7327d2c"),
    ("block-04.json.gz", "54288d2393405756c18cf4d546c51aa6dfe8f9caf4dc89ca5f3ab4877a2d25b0"),
    ("block-05.json.gz", "492d17123a8c9238ab30fe4017bfb4f6a0132332763c32628d7deb0d1e0bc658"),
    ("block-06.json.gz", "92756fcaa326da5330bf34a512d0d87606a561236a8af2d003270d670c35d2c3"),
    ("block-07.json.gz", "0e11bbadcc58dbc2312a12d57099131daa01b4a421d336a6de507603fb4b4219"),
    ("block-08.json.gz", "e156aba737153bd4b8da6bf94413b8e0d5b4e3aeeb178734812e235c9ed663aa"),
    ("block-09.json.gz", "15ae7c75c6e4ad7833846f4660a38e9d26fa0a2059e1083e0917e5e935d35b59"),
    ("block-10.json.gz", "df2d5785816866e8c1beb22e01a5fc50c953464b636e410c65502b55a4168eca"),
    ("block-11.json.gz", "e34800c9743a12486e5a5f6adc3465c0197313963ac939851d9ef2a9fed44764"),
    ("block-12.json.gz", "7333c056bb83cff433fbce160e67c6a56be645af56b615c83a984b2b93850671"),
    ("summary.json.gz", "e610da358865bcbda6e29bb6f3cd04e9c2ea4783e705d013f091efb480a045e2"),
    ("probe-warm.json.gz", "9af0a6c8becd8a68df393e87dec2d4b0e954fc974b730be59171f5bee4b9b134"),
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
    assert result["schema"] == experiment.QUEUE_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/per_pull", "per_pull/ordinary"}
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
    for fields in ({"first_checked": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
