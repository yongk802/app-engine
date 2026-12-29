"""Verify the independent MCP exposure, delivery and comparison checks."""
import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def scripts(monkeypatch):
    root = Path(__file__).resolve().parents[1]/"scripts"
    for folder in (root, root/"http3-buffer-lab", root/"http3-buffer-lab/isolated"):
        monkeypatch.syspath_prepend(str(folder))


NS = 10**9
GATEWAY = "TLSv1.3 TLS_AES_256_GCM_SHA384 0x11ec HTTP/1.1 200"
NAMES = ("2025-11-25", "2025-06-18", "2025-03-26")


def sample_run(full=False):
    warmup, duration = (300, 1800) if full else (2, 20)
    count = warmup + duration
    rows = [[i, i % 3, (i+1)*NS+251_000_000, (i+1)*NS+260_000_000, "ok", 537] for i in range(count)]
    return {
        "workload": {"warmup_s": warmup, "measure_s": duration},
        "queue_survey": {"origin_ns": NS+1000},
        "provider_phase_windows": {"sustained": {"start_ns": 10000*NS}},
        "mcp_discovery": {"versions": list(NAMES), "origin_ns": NS, "rows": rows,
                          "gateway": {GATEWAY: count}, "closed": True},
    }


def test_replay_keeps_one_denominator_per_version_and_failure(scripts):
    replay = importlib.import_module("summarize_http3_mcp_load")
    run = sample_run(True)
    report = replay.discovery(run)
    assert report["measured"]["successes"] == dict.fromkeys(NAMES, 600)
    assert report["measured"]["latency_ms"]["p95"] == 9
    assert report["measured"]["from_target_ms"]["p95"] == 10
    assert report["warmup"]["successes"] == dict.fromkeys(NAMES, 100)
    assert all(report["checks"].values())
    witness = run["mcp_discovery"]
    witness["closed"] = False
    witness["rows"][301][4:] = ["timeout", 0]
    witness["gateway"] = {GATEWAY: 2099, "unverified": 1}
    report = replay.discovery(run)
    assert report["measured"]["successes"][NAMES[1]] == 599
    assert report["measured"]["outcomes"] == {"ok": 1799, "timeout": 1}
    assert not any(report["checks"][k] for k in ("gateway", "delivery", "closed"))


@pytest.mark.parametrize("fault", [
    "version", "field", "extra", "index", "boolean", "wrong_rotation", "early", "after", "overlap", "missing",
    "timebase", "untrusted", "empty", "oversize", "failed_size", "unexpected_outcome",
])
def test_no_credit_for_malformed_or_ambiguous_discovery_receipts(scripts, fault):
    replay = importlib.import_module("summarize_http3_mcp_load")
    run = sample_run()
    witness = run["mcp_discovery"]
    row = witness["rows"][1]
    changes = {
        "index": (0, 9), "boolean": (0, True), "wrong_rotation": (1, 0), "early": (2, 2*NS),
        "after": (3, 3*NS+1), "empty": (5, 0), "oversize": (5, 256*1024+1),
        "failed_size": (4, "transport"), "unexpected_outcome": (4, "PRIVATE"),
    }
    if fault in changes:
        col, row_value = changes[fault]
        row[col] = row_value
    elif fault == "overlap":
        witness["rows"][0][3:5] = [row[2]+1, "late"]
    elif fault == "field":
        row.append("PRIVATE")
    elif fault == "extra":
        witness["body"] = "PRIVATE"
    elif fault == "version":
        witness["versions"].reverse()
    elif fault == "missing":
        witness["rows"].pop()
    elif fault == "timebase":
        witness["origin_ns"] += NS
    elif fault == "untrusted":
        witness["gateway"] = {"PRIVATE": 22}
    with pytest.raises(ValueError) as error:
        replay.discovery(run)
    assert "PRIVATE" not in str(error.value)


def providers():
    for second, changes in ((1, 42), (2.25, 80), (2.5, 5), (3, 0), (22.1, 60)):
        yield {"kind": "buffer", "provider": "asyncio_ssl", "time_ns": 10000*NS + int(second*NS),
               "gauges": {"mcp_tls_total": {"live_bytes": 0, "changes": changes,
                          "window_peak_bytes": changes*100, "window_owner_peak_bytes": changes*80}}}


def test_provider_does_not_credit_preflight_or_straddling_samples(scripts):
    replay = importlib.import_module("summarize_http3_mcp_load")
    measured, = replay.provider_windows(sample_run(), list(providers()))
    assert measured["changes"] == 5 and measured["peak_all_owners_bytes"] == 500
    assert measured["windows"] == 2


def socket_dump(replay, second):
    stamp = (second+1)*NS + 252_000_000
    sides = replay.MCP | replay.periodic.analysis.REQUIRED
    slots = [[lane, 0, 0, 100, 0, 0, 0] for lane in (2, 3)]
    state = {"slots": slots, "levels": [0] * (2*len(replay.periodic.survey.q.NAMES))}
    return {"time_ns": [stamp+i for i in range(4)], "first": state, "last": state,
            "same": True, "raced": 0, "kernel": {k: [1]+[0]*8 for k in sides}}


