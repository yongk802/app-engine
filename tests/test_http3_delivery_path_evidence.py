"""Recompute paired effects and reject corrupted path, work or ownership receipts."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/linux-delivery-path"
PRE = FOLDER.with_name(FOLDER.name + "-probe")
SOURCE = "94a68f5b15c02babaacd8ec4f564676240190cd3"
PREFLIGHT = [
    ("plan.json.gz", "6c0e0e40129e9afc2059f6dd5110b4d96eec3f993b8ec0f1c56c9d43ad6d9f38"),
    ("block-01.json.gz", "2dba31c409cfdf854ef326a76671f28e302a898cf57e0fc1b9a64d9e20dc1b6e"),
    ("block-02.json.gz", "196a3e368870ddda31fe9ecd1ef7e93e832ce2475d7dffe12521c5685b404eb3"),
    ("summary.json.gz", "630ac20d64def9f5f1494cfe68384fe8e8a19825a72d87c6ba0160a1d4ffeca6"),
]
TIMING = [
    ("plan.json.gz", "4714c7a5067e09a9031c5fb38285364e6c132acf1c4cb1ebf95072ce29401f0c"),
    ("block-01.json.gz", "56c21d6faa085de2eb0438d041ac2865057e75692839f996c7094b8419e1cf8b"),
    ("block-02.json.gz", "b525ec5370c62e2e9c08caade27abbd0b31f023c0e53b0a7b6f83f2fcd0b6338"),
    ("block-03.json.gz", "12f3a61a8a297be0f805109f3f503d790d2fa1eb022e065a3000d220b597f8a7"),
    ("block-04.json.gz", "1e7a8fb271ab92c30ca4ea592bd0b84c460a296ca3a6470f628878bc169f9789"),
    ("block-05.json.gz", "c58114332bbd1f505cf97608367419426240089a56e48f1e0c9cd2b420a027e2"),
    ("block-06.json.gz", "8d572b667cb1396139967248531ff16da318ba927c6ef9690896833ae2291baf"),
    ("block-07.json.gz", "3add0634e8999b149aa8daa1ea2b7ff00717ee9df4b236cc3731c48d82f7b575"),
    ("block-08.json.gz", "d51738de4426cab3633e5efa77616b046a96e2d192426ff201fdf20af131f6f9"),
    ("block-09.json.gz", "64419138701c7fb4e7e21dc88d47d11a15df0b0285e366d5815db698c07ea44c"),
    ("block-10.json.gz", "f93367c55010b001753e906bf9b0986e88db70558140f8b839c31a505fa08fd7"),
    ("block-11.json.gz", "5167d0c23dfbcf10ac2242521a22730a1b91f9d005a8965a4a274ef43507bdf7"),
    ("block-12.json.gz", "2031736bdb456bc7f24060bde1cda445fe3fee55a497c95e94ddcf2d839bf15e"),
    ("block-13.json.gz", "72f226174ceb726b3265a936f4ae05d87349cc86cdf07f70e597a35a6cce0aed"),
    ("block-14.json.gz", "0c248295193d25c64c089acde975a5194493faa28c8d44484a67136b64134325"),
    ("block-15.json.gz", "c6d50e1d99885e8a45324a16ce07b05ae038f6966fd5b081106cb5060fe74657"),
    ("block-16.json.gz", "74a8f867a750ccb3919eecdc9362dd9faffba0febbe8360e34bfc2ddbd7b4928"),
    ("summary.json.gz", "84f745b05a34a8948b5c56233bbb3090f6b2168361c89e2f94ebcae2b50ab057"),
]


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_path
    return http3_delivery_path


def test_pinned_delivery_path_evidence(proof):
    for folder, pins in ((PRE, PREFLIGHT), (FOLDER, TIMING)):
        assert {p.name for p in folder.glob("*.json.gz")} == {name for name, _ in pins}
        for name, pin in pins:
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == pin
        assert proof.ref.load(folder / "plan.json.gz")["inputs"]["source"] == SOURCE
    probe = proof.replay(PRE)
    assert probe == proof.ref.load(PRE / "summary.json.gz")
    assert probe["successes"] == 512 and probe["primes"] == 64
    result = proof.replay(FOLDER, PRE)
    assert result == proof.ref.load(FOLDER / "summary.json.gz")
    assert result["go_default"] is False and result["release"] == "BLOCKED" and result["complete"]
    assert result["successes"] == 25600 and result["primes"] == 512
    assert len(result["blocks"]) == 16 and len(result["comparisons"]) == 6
    for pair, cases in result["comparisons"].items():
        left, right = pair.split("/")
        assert set(cases) == {"file_download", "small_json"}
        for workload, metrics in cases.items():
            assert set(metrics) == set(proof.screen.METRICS)
            for field, effect in metrics.items():
                expected = [b["arms"][left][workload][field] / b["arms"][right][workload][field]
                            for b in result["blocks"]]
                assert effect["ratios"] == expected


def test_tampered_loss_or_resource_report_is_rejected(proof):
    plan = proof.ref.load(FOLDER / "plan.json.gz")
    block = proof.ref.load(FOLDER / "block-01.json.gz")
    for path, new in (
        (("before", "counters", "edge_to_client", "packets"), 1),
        (("after", "restored"), False),
        (("after", "observed_loss_percent", "client_to_edge"), 0.0),
        (("after", "profile", "delay_ms_per_direction"), 0),
        (("after", "profile", "loss_percent_per_direction"), 1),
        (("after", "protocol"), "tcp"),
        (("cleanup", "shape"), "forced"),
        (("ready", "host", "client_sha256"), "0" * 64),
        (("result", "released"), False),
        (("result", "engine_errors", "traceback"), 1),
        (("result", "workers", "failed"), 1),
        (("result", "counters", "private_reads", "identity_hits"), 0),
        (("result", "cells", 0, "successes"), 199),
        (("result", "cells", 0, "handshakes"), 1),
        (("result", "cells", 0, "ttfb_ns", 0), 1),
        (("result", "cells", 1, "cpu", "cpu_ns"), 0),
        (("result", "cells", 1, "alpn"), "h2"),
    ):
        changed = copy.deepcopy(block)
        current = next(a for a in changed["arms"] if a["name"] == "worker")
        for key in path[:-1]:
            current = current[key]
        assert current[path[-1]] != new
        current[path[-1]] = new
        with pytest.raises(ValueError):
            proof.observation(changed, plan["schedule"][0], plan)
    for patch in ({"release": "PASS"}, {"go_default": True}, {"advertise": True}, {"probe": None},
                  {"inputs": plan["inputs"] | {"loss": 1.0}}):
        with pytest.raises(ValueError):
            proof.check_plan(plan | patch)


def test_joint_gain_never_follows_from_only_faster_delivery(proof):
    import http3_delivery_path_review as review

    metrics = {k: {"lower": 0.81, "upper": 0.99} for k in proof.screen.METRICS}
    metrics["throughput"] = {"lower": 1.001, "upper": 1.02}
    assert review.limits(metrics)["gain"]
    metrics["p50"]["upper"] = 1.10
    assert review.limits(metrics)["gain"]
    for name in review.LATENCY:
        old = metrics[name]["upper"]
        metrics[name]["upper"] = 1.10001
        assert review.limits(metrics)["latency_above_margin"] == [name]
        assert not review.limits(metrics)["gain"]
        metrics[name]["upper"] = old
    metrics["cpu"]["upper"] = 1.0
    assert not review.limits(metrics)["gain"]
    metrics["cpu"]["upper"] = 1.1
    metrics["throughput"]["lower"] = 0.95
    assert not any(review.limits(metrics).values())
    metrics["cpu"]["upper"] = 1.10001
    metrics["throughput"]["lower"] = 0.9499
    assert review.limits(metrics)["rate_below_margin"] and review.limits(metrics)["cpu_above_margin"]
    metrics["cpu"]["upper"] = 0.99
    metrics["throughput"]["lower"] = 1.0
    assert not review.limits(metrics)["gain"]
    del metrics["first_p95"]
    with pytest.raises(ValueError):
        review.limits(metrics)


def test_paired_gains_and_remaining_gap(proof):
    import http3_delivery_path_review as review

    result = review.review(FOLDER, PRE)
    assert result["release"] == "BLOCKED" and result["go_default"] is False
    assert result["source_summary"] == "db691ad944acb91fd698cd935f94b9bd77f1285848904f3188c4b4d3daef9119"
    for name, row in result["file_edge"].items():
        expected = 0 if name == "nginx" else proof.path.BLOCKS
        assert row["user_over_margin"] == row["system_over_margin"] == expected
        assert row["user_ms"] > 0 and row["system_ms"] > 0
    pairs = result["pairs"]
    for control in ("stock", "nginx", "caddy"):
        assert not pairs["worker/" + control]["gain"]
    previous = pairs["worker/stock"]["cases"]
    assert previous["file_download"]["checks"]["gain"]
    assert not previous["small_json"]["checks"]["gain"]
    nginx = pairs["worker/nginx"]["cases"]
    assert all(c["checks"]["cpu_above_margin"] for c in nginx.values())
    assert nginx["file_download"]["edge_alone_exceeds_margin"] == proof.path.BLOCKS
    for case in pairs["worker/caddy"]["cases"].values():
        assert not any(case["checks"].values())
        assert set(case["seed_medians"]) == {str(s) for s in proof.path.SEEDS}
