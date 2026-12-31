"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-burst"
SOURCE = "487901f4ce74db4f0130cbc3f4596862c52cf0d4"
PINS = [
    ("plan.json.gz", "a35e9905af50f6bde05fd55c7567224e9d6271aea463e4aa0b9e3bc24fc08816"),
    ("block-01.json.gz", "3adf3c5ce82ea10ed3a29715eb2ebdc51969a4017a214775c1f3734d4306cba1"),
    ("block-02.json.gz", "0bbc6965c3671c124743a0ebee73a0a7a676771265d56a1ba0f414cab9e34267"),
    ("block-03.json.gz", "595b80c0af7b91a411baa64aa5243c4d5ad7f86e3796c1d3b839ee6f2c8d41a8"),
    ("block-04.json.gz", "d756fc622f6750ce1bb7df0c51ad98ccf5fec8ca9508d4231aa0c355bc93af13"),
    ("block-05.json.gz", "4e5883fa01ccbd9021a403c5c75ec08bf9aef53c638fab98f5a685103e62fd54"),
    ("block-06.json.gz", "46798348251313a1c3c99a38de6dc5ff4ea190066f7f672905d4693071c2232f"),
    ("block-07.json.gz", "20dee66a87378b38e10cde90d6670fa97e0e361a09d3ad3206664bbe5c51322e"),
    ("block-08.json.gz", "fc93f81af9123fac9eaf51c78b6461dcdbff224656284efbcc7b28282dde0cbc"),
    ("block-09.json.gz", "6178f0bb99dba216737d90d2a8e726e0c6c0591e925d2828de8ef5cf184d2ab7"),
    ("block-10.json.gz", "5068a96bc96feaaed6fedcbd3b4bb6e4bcc7fa909462449e5047ebf85f5f6e1e"),
    ("block-11.json.gz", "e590a85bb09053123f8e8547c7e02876448b6756c297bc72a6d7c7f50608bca7"),
    ("block-12.json.gz", "253e45a00463bdbd426458135b7cfca8f9fe56cb3929ecffded62a6639e337b4"),
    ("summary.json.gz", "12eaa8af987966dae0f7e0eec76b9791a6d363a9bac04a47115b32da4796fc39"),
    ("probe-warm.json.gz", "90746371ee9decd07b8070363b3e690dbc6f2bf7a6405bf1128c63080a9dde8a"),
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
    assert result["schema"] == experiment.BURST_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/parallel", "parallel/ordinary"}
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
    for fields in ({"parallel": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
