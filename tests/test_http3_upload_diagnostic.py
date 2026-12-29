"""The shorter upload diagnostic is explicitly ineligible for P04."""
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def diag(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import http3_upload_diagnostic as diag
    return diag


def profile(diag, fixed):
    return {
        "upload_diagnostic": "fixed" if fixed else "control",
        "workload": {**diag.expected_workload()},
        "queue_changes": {"fast": True},
        **({"queue_survey": {"step_ns": 20_291_667, "profile": "periodic"}} if fixed else {}),
    }


@pytest.mark.parametrize("fixed", [True, False])
def test_requires_exact_timing_arm_and_unmodified_load(diag, fixed):
    raw = profile(diag, fixed)
    assert diag.identify(raw) == fixed
    for field, value in (("warmup_s", 2), ("measure_s", 1800), ("sample_s", 2), ("upload_bytes", 1024),
                         ("injected_packet_loss", 0.75), ("sse_per_lane", 0), ("upload_interval_s", 6)):
        bad = deepcopy(raw)
        bad["workload"][field] = value
        with pytest.raises(ValueError):
            diag.identify(bad)
    for override in ({"queue_changes": {"fast": False}}, {"mcp_discovery": {}},
                     {"upload_diagnostic": "control" if fixed else "fixed"}):
        with pytest.raises(ValueError):
            diag.identify(raw | override)
    if fixed:
        with pytest.raises(ValueError):
            diag.identify(raw | {"queue_survey": {"step_ns": 33, "profile": "periodic"}})


def test_duration_failure_stays_visible_in_every_diagnostic(diag):
    checks = {"sustained_rss_and_offered_work": False, "queue_limits": True}
    kept = diag.status(checks)
    assert kept["managed_p04"] == "INELIGIBLE"
    assert kept["failed_checks"] == ["sustained_rss_and_offered_work"]
    assert not kept["diagnostic_failures"] and not checks["sustained_rss_and_offered_work"]
    checks["queue_limits"] = False
    assert diag.status(checks)["diagnostic_failures"] == ["queue_limits"]
    checks["sustained_rss_and_offered_work"] = True
    with pytest.raises(ValueError):
        diag.status(checks)


def test_diagnostic_archive_is_exact_and_writes_once(diag, tmp_path):
    trial = {"uploads": [{"index": 1}], "environment": {"mask": 1}}
    a = tmp_path/"a.json.gz"
    b = tmp_path/"b.json.gz"
    diag.save(a, trial)
    diag.save(b, trial)
    assert a.read_bytes() == b.read_bytes() and diag.read(a) == trial
    with pytest.raises(FileExistsError):
        diag.save(a, {})


def test_twenty_minute_diagnostic_rss_is_separate_and_checks_gaps(diag):
    mib = 1024**2
    rows = [{"elapsed_s": t, "roles": {r: [{"rss_bytes": 10*mib}] for r in diag.p.joint.COMPONENTS}}
            for t in range(0, 1510, 5)]
    assert diag.p.dispatch.baseline.policy.resources(rows, 300, 1500, 100)["status"] == "insufficient_duration"
    memory = diag.memory(rows)
    assert memory["passed"] and memory["bin_samples"] == [60]*4
    assert memory["roles"]["sum"]["first"] == 40*mib
    assert not diag.memory(rows[:135]+rows[138:])["passed"]
    assert not diag.memory([])["passed"]
    rows[0]["roles"] = {}
    assert diag.memory(rows)["passed"]
    for row in rows[240:]:
        row["roles"]["edge"][0]["rss_bytes"] += 6*mib
        row["roles"]["app"][0]["rss_bytes"] += 5*mib
    memory = diag.memory(rows)
    assert memory["roles"]["edge"]["passed"] and memory["roles"]["app"]["passed"]
    assert not memory["passed"] and not memory["roles"]["sum"]["passed"]


def test_collection_cli_preserves_adverse_results_and_blocks_continuation(diag, tmp_path, monkeypatch):
    def replay(path):
        assert path == tmp_path
        return {"diagnostic_failures": ["queue_limits"], "managed_p04": "INELIGIBLE"}

    monkeypatch.setattr(diag, "collect", replay)
    out = tmp_path/"a.json.gz"
    assert diag.main([str(tmp_path), str(out)]) == 1
    assert diag.read(out) == replay(tmp_path)
    with pytest.raises(FileExistsError):
        diag.main([str(tmp_path), str(out)])


def test_json_integer_histogram_keys_verify_byte_for_byte(diag, tmp_path, monkeypatch):
    trial = {"managed_p04": "INELIGIBLE", "diagnostic_failures": [],
             "status": {200: 240}, "poll_counts": {2: 1, 12: 3}}
    monkeypatch.setattr(diag, "collect", lambda raw: trial)
    out = tmp_path/"valid.json.gz"
    assert diag.main([str(tmp_path), str(out)]) == 0
    assert diag.read(out)["status"] == {"200": 240}
    original = diag.save
    monkeypatch.setattr(diag, "save", lambda path, record: original(path, {**record, "status": {200: 239}}))
    with pytest.raises(ValueError, match="changed"):
        diag.main([str(tmp_path), str(tmp_path/"invalid.json.gz")])
