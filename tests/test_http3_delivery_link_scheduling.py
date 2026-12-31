"""Bound the Linux delivery scheduling screen and keep its controls distinct."""
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_path
    return run_http3_delivery_path


def test_scheduling_is_separate_and_balanced(lab):
    spec = lab.path.schedule("probe", scheduling=True)[0]
    assert spec["order"] == ["nginx", "caddy", "one", "auto"]
    assert spec["n"] == 32 and spec["scheduling"] is True
    for name in spec["order"]:
        cmd = lab.application("probe", spec, name, b"data")
        assert cmd[-3:] == ["probe-scheduler", "1", name]
        assert "--network=none" in cmd and "--user=65534:65534" in cmd
        assert not any(s.startswith(("--publish", "--privileged", "--cap-add", "--mount")) for s in cmd)
    for name in ("stock", "worker", "two"):
        with pytest.raises(ValueError):
            lab.application("probe", spec, name, b"data")
    with pytest.raises(ValueError):
        lab.application("probe", spec | {"scheduling": False}, "nginx", b"data")
    for name in ("auto", "one"):
        assert lab.inputs.tags(name, False) == lab.inputs.tags("worker", False) + ["appengine_schedtrial"]
        with pytest.raises(ValueError):
            lab.inputs.tags(name, True)
    rows = lab.path.schedule("timing", scheduling=True)
    assert len(rows) == 16 and all(s["n"] == 200 for s in rows)
    for pos in range(4):
        counts = Counter((s["order"][pos], s["seed"], s["workloads"][0]) for s in rows)
        assert len(counts) == 16 and set(counts.values()) == {1}
    assert ("one", "auto") in lab.proof.pairs(lab.proof.SCHEDULER)
    assert ("one", "auto") not in lab.proof.pairs(lab.proof.SCHEMA)


def test_only_confirmed_scheduling_and_equally_limited_caddy(lab, tmp_path):
    expected = {"automatic": 2, "selected": 1, "final": 1}
    check = lab.proof.parallelism
    check({"parallelism": expected}, "one", True)
    check({"parallelism": dict.fromkeys(expected, 2)}, "auto", True)
    check({"parallelism": 1}, "caddy", True)
    for patch in ({"final": 2}, {"automatic": 1}, {"selected": 2}, {"final": True}, {"extra": 1}):
        with pytest.raises(ValueError):
            check({"parallelism": expected | patch}, "one", True)
    for name, report in (("auto", expected), ("caddy", 2), ("caddy", True), ("nginx", 1)):
        with pytest.raises(ValueError):
            check({"parallelism": report}, name, True)
    with pytest.raises(ValueError):
        check({"parallelism": 1}, "caddy", False)
    with (tmp_path / "caddy").open("w+b") as stream:
        def line(limit):
            text = f'maxprocs: Honoring GOMAXPROCS="{limit}" as set in environment'
            return json.dumps({"msg": text, "extra": "must stay private"}).encode() + b"\n"

        stream.write(line(1))
        stream.flush()
        assert lab.path.caddy_limit(stream) == 1
        stream.write(line(2))
        stream.flush()
        with pytest.raises(ValueError):
            lab.path.caddy_limit(stream)
        stream.seek(0)
        stream.truncate()
        stream.write(line(2))
        stream.flush()
        with pytest.raises(ValueError):
            lab.path.caddy_limit(stream)


def probe(lab):
    values = dict.fromkeys(("throughput", "cpu", "first_p50", "p50"), 100)
    arms = {name: {case: values.copy() for case in ("file_download", "small_json")} for name in lab.path.SCHEDULED}
    arms["nginx"]["file_download"]["cpu"] = 30
    arms["one"]["file_download"]["cpu"] = 90
    return {"schema": lab.proof.SCHEDULER, "complete": True, "comparisons": {},
            "blocks": [{"seed": s, "arms": deepcopy(arms)} for s in lab.path.SEEDS]}


@pytest.mark.parametrize(("metric", "bad"), [("p50", 111), ("first_p50", 111), ("cpu", 111), ("throughput", 89)])
@pytest.mark.parametrize("case", ["file_download", "small_json"])
def test_harm_is_checked_in_both_seeds(lab, metric, bad, case):
    check = lab.proof.continue_trial
    summary = probe(lab)
    assert check(summary)
    first, second = summary["blocks"]
    first["arms"]["one"][case][metric] = bad
    assert check(summary)
    second["arms"]["one"][case][metric] = bad
    assert not check(summary)


def test_weak_savings_and_unmatched_controls_cannot_advance(lab):
    check = lab.proof.continue_trial
    summary = probe(lab)
    for block in summary["blocks"]:
        block["arms"]["one"]["file_download"]["cpu"] = 91
    assert not check(summary)
    summary["blocks"][0]["arms"]["nginx"]["file_download"]["cpu"] = 85
    assert check(summary)
    for patch in ({"schema": lab.proof.SCHEMA}, {"complete": False}, {"comparisons": {"early": True}},
                  {"blocks": summary["blocks"][::-1]}):
        with pytest.raises(ValueError):
            check(summary | patch)
