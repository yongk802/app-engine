"""Frozen checks on the four-arm MCP queue study and its failed pilot."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT/"benchmarks/results/2026-12-29-http3-mcp-queues"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import summarize_http3_mcp_queues as lab
    return lab


def skeleton(tmp_path):
    arms = ("ordinary", "observed", "padded-observed", "padded")
    for arm in arms:
        for name in ("fixed-smoke", "fixed"):
            (tmp_path/arm/name).mkdir(parents=True)
    for arm in arms[:-1]:
        (tmp_path/"pilot"/arm/"fixed-smoke").mkdir(parents=True)


def test_order_keeps_repeats_in_execution_order_and_never_pools_attempts(lab, tmp_path):
    skeleton(tmp_path)
    (tmp_path/"observed"/"fixed-2").mkdir()
    order = lab.order(tmp_path)
    assert order[:3] == ["pilot/ordinary/fixed-smoke", "pilot/observed/fixed-smoke", "pilot/padded-observed/fixed-smoke"]
    assert order[7:] == ["ordinary/fixed", "observed/fixed", "observed/fixed-2", "padded-observed/fixed", "padded/fixed"]
    (tmp_path/"observed"/"fixed-3").mkdir()
    with pytest.raises(ValueError):
        lab.order(tmp_path)


def test_cannot_drop_a_failed_pilot_or_hide_a_trial(lab, tmp_path):
    skeleton(tmp_path)
    (tmp_path/"pilot/padded-observed/fixed-smoke").rmdir()
    with pytest.raises(ValueError):
        lab.order(tmp_path)
    (tmp_path/"pilot/padded-observed/fixed-smoke").mkdir()
    (tmp_path/"observed/fixed-2").symlink_to(tmp_path/"observed/fixed")
    with pytest.raises(ValueError):
        lab.order(tmp_path)


def test_a_repeat_never_erases_a_failed_gate(lab):
    assert lab.verdicts({"ordinary/fixed": ["joint_measurement"], "ordinary/fixed-2": []},
                        {"inputs": True}, smoke_only=False)["experiment"] == "FAIL"
    report = lab.verdicts({"pilot/observed/fixed-smoke": ["engine_records"],
                           "ordinary/fixed": [], "padded-observed/fixed": ["nginx_overlap"]},
                          {"inputs": True}, smoke_only=False)
    assert report["experiment"] == "FAIL" and report["pilot"] == "FAIL"
    assert report["original_periodic"] == "PASS" and report["release"] == "BLOCKED"
    assert report["go_enabled_by_default"] is False
    assert lab.verdicts({"ordinary/fixed-smoke": []}, {"inputs": True},
                        smoke_only=True)["original_periodic"] == "UNMEASURED"


def test_corrected_preflights_and_earlier_errors_are_retained(lab):
    result = lab.comparison(ARCHIVE, smoke_only=True)
    assert result["experiment"] == result["pilot"] == "FAIL"
    assert result["original_periodic"] == "UNMEASURED"
    assert all(result["matched"].values())
    failed = {k: v for k, v in result["failed_checks_by_guest"].items() if v}
    assert set(failed) == {"pilot/padded-observed/fixed-smoke", "ordinary/fixed-smoke"}
    assert failed["ordinary/fixed-smoke"] == ["event_coverage"]
    assert {"mcp_delivery", "mcp_gateway", "engine_records", "nginx_exchanges"} <= set(
        failed["pilot/padded-observed/fixed-smoke"])
    trial = result["trials"]["padded-observed/fixed-smoke"]
    assert trial["gateway_queue"]["nginx"]["overlaps"] == [64]
    assert trial["gateway_queue"]["engine"]["paired"] == [29]
    assert len(trial["raw_file_sha256"]) == 47
