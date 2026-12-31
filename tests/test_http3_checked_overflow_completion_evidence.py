"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-completion"
SOURCE = "5548a4aeae6cc8841cd0958ff0c41c45b08f9e40"
PINS = [
    ("plan.json.gz", "98ee6096289a33e88e47ae227740d42801caa068f9e5407996b1957247652933"),
    ("block-01.json.gz", "b6f25ff8bc97f8d8b7a03f5c107145f161ab49656be93350c41277a88ebc09d0"),
    ("block-02.json.gz", "ba3d3f000465925d857efeb002deb76578024f5ebfed1f4609b20f05e5587cbe"),
    ("block-03.json.gz", "4340d372340b896e1433c182817c84b4cfa23b04a996fdf529ee2d42aea70842"),
    ("block-04.json.gz", "f2be7e05e5b238b70f4a55418784f430f7b2c70f681dc31c7a05ad2a50df5bef"),
    ("block-05.json.gz", "77cd7f77bb94ca980099fa3bb6379c9c2356b47f13a3f8b10a2f0a4c427cd900"),
    ("block-06.json.gz", "8870ed6fc4b55e694f07f79d5199f0e70bfef290350d612b821f958c74c9ba49"),
    ("block-07.json.gz", "51e1335a4d4e4a71a70e88fc31f5f26e0375b02d7dbe230236660de491c52a43"),
    ("block-08.json.gz", "49a2f0d9d9edabe0d619ad441a4764052c9b4385a8c237a7782770d6e45553b5"),
    ("block-09.json.gz", "d74fecf065c3185e82d184fb5645995446bbed9f04eb91c274cc226963f18b1c"),
    ("block-10.json.gz", "987449492b355518717e1fa35708c56437eda3fb9d3672d53dbd25379c5af812"),
    ("block-11.json.gz", "43ee90c8cfadca2edb439ce545306e74b153cd40ec6002ed24da1c655875592e"),
    ("block-12.json.gz", "187fcd5945192b78a1a64f618f1b6171eee27eaa1389333577c61454648993fb"),
    ("summary.json.gz", "600e27644252cceb38a3fc4b63e508c5215171c7148cb92b12562cc3c3f28629"),
    ("probe-warm.json.gz", "32973a7bf96aba3009ec5425ea1436d1aadabe2f782bff5078ccd4a4172c9741"),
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
    assert result["schema"] == experiment.HANDOFF_SCHEMA
    assert len(result["blocks"]) == 12
    assert set(result["comparisons"]) == {"checked/ordinary", "checked/shielded", "shielded/ordinary"}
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
    for fields in ({"shielded": SOURCE}, {"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
