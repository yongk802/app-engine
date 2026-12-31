"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-checked-overflow"
SOURCE = "50e9772196ad2e91570507820120fd0373b2e004"
PINS = [
    ("plan.json.gz", "54ced08012b674d6769f3f2cc7b2401621ce2e3e51cc05e9d6a9c0bd779b8147"),
    ("block-01.json.gz", "2960da9300651683f987a61369291024591f97f81c1217aec1e8c103accad799"),
    ("block-02.json.gz", "7e843db8c0b645bf0a8f8bac67d0fb31b35e9a4cf9b0c1579f97d81a92d2d34e"),
    ("block-03.json.gz", "2902f1949765e3d6eb1768c71153564d3cd1cf42c317ba3f39fec9a45298c1e1"),
    ("block-04.json.gz", "19c49c5593470806ca7a99eb0c51a6b012b6ab879c60055a5a5ab65d1aa23b45"),
    ("block-05.json.gz", "32edd33206c1526a88274727ba34f137b69b072cd657f34ed55cf7104d177882"),
    ("block-06.json.gz", "a0c73e69b782a57dd291b0fe22b335200c97ec0104fc530bab8c5e53e1844781"),
    ("block-07.json.gz", "13079d1a439a3b90a064892be613c8d87568dc31935f541802a3a32169cd19fd"),
    ("block-08.json.gz", "14797f4f5a3b0497bc57c4a65e2684d3056e81ced4c1e1202e40e34dfe1627c4"),
    ("block-09.json.gz", "a07838f342ad9a7a7a24087e39f94ff551fc58281b54a070431fdfd530a91f08"),
    ("block-10.json.gz", "1d67457ed8d8f2945b29b99891b2989d42a8b7e0eb73e7fde07733d825e0b86f"),
    ("block-11.json.gz", "7f381d85550c65564fe6d40db46d151b7d806b04d53e2cf21764833fee7bcfc6"),
    ("block-12.json.gz", "b24814ca9848d54d29cbf38e90fada37a7b3c20a561989bbf69070f586aeb22a"),
    ("summary.json.gz", "5c5d9fd2c6d3fdf53243cf669bbb7a99456b479ca18a62dbc732bef5ab24744b"),
    ("probe-warm.json.gz", "ec1d728774f25f34245b77fef3c2b17c8c90ebdd012a6c426a5fb0c2f2251113"),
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
    assert result["successes"] == 36864 and result["primes"] == 2304
    assert result["probe"] == {"successes": 384, "primes": 192}
    pair = result["comparisons"]["checked/ordinary"]
    assert len(pair) == 6 and len(result["blocks"]) == 12
    for key, metrics in pair.items():
        assert set(metrics) == {"throughput", "cpu", "first_p95", "p95"}
        for name, effect in metrics.items():
            expected = [b["arms"]["checked"][key][name] / b["arms"]["ordinary"][key][name]
                        for b in result["blocks"]]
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
    for fields in ({"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
