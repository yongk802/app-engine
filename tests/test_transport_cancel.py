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


def test_previously_completed_sibling_does_not_count_as_concurrent(lab):
    data = fresh()
    data["observations"][103]["sibling_later"] = False
    evidence = lab.decode(data, "edge-h2", 200)
    assert len(evidence["observations"]) == 200
    assert not lab.on_time(evidence, 1)
    assert evidence["unproved_overlap"] == 1


def test_every_block_has_an_independent_cleanup_deadline(lab):
    cases = [{"client": lab.decode(fresh(40), "edge-h2", 40), "all_work_ns": 8 * 10**9} for _ in range(5)]
    result = lab.timing(cases, 200)
    assert result["status"] == "PASS" and result["count"] == 200
    assert result["p95_ns"] == 100_000_000
    cases[2]["all_work_ns"] = 10_000_000_001
    assert lab.timing(cases, 200)["status"] == "FAIL"
    with pytest.raises(lab.drain.CheckFailed):
        lab.timing(cases[:4], 200)


def test_unfinished_trial_keeps_only_measured_fields(lab):
    data = fresh(3)
    failed = data["observations"].pop()
    data.update(reason="integrity", failed=failed, connections=0, denied=0, reconnect_ns=0)
    assert lab.decode(data, "edge-h3", 40)["failed_ordinal"] == 3
    failed["raw"] = "unsafe"
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(data, "edge-h3", 40)


def completed(name, options, block):
    total = 40 if options.n == 200 else 2
    count = 1 if name in ("edge-h2", "edge-h3") else 3
    block.update(stage="complete", all_work_ns=100, client=fresh(total) | {"connections": count})


def test_failure_keeps_incomplete_evidence_and_skips_remaining_profiles(lab, monkeypatch):
    monkeypatch.setattr(lab, "host", lambda: ["Darwin", "arm64"])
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
    assert first["blocks"][0]["stage"] == "client" and first["blocks"][0]["client"]["observations"] == []
    assert all(profile["status"] == "NOT TESTED" for profile in others)


def test_fixture_cannot_promote_smoke(lab, monkeypatch):
    monkeypatch.setattr(lab, "host", lambda: ["Darwin", "arm64"])
    monkeypatch.setattr(lab.drain, "inputs", lambda options: {"source": "same"})
    monkeypatch.setattr(lab.drain.diagnostics, "go_build", lambda *args: {"revision": "same"})
    monkeypatch.setattr(lab, "run_profile", completed)
    result = lab.measure(lab.argparse.Namespace(n=2, client=None))
    assert result["status"] == "SMOKE"
    assert all(case["status"] == "SMOKE" for case in result["profiles"].values())
    assert result["primary_impairment"] == "NOT TESTED" and result["release"] == "BLOCKED"


def test_nonreference_lane_blocked_before_startup(lab, monkeypatch):
    monkeypatch.setattr(lab, "host", lambda: ["Windows", "AMD64"])
    monkeypatch.setattr(lab.drain, "inputs", lambda _: pytest.fail("unexpected client preflight"))
    result = lab.measure(lab.argparse.Namespace(n=200))
    assert result["status"] == "BLOCKED"
    assert all(case["status"] == "NOT TESTED" for case in result["profiles"].values())


def test_postflight_drift_blocks_an_otherwise_successful_run(lab, monkeypatch):
    builds = iter(["first", "different"])
    monkeypatch.setattr(lab, "host", lambda: ["Darwin", "arm64"])
    monkeypatch.setattr(lab.drain, "inputs", lambda _: {"source": "same"})
    monkeypatch.setattr(lab.drain.diagnostics, "go_build", lambda *args: {"revision": "same", "sha256": next(builds)})
    monkeypatch.setattr(lab, "run_profile", completed)
    result = lab.measure(lab.argparse.Namespace(n=200, client=None))
    assert result["status"] == "BLOCKED" and result["error"] == "CheckFailed"


@pytest.mark.parametrize("mode", ["lease", "shutdown", "audit", "late", "overlap", "tail"])
def test_later_setup_block_does_not_hide_observed_failure(lab, monkeypatch, mode):
    def fail(name, options, block):
        if block["ordinal"] == 2:
            raise lab.drain.CheckFailed("later setup")
        completed(name, options, block)
        if mode in {"lease", "shutdown", "audit"}:
            block["stage"] = mode
            raise lab.drain.CheckFailed("release or drain")
        if mode == "late":
            block["all_work_ns"] = 10_000_000_001
        elif mode == "overlap":
            block["client"]["observations"][0]["sibling_later"] = False
        elif mode == "tail":
            for row in block["client"]["observations"][:11]:
                row["upper_ns"] += 1

    monkeypatch.setattr(lab, "host", lambda: ["Darwin", "arm64"])
    monkeypatch.setattr(lab, "checked_inputs", lambda _: {})
    monkeypatch.setattr(lab, "run_profile", fail)
    result = lab.measure(lab.argparse.Namespace(n=200))
    assert result["status"] == result["profiles"]["direct"]["status"] == "FAIL"


def test_timeout_keeps_observed_progress_outside_the_quantile(lab):
    row = {"events": 8, "upper_ns": 0, "polls": 32, "sibling_later": False, "poll_elapsed_ns": 1234}
    data = fresh(1) | {"failed": row, "reason": "timeout", "connections": 3, "reconnect_ns": 0, "denied": 0}
    report = lab.decode(data, "direct", 40)
    assert report["p95_ns"] is None and report["failed"] == row
    data["reason"] = "setup"
    with pytest.raises(lab.drain.CheckFailed):
        lab.decode(data, "direct", 40)
