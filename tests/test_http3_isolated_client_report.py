"""The short dispatch and upload decisions remain independent of P04."""
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT/"benchmarks/results/2026-12-30-http3-isolated-client"


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import summarize_http3_isolated_client
    return summarize_http3_isolated_client


def test_paired_percentile_and_elapsed_clock_sensitivity(report):
    old = report.previous()
    first = report.paired(old)
    assert first["h2"]["worker"]["median_ratio"] == pytest.approx(0.9672, abs=0.0001)
    assert first["h3"]["worker"]["median_ratio"] == pytest.approx(1.0037, abs=0.0001)
    for lane in first.values():
        assert lane["due_to_finish"]["pairs"] == 20
        assert lane["worker"]["b_over_a"]["confidence_interval"][0] < 1
        assert lane["worker"]["b_over_a"]["confidence_interval"][1] > 1
    bad = deepcopy(old)
    bad["blocks"][0]["a"], bad["blocks"][0]["b"] = bad["blocks"][0]["b"], bad["blocks"][0]["a"]
    with pytest.raises(ValueError):
        report.paired(bad)


def test_unresolved_latency_or_non_short_failures_are_visible(report):
    shared = report.shared_audit()
    old = report.previous()
    assert shared["overall"]["attribution"]["misses"] == 36
    assert report.check_counts(shared, old)["status"] == "FAILED_CHECKS"
    for field in ("measured_ok", "invalid_successes", "all_unexpected"):
        bad = deepcopy(shared)
        bad["guests"]["repeat-1/optimized"]["outcomes"][field] += 1
        with pytest.raises(ValueError):
            report.check_counts(bad, old)
    broken = deepcopy(shared)
    broken["guests"]["pair-03/optimized"]["misses"].pop()
    with pytest.raises(ValueError):
        report.check_counts(broken, old)


def test_partial_execution_can_never_show_verified_success(report):
    assert report.verdict(False, "COMPLETE", "PASS") == "INCOMPLETE"
    assert report.verdict(True, "COMPLETE", "PASS") == "COMPLETE"
    assert report.verdict(True, "FAILED_CHECKS", "PASS") == "FAILED_CHECKS"
    assert report.verdict(True, "COMPLETE", "FAILED_CHECKS") == "FAILED_CHECKS"


def test_comparison_counts_only_complete_matching_guests(report):
    prior = report.shared_audit()["overall"]
    assert report.compare(prior, prior)["short_misses_delta"] == 0
    bad = deepcopy(prior)
    bad["lanes"]["h2"]["scheduled"] -= 1
    with pytest.raises(ValueError):
        report.compare(prior, bad)
