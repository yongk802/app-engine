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


def test_pinned_build_sources_and_failure_controls_match(lab, tmp_path):
    from shutil import copyfile
    import json
    receipt = ARCHIVE.with_name(ARCHIVE.name+"-inputs.json")
    inputs = json.loads(receipt.read_bytes())
    script = ROOT/"scripts/http3-buffer-lab/isolated/nginx"
    for file in inputs["source_sha256"]:
        copyfile(script/file, tmp_path/file)
    assert lab.verify_build(receipt, tmp_path) == lab.joint.digest(receipt)
    with (tmp_path/"config").open("a") as changed:
        changed.write("changed")
    with pytest.raises(ValueError, match="source"):
        lab.verify_build(receipt, tmp_path)
    assert len(inputs["packages"]) == 28
    assert inputs["spool_control"]["request_sizes"][-1] == 147456
    old, corrected = inputs["spool_control"]["attempts"]
    assert old["permission_denied"] == 1 and old["statuses"][-1] == 500
    assert not corrected["permission_denied"] and corrected["statuses"] == [200]*5
    assert all(r["root_mode"] == "0o700" and r["remaining"] == 0 for r in (old, corrected))
    graceful, closed = inputs["closing_control"]["attempts"]
    assert graceful["after"][0] == 8 and closed["after"][0] == 7
    assert not graceful["peername_errno"] and closed["peername_errno"] == 107
