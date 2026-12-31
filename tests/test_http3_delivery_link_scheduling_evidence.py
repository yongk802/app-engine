"""Replay every timed, untimed and negative scheduling control offline."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/linux-delivery-scheduler"
PRE = ROOT / "benchmarks/results/http3-static-delivery/linux-delivery-scheduler-probe"
SOURCE = "13a9105c260b358e262cb6660136e90373711f0c"
PREFLIGHT = [
    ("plan.json.gz", "88a5ecf9d5cc04573fe69e7cd56caf8d40a8961cb3d4f18e620e250ee738dd53"),
    ("block-01.json.gz", "faf6f8b420fd2de98e0d0186c64043d4e8f1015ac96a9ab18744455013b5700c"),
    ("block-02.json.gz", "6dcdf729e9730b8a2e29b014863d1d669eb3da9c5ba0d8d7de2fe56651752416"),
    ("summary.json.gz", "4817e676fe411b622a8e49f011dd5946c353e92dfe2dfeb1fdac1154b3ea553f"),
]
TIMING = [
    ("plan.json.gz", "70963e5b717f10fc9ee8e09614bd35e031c130522deaef2646c4b7e8693d84b9"),
    ("block-01.json.gz", "7470e2e7def49ed4de4e7a20def54e2b4487400adc4db880cf7747118e7c5f03"),
    ("block-02.json.gz", "2a31a28b878ca2c827b9cbd1db52b483115eb237183bc2ba9167f55fe67fbf39"),
    ("block-03.json.gz", "548a698e2b6c85c49c7311bd96ce6af399e070010cd179bc93ebd23022510d1f"),
    ("block-04.json.gz", "115933b169eb320b41940e32ffa51504361828728992ad1aa5397bbb86ab88ac"),
    ("block-05.json.gz", "4ab393bf2f591f3368eecbed597c884c500d727a12665f07fed4e6e7ce9cbdfc"),
    ("block-06.json.gz", "a74f0a2c0f32b710e3c651e178997d4118322a0fbb8970b5dc538e79f7126d71"),
    ("block-07.json.gz", "b124b2d7d34d96cf33b9c45fa8e677e074c4e7345065c169f06dcdcc8c0db591"),
    ("block-08.json.gz", "3a78e6e3b0ce559b626a3ddf469d6c48d170025b1e59e99437c7fc8af9ba64a3"),
    ("block-09.json.gz", "bc4fb6f6a0afb65a1675da555cbbb71f778778d14beb6f10918f4f21caf78ed7"),
    ("block-10.json.gz", "76ae1345550a118a99ceec15fea82b99effc48c1baa0400acfd7952664df02dc"),
    ("block-11.json.gz", "7122f577e3d5379187b2170c81549bbab32800b7fcafbc418e47ebf4411fe40f"),
    ("block-12.json.gz", "7a56feacdd9ea0789fa79b7013889e16c9d67406fab0b76046e837d9e1161712"),
    ("block-13.json.gz", "b44f7805c8f455f870c3abff809b6ddb39b76c9fad49c284da397c4aee007f61"),
    ("block-14.json.gz", "7950073d8cd1468fa92de5605e0fcb03fadc0411904bec7af54fae79d40ab7b9"),
    ("block-15.json.gz", "a3d3828bb709c560e800b6a704699781d66c2047d609967fb282b9a2d86af7ee"),
    ("block-16.json.gz", "267d697e67855703fdc70f35759ae4f3706c3d5028ac1f2b99d757516728a1b4"),
    ("summary.json.gz", "c414827d1a6ebf2f885f9b4b0026a30a688f446e2722ec9186684a706017f3cd"),
]


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_path_review
    return http3_delivery_path_review


def test_untouched_link_scheduler_records(trial):
    proof = trial.proof
    for folder, pins in ((PRE, PREFLIGHT), (FOLDER, TIMING)):
        assert {p.name for p in folder.iterdir()} == {name for name, _ in pins}
        for name, pin in pins:
            assert sha256((folder / name).read_bytes()).hexdigest() == pin
        plan = proof.ref.load(folder / "plan.json.gz")
        assert plan["inputs"]["source"] == SOURCE and plan["schema"] == proof.SCHEDULER
    probe = proof.replay(PRE)
    assert proof.ref.digest(probe) == "f5cdbe70c980ca52baba2bccf6e649e2a7f759844e89336ae849c46b08f7abc6"
    assert probe["successes"] == 512 and probe["primes"] == 64 and proof.continue_trial(probe)
    assert probe == proof.ref.load(PRE / "summary.json.gz")
    result = proof.replay(FOLDER, PRE)
    assert result == proof.ref.load(FOLDER / "summary.json.gz")
    assert result["release"] == "BLOCKED" and result["go_default"] is False
    assert result["successes"] == 25600 and result["primes"] == 512
    assert len(result["blocks"]) == 16 and len(result["comparisons"]) == 6
    for b in result["blocks"]:
        assert set(b["leases"]) == {"one", "auto"}
        for treatment in b["leases"].values():
            assert sum(treatment["file"]) == sum(treatment["metadata"]) == 204
    for pair, cases in result["comparisons"].items():
        left, right = pair.split("/")
        assert set(cases) == {"file_download", "small_json"}
        for case, metrics in cases.items():
            assert set(metrics) == set(proof.screen.METRICS)
            for key, effect in metrics.items():
                assert effect["ratios"] == [
                    b["arms"][left][case][key] / b["arms"][right][case][key] for b in result["blocks"]
                ]


def test_cannot_relabel_build_or_scheduling_result(trial):
    proof = trial.proof
    plan = proof.ref.load(FOLDER / "plan.json.gz")
    for name, patch in (("one", {"option": "auto"}), ("auto", {"option": "1"}),
                        ("one", {"tags": proof.inputs.tags("worker", False)})):
        fake = deepcopy(plan)
        fake["inputs"]["builds"][name].update(patch)
        with pytest.raises(ValueError):
            proof.check_plan(fake)
    with pytest.raises(ValueError):
        proof.check_plan(plan | {"schema": proof.SCHEMA})
    block = proof.ref.load(FOLDER / "block-01.json.gz")
    for name, path, bad in (
        ("one", ("result", "parallelism", "selected"), 2),
        ("auto", ("result", "parallelism", "final"), 1),
        ("caddy", ("result", "parallelism"), 2),
        ("nginx", ("result", "proxy_errors", "early_close"), 1),
        ("one", ("after", "restored"), False),
        ("one", ("result", "counters", "private_reads", "active"), 1),
        ("auto", ("result", "workers", "failed"), 1),
        ("one", ("result", "cells", 0, "successes"), 199),
        ("one", ("result", "cells", 1, "tls", "group"), "X25519"),
    ):
        fake = deepcopy(block)
        target = next(a for a in fake["arms"] if a["name"] == name)
        for key in path[:-1]:
            target = target[key]
        assert target[path[-1]] != bad
        target[path[-1]] = bad
        with pytest.raises(ValueError):
            proof.observation(fake, plan["schedule"][0], plan)


def test_candidate_saves_cpu_but_does_not_prove_speed_or_release(trial):
    report = trial.review(FOLDER, PRE)
    assert report["release"] == "BLOCKED" and report["go_default"] is False
    assert report["source_summary"] == "e5e34fa54ed785b5bf2ebca97711ef125e9107df9fdfc270c20b4bee6d96e709"
    assert not any(p["gain"] for p in report["pairs"].values())
    result = trial.proof.ref.load(FOLDER / "summary.json.gz")
    for case in trial.CASES:
        auto = result["comparisons"]["one/auto"][case]
        assert auto["cpu"]["upper"] < 1
        assert 0.95 <= auto["throughput"]["lower"] <= 1 <= auto["throughput"]["upper"]
        assert not any(trial.limits(auto).values())
        nginx = result["comparisons"]["one/nginx"][case]
        assert nginx["throughput"]["lower"] > 1 and nginx["cpu"]["lower"] > 1.10
    caddy = report["pairs"]["one/caddy"]["cases"]
    assert not caddy["file_download"]["checks"]["cpu_above_margin"]
    assert caddy["small_json"]["checks"]["cpu_above_margin"]
    assert report["file_edge"]["one"]["user_over_margin"] == 16
    assert report["file_edge"]["one"]["system_over_margin"] == 0
    assert report["file_edge"]["auto"]["system_over_margin"] == 16
