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


def test_every_clock_neighborhood_uses_the_same_scheduled_shorts(report):
    shared = report.shared_audit()
    clocks = report.verified(HERE/"shared-clocks.json", report.SHARED_CLOCKS)
    totals = report.check_clocks(clocks, shared)
    assert totals["timers"]["engine_loop"]["missed"] == {"below": 2, "late": 34}
    assert totals["host_gaps"]["completed_inside"] == 42
    for field in ("archive_sha256", "source_run_sha256"):
        other = deepcopy(clocks)
        other["guests"]["pair-01/fixed"][field] = "0"*64
        with pytest.raises(ValueError):
            report.check_clocks(other, shared)
    for key in ("scheduled", "missed"):
        other = deepcopy(clocks)
        other["guests"]["pair-01/fixed"]["timers"]["host"][key]["below"] = 999
        other["summary"] = report.context.totals(other["guests"])
        with pytest.raises(ValueError):
            report.check_clocks(other, shared)
    other = deepcopy(clocks)
    other["summary"]["host_gaps"]["completed_inside"] += 1
    with pytest.raises(ValueError):
        report.check_clocks(other, shared)


def test_comparison_counts_only_complete_matching_guests(report):
    prior = report.shared_audit()["overall"]
    assert report.compare(prior, prior)["short_misses_delta"] == 0
    bad = deepcopy(prior)
    bad["lanes"]["h2"]["scheduled"] -= 1
    with pytest.raises(ValueError):
        report.compare(prior, bad)


def test_host_views_reconcile_each_neighbor_with_the_offer_census(report):
    old = report.shared_audit()
    host = report.verified(HERE/"shared-host.json", report.SHARED_HOST)
    assert report.check_host(host, old)["previous"]["lt16"]["offered"] == 745426
    for key in ("previous", "next", "stable_previous", "stable_next"):
        bad = deepcopy(host)
        bad["guests"]["pair-01/fixed"][key]["lt16"]["client_queue_full"] += 1
        bad["overall"] = report.host.total(bad["guests"])
        with pytest.raises(ValueError):
            report.check_host(bad, old)
    for field in ("archive_sha256", "invalid_clock"):
        bad = deepcopy(host)
        bad["guests"]["pair-01/fixed"][field] = 0
        with pytest.raises(ValueError):
            report.check_host(bad, old)
    for change in ("isolated", "arms", "overall"):
        bad = deepcopy(host)
        bad[change] = True
        with pytest.raises(ValueError):
            report.check_host(bad, old)


def test_series_pin_requires_exact_inputs(report, tmp_path):
    root = tmp_path/"results"
    labels = report.study.labels()
    files = [root/"diagnostic"/(name+".json.gz") for name in labels]
    files.extend(root/("isolated-"+tag+".json") for tag in ("clocks", "host", "shorts"))
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.relative_to(root).as_posix().encode())
    expected = report.study.diag.POLICY.sha_table({
        path.relative_to(root).as_posix(): report.p.joint.digest(path) for path in files})
    assert report.series_digest(root) == expected
    with pytest.raises(ValueError):
        report.verify_series(root, "0"*64)
    assert report.verify_series(root, expected) == expected
    extra = root/"diagnostic"/"pair-33"/"extra.txt"
    extra.parent.mkdir()
    extra.touch()
    with pytest.raises(ValueError):
        report.series_digest(root)
    extra.unlink()
    for path in (files[0], files[-1]):
        data = path.read_bytes()
        path.write_bytes(data+b"x")
        with pytest.raises(ValueError):
            report.verify_series(root, expected)
        path.unlink()
        with pytest.raises(ValueError):
            report.series_digest(root)
        path.write_bytes(data)


def test_retained_first_16_guests_preserve_misses_and_never_qualify(report, tmp_path):
    import shutil

    saved = report.verified(HERE / "observed-16.json", "a04105095a7bd854f4212820cba1672eec87b31d7042f060b1efb8c56ee8868e")
    d = saved["diagnostic"]
    assert saved["status"] == "INCOMPLETE" and d["status"] == "FAILED_CHECKS"
    assert saved["release"] == "BLOCKED" and not saved["managed_p04_credit"] and not saved["go_enabled_by_default"]
    assert len(d["blocks"]) == 7 and len(d["schedule"]["order"]) == 16
    assert d["schedule"]["next"] == "pair-08/optimized"
    assert d["delivery"] == {"measured_offered": 699027, "measured_ok": 698980,
                             "invalid_successes": 0, "all_unexpected": 47}
    assert d["failed_guests"] == ["pair-01/optimized"]
    assert d["guests"]["pair-01/optimized"]["all_failures"] == {
        "h2/short/client_queue_full/0": 15, "h3/short/client_queue_full/0": 30,
        "h2/short/schedule_miss/0": 1, "h3/short/schedule_miss/0": 1,
    }
    assert saved["placement"]["mismatches"] == 0 and saved["placement"]["audits"] == 24017
    # Reconstruct this prefix even if a later run adds the remaining pairs.
    shutil.copyfile(HERE / "preflight.json", tmp_path / "preflight.json")
    shutil.copytree(HERE / "preflight", tmp_path / "preflight")
    for label in d["schedule"]["order"]:
        path = Path("diagnostic") / (label + ".json.gz")
        (tmp_path / path).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(HERE / path, tmp_path / path)
    assert report.summarize(tmp_path, partial=True) == saved
