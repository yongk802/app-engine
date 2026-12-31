"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-ready"
SOURCE = "84ab90d7282ced4bcf244adb2ecb2209c95f053d"
PINS = [
    ("plan.json.gz", "d6211888348be9f3f3eeead6b60e1cac793626e47ddcfef6910495856481dee8"),
    ("block-01.json.gz", "87cfeeab7a1f1575e79b0bc6cbc099225b20ae3401e7e49df13adc1f743186a6"),
    ("block-02.json.gz", "561e70bf56469fb3c7ddb455df22e8ad9cb91ba8c0b52953b3922cbd85c49fd4"),
    ("block-03.json.gz", "0d19515bc23b1c13ea397555980939e17eb7e077b5c1e35a7812a7fab6afa075"),
    ("block-04.json.gz", "98fd8698f3a025d98e224c4dd1f536fcd338492dd1bafa8e8aacafd40bb21b76"),
    ("block-05.json.gz", "2aa5242ce8e7509fe813b6623ad4b9d55fbd08132ce924369451780bec82383c"),
    ("block-06.json.gz", "ae3b1589e29154436982728d2e34cef9e79514a6125ae756e70f6a5463d1debe"),
    ("block-07.json.gz", "946b1443c16e98120084b93913a3174037a47f1066c49b255fc01e96fdb12cf3"),
    ("block-08.json.gz", "ddacac9f1d953bdb1cbf2c182f5cb8e06987370860583ee468effba9cf6ac56c"),
    ("block-09.json.gz", "0b60c7bd69dcf42b487adf35de4b7554cf34e6d5d2b46ba1b13600a8238e8919"),
    ("block-10.json.gz", "1d54c54c7ab8ea5a7c17448fefad940afd4cca863dadf64565f8578a16e75c2c"),
    ("block-11.json.gz", "88a7ac1f9c3d03a5e497dc3eea728321b019551867109d3a56d238b3b0fa1a4b"),
    ("block-12.json.gz", "39e263d97a7d7b0e7c738b7766337825c7e254100b184fe8e8ebf2c1552607a2"),
    ("summary.json.gz", "7967b7dc5f61b8c57559806b0b1e82c3141dfcdeb8f85b21ef550d608029477d"),
    ("probe-warm.json.gz", "045a46e91f3e8d390559f09b95ec5dbaf72586e7190d2633e6254a56c07b2b8d"),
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
    assert result["schema"] == experiment.READY_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/delayed", "delayed/ordinary"}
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
    for fields in ({"delayed": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
