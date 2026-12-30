"""Never turn sparse or missing pairs into a qualified comparison."""
import random
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import summarize_http3_upload_study as study
    return study


def test_predeclared_block_order_and_complete_denominator(study):
    generator = random.Random(20261229)
    first = ["ab", "ba"]*10
    reserve = ["ab", "ba"]*2
    generator.shuffle(first)
    generator.shuffle(reserve)
    assert tuple(first+reserve) == study.ORDER
    labels = study.labels()
    assert labels[:2] == ["repeat-1/optimized", "repeat-2/optimized"]
    assert len(labels) == len(set(labels)) == 42
    for n, pair in enumerate(first):
        arms = ["optimized" if arm == "a" else "fixed" for arm in pair]
        assert labels[2+2*n:4+2*n] == [f"pair-{n+1:02}/{a}" for a in arms]


def test_paired_ratios_not_pooled_or_crossed(study):
    # Median ratio is 1.02 despite one very large reversal.
    values = [(i, i*1.02) for i in range(1, 20)]+[(200, 10)]
    data = study.effects(values)
    assert data["b_over_a"]["median"] == pytest.approx(1.02)
    assert data["increased"] == 19
    assert data["b_over_a"]["confidence_interval"] == pytest.approx([1.02, 1.02])
    assert study.effects(values[:-1])["b_over_a"] is None
    assert study.effects([(1, 2)]*19+[(None, 1)])["b_over_a"] is None


def test_failure_or_insufficient_precision_cannot_report_a_clean_direction(study):
    assert study.direction(None, True) == "INSUFFICIENT"
    assert study.direction(study.effects([(1, 1.1)]*20)["b_over_a"], True) == "HIGHER"
    assert study.direction(study.effects([(1, 0.99)]*20)["b_over_a"], True) == "LOWER"
    assert study.direction(study.effects([(1, 1)]*20)["b_over_a"], True) == "UNRESOLVED"
    assert study.direction(study.effects([(1, 1.1)]*20)["b_over_a"], False) == "FAILED_CHECKS"


def test_order_swaps_duplicate_guests_and_missing_receipts_block(study):
    names = study.labels()
    reports = {name: {"interval": {"start_ns": i*10, "end_ns": i*10+8}, "inputs": {"same": 1},
                      "source_run_sha256": f"{i:064x}", "trace": {"fixed": name.endswith("/fixed")}}
               for i, name in enumerate(names)}
    study.check_sequence(reports)
    for variant in (dict(list(reports.items())[:-1]), dict(reversed(list(reports.items())))):
        with pytest.raises(ValueError):
            study.check_sequence(variant)
    for field in ("interval", "source_run_sha256", "inputs", "trace"):
        bad = dict(reports)
        bad[names[3]] = {**reports[names[3]], field: reports[names[2]][field] if field != "inputs" else {"new": 0}}
        with pytest.raises(ValueError):
            study.check_sequence(bad)


def test_reset_results_cannot_pass_as_counted_controls(study):
    with pytest.raises(ValueError):
        study.check_sequence({})


def test_short_samples_get_points_without_false_precision(study):
    delta = study.effects([(1.0, 2.0), (4.0, 6.0)])
    assert delta["median_ratio"] == 1.75 and delta["median_difference"] == 1.5
    assert delta["pairs"] == 2 and delta["b_over_a"] is None and delta["b_minus_a"] is None
    assert study.effects([(1.0, 0.9), (None, 2.0)])["median_ratio"] is None


def test_checkpoint_stops_at_first_unfinished_guest_and_preserves_attempts(study):
    prefix = study.labels()[:5]
    start = study.schedule(set(prefix), partial=True)
    assert start["order"] == prefix and start["counted"] == [1]
    assert start["next"] == study.labels()[5] and not start["complete"]
    with pytest.raises(ValueError):
        study.schedule(set(prefix))
    with pytest.raises(ValueError):
        study.schedule(set(prefix)-{prefix[2]}, partial=True)
    with pytest.raises(ValueError):
        study.schedule(set(prefix)|{"pair-24/fixed"}, partial=True)
    with pytest.raises(ValueError):
        study.schedule(set(study.labels(21)))
    done = study.schedule(set(study.labels(21)), excluded={5})
    assert done["order"] == study.labels(21) and 5 not in done["counted"] and done["counted"][-1] == 21
    assert done["complete"] and done["next"] is None


def test_no_retrospective_reserve_without_an_independent_fault(study, tmp_path):
    keys = study.labels()
    with pytest.raises(ValueError):
        study.schedule(set(keys), excluded={21})
    with pytest.raises(ValueError):
        study.schedule(set(keys), excluded={0}, partial=True)
    with pytest.raises(ValueError):
        study.exclusions(tmp_path, {1: {"category": "latency"}})
    with pytest.raises(ValueError):
        study.exclusions(tmp_path, {1: {"category": "workload_error"}})
    assert study.exclusions(tmp_path, {}) == set()


def test_prior_sign_flips_require_matched_omission_and_enough_uploads(study):
    left = {"latency_ms": {"p95": 82}, "leave_one_window_out_p95_ms": [80, 81, 83, 82, 82, 83]}
    right = {"latency_ms": {"p95": 84}, "leave_one_window_out_p95_ms": [86, 81, 82, 81, 85, 88]}
    assert study.sensitivity(left, right) == {"delta_ms": [6, 0, -1, -1, 3, 5], "reversals": 2}
    short = {**left, "leave_one_window_out_p95_ms": [None]*4}
    assert study.sensitivity(short, short) is None
    with pytest.raises(ValueError):
        study.sensitivity(left, short)


