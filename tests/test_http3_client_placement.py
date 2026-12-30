"""The fifth vCPU is a different topology. No four-CPU or missing trace can pass."""
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/"benchmarks/results/2026-12-30-http3-isolated-client"
A = DATA/"preflight/a/optimized-smoke"


@pytest.fixture
def placement(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import http3_client_placement as placement
    return placement


def test_all_phases_and_full_thread_groups_are_covered(placement):
    run = placement.p.read(A/"run.json")
    rows = placement.p.buffers.load_prefixed(A, "dispatch-vm")
    events = placement.p.buffers.load_prefixed(A, "sustained")
    observed = placement.audit(run, rows, events)
    assert observed["passed"] and observed["observations"] >= 20 and observed["startups"] == 8
    assert observed["max_gap_ns"] <= 2_000_000_000
    assert observed["client_cpu"] == 4 and observed["sampler_cpu"] == 0
    assert observed["four_cpu_compatible"] is False
    for role in ("client", "sampler", "engine", "app", "edge", "nginx", "heartbeat"):
        for bad in ([], [1, 16], [8, 2]):
            masks = deepcopy(rows)
            next(r[6] for r in reversed(masks) if len(r) == 7)[role] = bad
            assert not placement.audit(run, masks, events)["passed"]
    assert not placement.audit(run, rows[:10], events)["passed"]
    assert not placement.audit(run, [r for r in rows if len(r) != 7], events)["passed"]


def test_startup_or_role_mismatch_blocks(placement):
    run = placement.p.read(A/"run.json")
    rows = placement.p.buffers.load_prefixed(A, "dispatch-vm")
    events = placement.p.buffers.load_prefixed(A, "sustained")
    dispatch = run["dispatch"]
    for key, val in (("edge", [0]), ("app", [3]), ("other", [4]), ("engine", [2]), ("client", [0]),
                     ("client_start_masks", {}), ("client_start_masks", {**dispatch["client_start_masks"],
                                                                        "sustained": [16, 1]})):
        changed = {**run, "dispatch": {**dispatch, key: val}}
        assert not placement.audit(changed, rows, events)["passed"]


def test_preflight_is_distinct_and_legacy_incompatible(placement):
    import http3_upload_diagnostic as diagnostic

    for folder in (A, DATA/"preflight/b/fixed-smoke"):
        entry = placement.preflight(folder)
        assert entry["placement"]["passed"]
        assert entry["four_cpu_mismatches"] == ["placement", "private_guest", "whole_run_masks"]
        assert entry["managed_p04"] == "INELIGIBLE"
        assert not entry["failed_checks"]
        with pytest.raises(ValueError):
            diagnostic.collect(folder, isolate_client=True)
    other = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload/qualification/a/optimized-smoke"
    with pytest.raises(ValueError):
        placement.preflight(other)


def test_required_preflights_and_provenance(placement):
    report = placement.preflights(DATA)
    assert report["status"] == "PASS"
    assert report["go_enabled_by_default"] is report["managed_p04_credit"] is False
    assert report["release"] == "BLOCKED"
    assert sum(len(r["files"]) for r in report["trials"].values()) == 89
    assert report["trials"]["a/optimized-smoke"]["outcomes"]["measured_ok"] == 732
    assert report["trials"]["b/fixed-smoke"]["outcomes"]["measured_ok"] == 728


def test_old_archives_cannot_be_passed_as_isolated(placement):
    import http3_upload_diagnostic as diagnostic
    import summarize_http3_upload_study as study

    legacy = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload/diagnostic/repeat-1/optimized.json.gz"
    row = diagnostic.read(legacy)
    assert study.correct_lab(row, isolate_client=False)
    assert not study.correct_lab(row, isolate_client=True)
    row["inputs"].update(revision=placement.REVISION, build_sha256=placement.BUILD,
                         isolation_sha256=placement.ISOLATION)
    assert not study.correct_lab(row, isolate_client=True)
    assert not study.correct_lab(row, isolate_client=False)
