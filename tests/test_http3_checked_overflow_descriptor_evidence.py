"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-descriptor"
SOURCE = "92d85575b0d00b34d6fc3f04ff69aba4dcca9606"
PINS = [
    ("plan.json.gz", "071f2152a9d3888963d0c519b21e48c8051c1ab001be49bf27ce4111fa7b6f6a"),
    ("block-01.json.gz", "7f806808667a13a677aa87a34873601eb75259a8d5e217d07c1b96647e31bbc1"),
    ("block-02.json.gz", "6a01aad14dec03bd43e722c5ed3666cca392827c349e52accc99a927226c6323"),
    ("block-03.json.gz", "53ff0c645d3eea5e8eeb1f65ae00b4430272ee5ea47670be3a2ee6ad26631291"),
    ("block-04.json.gz", "c2933dc3f1ee03d3d1e41d6dd91b59a39ecdf4260106bdf7f0943fd9ed1a29cb"),
    ("block-05.json.gz", "44b962b24653a6167ebe3aee169b524b7147f9115b8db1559d8417040b648ee2"),
    ("block-06.json.gz", "3538c152fa92663c3a6a80f606199cf02ff47a2a7f320cd39c6c3c09cf091695"),
    ("block-07.json.gz", "9d46dc61ffa239cdf44ad9afeba627da43fde325c7c984f95b8d01e6d1a296b7"),
    ("block-08.json.gz", "28f564416b4536bbd66e5f113338c285216b1255467bcbddde7d8bea6e3a6bec"),
    ("block-09.json.gz", "d90a73f4c661263eb3d28b0cad6e118353da548f7f6a7c5f54c4639385a53a40"),
    ("block-10.json.gz", "2e609581cfc415231fb5fb3318b179e3b8867ea18e5c1ed96d85e5e330ed0ff5"),
    ("block-11.json.gz", "7ed7a0c7ac55e52c88968a452c0f7f9ab6ae552108c31081df58b2f42fb6bac7"),
    ("block-12.json.gz", "da3a40a201d40e9a24f27e7cd44feaefc8e16e0a9626e923008ed8cf58ab8816"),
    ("summary.json.gz", "bbd0dbda97f9e7744556f33aee42a17a0561e40fc84dd59cdf3ff8ca6911acb2"),
    ("probe-warm.json.gz", "739a8bbc520a5a6bc0eec683640dab72b4623ae1e1e0041ac27c3da30aa72865"),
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
    assert result["schema"] == experiment.HANDLE_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/reopen", "reopen/ordinary"}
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
    for fields in ({"reopen": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