def test_overlap_requires_the_whole_scan_inside_the_call_and_every_live_endpoint(scripts):
    replay = importlib.import_module("summarize_http3_mcp_load")
    run = sample_run(True)
    samples = [socket_dump(replay, i*300) for i in range(1, 7)]
    valid = replay.socket_windows(run, samples)
    assert valid["complete_in_call"] == valid["stable_in_call"] == [1]*6
    assert valid["backlogged_in_call"] == [0]*6
    samples[0]["time_ns"][-1] += 10_000_000
    samples[1]["kernel"].pop("mcp_backhaul:nginx")
    samples[2]["last"] = None
    samples[3]["raced"] = 1
    samples[3]["kernel"]["public_mcp:nginx"][3:5] = [262145, 262145]
    samples[4]["first"] = {"slots": [[2, 0, 0, 100, 0, 0, 0]]}
    samples[5]["same"] = False
    samples[5]["kernel"]["mcp_backhaul:engine"][1] = 220
    gaps = replay.socket_windows(run, samples)
    assert gaps["complete_in_call"] == gaps["backlogged_in_call"] == [0]*5 + [1]
    assert gaps["stable_in_call"] == [0]*6 and gaps["raced"] == 1
    assert gaps["counterexamples"] == 1
    run["mcp_discovery"]["rows"][1800][4:] = ["timeout", 0]
    assert replay.socket_windows(run, samples)["complete_in_call"] == [0]*6


def test_connected_managed_and_mcp_endpoints_are_not_simultaneous_queued_bytes(scripts):
    replay = importlib.import_module("summarize_http3_mcp_load")
    run = sample_run()
    samples = [socket_dump(replay, i) for i in range(2, 6)]
    for record in samples[1:]:
        record["kernel"]["mcp_backhaul:nginx"][1] = 509
    for record in samples[2:]:
        record["first"]["levels"][2*replay.periodic.survey.q.INDEX["mcp_tls_total"]] = 147
    samples[-1]["same"] = False
    counts = replay.socket_windows(run, samples)
    assert counts["complete_in_call"] == [4] and counts["stable_in_call"] == [3]
    assert counts["backlogged_in_call"] == [3] and counts["stable_backlog"] == [2]
    assert counts["stable_adapter_mcp_tls_backlog"] == [1]
    samples[2]["first"]["slots"] = [[lane]+[0]*6 for lane in (2, 3)]
    assert replay.socket_windows(run, samples)["stable_adapter_mcp_tls_backlog"] == [0]


def test_an_ordinary_periodic_study_cannot_absorb_a_concurrent_arm(scripts, tmp_path):
    periodic = importlib.import_module("summarize_http3_periodic")
    path = tmp_path/"fixed"
    path.mkdir()
    (path/"run.json").write_text(json.dumps(sample_run(True)))
    with pytest.raises(ValueError, match="discovery"):
        periodic.replay(path)


def test_profile_requires_activity_in_every_window_and_no_mcp_traffic_in_control(scripts):
    replay = importlib.import_module("summarize_http3_mcp_load")
    run = sample_run(True)
    steady = {"windows": 10, "peak_all_owners_bytes": 300, "changes": 7}
    idle = {**steady, "peak_all_owners_bytes": 0, "changes": 0}
    scans = replay.socket_windows(run, [socket_dump(replay, i*300) for i in range(1, 7)])
    good = replay.evidence(run, [steady]*6, scans)
    assert all(good["checks"].values())
    assert not replay.evidence(run, [steady]*5+[idle], scans)["checks"]["engine"]
    scans["complete_in_call"][-1] = 0
    assert not replay.evidence(run, [steady]*6, scans)["checks"]["overlap"]
    scans["counterexamples"] = 1
    assert not replay.evidence(run, [steady]*6, scans)["checks"]["limits"]
    run = sample_run()
    assert all(replay.evidence(run, [steady], replay.socket_windows(run, []))["checks"].values())
    del run["mcp_discovery"]
    assert all(replay.evidence(run, [idle], replay.socket_windows(run, []))["checks"].values())
    assert not replay.evidence(run, [steady], replay.socket_windows(run, []))["checks"]["engine"]
    assert not replay.evidence(run, [idle], scans)["checks"]["overlap"]


def test_pair_order_preflight_is_distinct_and_repeats_cannot_hide_a_failure(scripts, tmp_path):
    replay = importlib.import_module("summarize_http3_mcp_load")
    for arm in replay.ARMS:
        (tmp_path/arm/"fixed-smoke").mkdir(parents=True)
    assert replay.order(tmp_path, smoke_only=True) == ["control/fixed-smoke", "concurrent/fixed-smoke"]
    with pytest.raises(ValueError):
        replay.order(tmp_path)
    for arm in replay.ARMS:
        (tmp_path/arm/"fixed").mkdir()
    (tmp_path/"control"/"fixed-2").mkdir()
    names = replay.order(tmp_path)
    assert names[2:] == ["control/fixed", "control/fixed-2", "concurrent/fixed"]
    with pytest.raises(ValueError):
        replay.order(tmp_path, smoke_only=True)
    (tmp_path/"concurrent"/"fixed-3").mkdir()
    with pytest.raises(ValueError):
        replay.order(tmp_path)
    trials = {name: {"failed_checks": [], "periodic": {"failed_checks": []},
                     "mcp": {"checks": {"engine": True}}} for name in names}
    assert replay.verdicts(trials, {"frozen": True})["experiment"] == "PASS"
    trials["control/fixed"]["failed_checks"] = ["joint_measurement"]
    legacy = replay.verdicts(trials, {"frozen": True})
    assert legacy["experiment"] == legacy["original_periodic"] == "FAIL"
    assert legacy["fixed_periodic"] == legacy["other_checks"] == "PASS"
    trials["control/fixed"]["periodic"]["failed_checks"] = ["all_windows"]
    trials["concurrent/fixed"]["mcp"]["checks"]["engine"] = False
    failed = replay.verdicts(trials, {"frozen": True})
    assert failed["fixed_periodic"] == failed["mcp_checks"] == "FAIL"
    assert "mcp_engine" in failed["failed_checks_by_guest"]["concurrent/fixed"]
    assert failed["release"] == "BLOCKED" and not failed["go_enabled_by_default"]
    assert replay.verdicts(trials, {"frozen": False})["other_checks"] == "FAIL"