def test_subgroup_points_are_ordered_and_protocol_specific(study):
    def block(number):
        return {"order": study.ORDER[number-1],
                "lanes": {lane: {"a": {"p50": 40, "p95": 70, "mean": 44},
                                 "b": {"p50": 39, "p95": 71 if lane == "h2" else 69, "mean": 42},
                                 "matched": {"phases_ms": {"backhaul_tls": {"mean": 0.2}}},
                                 "omission": None} for lane in study.LANES}}

    inputs = [block(i) for i in range(1, 21)]
    result = study.lane_effects(inputs, "h2", True)
    assert result["direction"] == "HIGHER"
    assert result["p95"]["median_difference"] == 1 and result["p50"]["median_difference"] == -1
    assert result["order_p95"]["ba"]["pairs"] == 10 and result["order_p95"]["ab"]["b_minus_a"] is None
    assert result["median_paired_mean_change_ms"]["backhaul_tls"] == 0.2
    assert study.lane_effects(inputs, "h3", True)["direction"] == "LOWER"
    assert study.lane_effects(inputs, "h2", False)["direction"] == "FAILED_CHECKS"
    assert study.lane_effects(inputs[:2], "h2", True)["direction"] == "INSUFFICIENT"


def test_diagnostic_summary_cannot_hide_a_failed_screen_or_an_unpinned_archive(study, tmp_path):
    assert study.diag.status({study.diag.DURATION_GATE: False, "delivery": False})["diagnostic_failures"]
    with pytest.raises(ValueError, match="mismatch"):
        study.verify_files(tmp_path, {"run.json": "wrong"})
    (tmp_path/"run.json").write_bytes(b"12345")
    with pytest.raises(ValueError, match="mismatch"):
        study.verify_files(tmp_path, {"run.json": "wrong"})
    expected = {"run.json": study.p.joint.digest(tmp_path/"run.json")}
    study.verify_files(tmp_path, expected)
    (tmp_path/"alias").symlink_to(tmp_path/"run.json")
    with pytest.raises(ValueError, match="mismatch"):
        study.verify_files(tmp_path, expected)


def test_exposure_compares_within_guest_and_keeps_missing_counts(study):
    def group(exposed, rest):
        return {"high": {"count": int(exposed is not None), "mean": exposed},
                "low": {"count": 239, "mean": rest},
                "unknown": {"count": int(exposed is None)}}

    counts = study.exposure([group(90, 70), group(120, 130), group(None, 42)])
    assert counts["high"] == 2 and counts["low"] == 717 and counts["unknown"] == 1
    assert counts["guest_pairs"] == 2 and counts["median_mean_gap_ms"] == 5
    assert study.exposure([group(None, 42)])["median_mean_gap_ms"] is None


def test_earlier_results_are_recounted_outside_the_twenty_pairs(study, monkeypatch):
    import json
    path = study.diag.qualification.REFERENCE
    data = json.loads(path.read_bytes())
    # Exercise full-run validation with a tiny fixture by rejecting MCP before reading files.
    with pytest.raises(ValueError, match="unmatched full"):
        study.full_runs(path.with_suffix(""), data, (("c/fixed", "d/fixed"),))
    with pytest.raises(ValueError, match="unmatched full"):
        study.full_runs(path.with_suffix(""), data, (("b1/fixed", "a1/optimized"),))
    assert study.trial_report({}, {}, {"counted": [], "complete": False})["status"] == "INCOMPLETE"


def test_timer_aggregates_weight_each_block_once(study):
    def block(n, value):
        result = {"host": {"quiet": {"count": n, "mean": value}}}
        return {"lanes": {"h3": {"matched": {"timer_strata_ms": result}}}}

    blocks = [block(10, -0.3), block(100, 1.2), block(0, None)]
    data = study.timer_contrasts(blocks, "h3")
    cell = data["host"]["quiet"]
    assert cell["targets"] == 110 and cell["blocks"] == 2
    assert cell["median_mean_delta_ms"] == pytest.approx(0.45)


def test_kept_workload_failure_blocks_clean_verdict_without_dropping_uploads(study):
    checks = {"delivery": False, study.diag.DURATION_GATE: False, "completed_with_verified_tls": False}
    counts = {"measured_offered": 44042, "measured_ok": 44039, "invalid_successes": 0,
              "all_unexpected": 3, "all_failures": {"h2/short/client_queue_full/0": 1,
              "h2/short/schedule_miss/0": 1, "h3/short/schedule_miss/0": 1}}
    prefix = {"repeat-1/optimized": {**study.diag.status(checks), **counts, "clean": True}}
    result = study.trial_report(prefix, {}, {"counted": [], "complete": False})
    assert result["status"] == "FAILED_CHECKS" and result["failed_guests"] == list(prefix)
    assert result["delivery"]["measured_ok"] == 44039
    assert result["delivery"]["measured_offered"] == 44042
    assert result["effects_ms"]["h3"]["direction"] == "FAILED_CHECKS"


def test_delivery_audit_reconciles_failures_without_treating_local_misses_as_tls_success(study):
    outcomes = {"all_failures": {"h3/short/schedule_miss/0": 1}, "all_unexpected": 1, "invalid_successes": 0}
    misses = {"count": 1, "examples": [{"lane": "h3", "op": "short", "outcome": "schedule_miss", "sent": False}]}
    assert study.local_short_only(outcomes, misses)
    for row in ({"sent": True}, {"op": "upload"}, {"lane": "h2"}, {"outcome": "client_queue_full"}):
        assert not study.local_short_only(outcomes, {"count": 1, "examples": [misses["examples"][0] | row]})
    assert not study.local_short_only(outcomes | {"invalid_successes": 1}, misses)
    assert not study.local_short_only(outcomes | {"all_unexpected": 2}, misses)
    assert not study.local_short_only(outcomes, {"count": 1, "examples": []})
