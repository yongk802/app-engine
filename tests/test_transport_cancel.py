"""Check local timing classification, denominators and release conditions offline."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_cancel
    return verify_transport_cancel


def fresh(n=200):
    return {"observations": [{"upper_ns": 100_000_000, "polls": 1, "events": 2, "sibling_later": True}
                             for _ in range(n)],
            "reason": "", "connections": 1, "denied": 1, "reconnect_ns": 2_000_000_000}


def test_frozen_thresholds_and_tail(lab):
    gate = json.loads((lab.drain.ROOT / "docs/transport/acceptance-gates.v1.json").read_text())["timing"]
    assert gate["cancellation_min_observations_per_profile"] == lab.N == 200
    assert gate["cancellation_p95_loopback_ms_max"] * 1_000_000 == lab.UPPER
    assert gate["fresh_client_reconnect_after_link_restoration_ms_max"] * 10**6 == lab.FRESH
    data = fresh()
    for n in range(10):
        data["observations"][n]["upper_ns"] += 1
    assert lab.decode(data, "edge-h2", 200)["p95_ns"] == lab.UPPER
    data["observations"][10]["upper_ns"] += 1
    evidence = lab.decode(data, "edge-h3", 200)
    assert evidence["p95_ns"] == lab.UPPER + 1
    assert not lab.on_time(evidence, 1)


@pytest.mark.parametrize("bad", [
    {"connections": 2}, {"connections": True}, {"reconnect_ns": 0}, {"denied": 0}, {"reason": "hidden"},
    {"observations": []}, {"token": "discard"},
])
def test_invalid_report(lab, bad):
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(fresh() | bad, "edge-h3", 200)


@pytest.mark.parametrize("bad", [
    {"polls": 0}, {"upper_ns": True}, {"events": 0}, {"events": 200}, {"sibling_later": 1}, {"body": "unsafe"},
])
def test_unrecognized_probe(lab, bad):
    data = fresh()
    data["observations"][21].update(bad)
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(data, "edge-h2", 200)


def test_exact_denominator_and_partial_failure(lab):
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(fresh(199), "edge-h2", 200)
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(fresh(2), "direct", 2)
    data = fresh(2) | {"connections": 3}
    smoke = lab.decode(data, "direct", 2)
    assert smoke["p95_ns"] is None and not lab.on_time(smoke, 1)
    data.update(reason="ordering", reconnect_ns=0, connections=0, denied=0)
    failed = lab.decode(data, "direct", 200)
    assert len(failed["observations"]) == 2 and not lab.on_time(failed, 1)


def test_timing_failures_preserve_measurement(lab):
    data = lab.decode(fresh(), "edge-h3", 200)
    assert lab.on_time(data, 10_000_000_000)
    assert not lab.on_time(data, 10_000_000_001)
    data["reconnect_ns"] += 1
    assert not lab.on_time(data, 1)


def test_failure_keeps_incomplete_evidence_and_skips_remaining_profiles(lab, monkeypatch):
    def reject(name, options, report):
        report.update(stage="client", client={"observations": []})
        raise lab.drain.CheckFailed("unsafe detail")

    monkeypatch.setattr(lab.drain, "inputs", lambda options: {"source": "same"})
    monkeypatch.setattr(lab.drain.diagnostics, "go_build", lambda *args: {"revision": "same"})
    monkeypatch.setattr(lab, "run_profile", reject)
    result = lab.measure(lab.argparse.Namespace(n=200, client=None))
    assert result["status"] == result["release"] == "BLOCKED"
    assert result["go_default"] is False and "unsafe detail" not in json.dumps(result)
    first, *others = result["profiles"].values()
    assert first["stage"] == "client" and first["client"]["observations"] == []
    assert all(profile["status"] == "NOT TESTED" for profile in others)


def test_fixture_cannot_promote_smoke(lab, monkeypatch):
    monkeypatch.setattr(lab.drain, "inputs", lambda options: {"source": "same"})
    monkeypatch.setattr(lab.drain.diagnostics, "go_build", lambda *args: {"revision": "same"})
    monkeypatch.setattr(lab, "run_profile", lambda *args: None)
    result = lab.measure(lab.argparse.Namespace(n=2, client=None))
    assert result["status"] == "SMOKE"
    assert all(case["status"] == "SMOKE" for case in result["profiles"].values())
    assert result["primary_impairment"] == "NOT TESTED" and result["release"] == "BLOCKED"
