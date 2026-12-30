"""Reconcile the upload endpoint, scheduling and block-level inference."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT/"benchmarks/results/2026-12-29-http3-periodic-proof"


@pytest.fixture
def trace(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import http3_upload_trace as trace
    return trace


@pytest.fixture(scope="module")
def frozen():
    return json.loads(HISTORY.with_suffix(".json").read_bytes())["trials"]


@pytest.fixture
def source(trace, tmp_path_factory):
    cache = tmp_path_factory.getbasetemp()/"b1.json"
    if not cache.exists():
        receipt = trace.extract(HISTORY/"b1/fixed")
        cache.write_text(json.dumps(receipt))
    return json.loads(cache.read_bytes())


def test_worker_p95_matches_frozen_groups_without_wake_lag(trace, source, frozen):
    result = trace.describe(source)
    old = frozen["b1/fixed"]
    for lane in ("h2", "h3"):
        row = result["lanes"][lane]
        assert row["offered"] == row["success"] == row["reused"] == 360
        assert row["latency_ms"]["p95"] == old["lanes"][lane]["upload"]["latency_ms"]["p95"]
        assert row["latency_ms"]["p99"] is None
        assert row["phases_ms"]["managed_exchange"]["p95"] > 60
        assert sum(v["count"] for v in row["phase_quarters"]) == 360
        assert len(row["leave_one_window_out_p95_ms"]) == 6
    assert result["shared_top_five_percent"] == 11
    assert result["common_targets"] == 360


@pytest.mark.parametrize("error", ["missing", "duplicate", "phase", "missing_timer", "wrong_group", "swap"])
def test_torn_timing_evidence_is_rejected(trace, source, error):
    r = source["uploads"][170]
    if error == "missing":
        source["uploads"].pop()
    if error == "duplicate":
        source["uploads"][-1] = r
    if error == "phase":
        r["dispatch_ns"]["span"][6] = r["dispatch_ns"]["span"][5]-1
    if error == "missing_timer":
        source["contexts"].pop()
    if error == "wrong_group":
        r["group"] = "another"
    if error == "swap":
        r["lane"] = "h2" if r["lane"] == "h3" else "h3"
    with pytest.raises(ValueError):
        trace.describe(source)


def test_an_unsuccessful_upload_is_retained(trace, source):
    bad = next(r for r in source["uploads"] if 400 < r["start_s"] < 800)
    bad["outcome"] = "upload_integrity"
    result = trace.describe(source)
    lane = result["lanes"][bad["lane"]]
    assert (lane["offered"], lane["success"], lane["failures"]) == (360, 359, {"upload_integrity": 1})
    assert not result["clean"]


def test_timing_window_does_not_depend_on_request_completion(trace):
    due = 10**10
    sample = trace.turns([(due - 10_000_001, 101), (due - 10_000_000, 1), (due + 78_000_000, 8),
                          (due + 90_000_000, 21)])
    assert sample(due) == 8
    assert sample(due*2) is None


def test_percentile_bootstrap_unit_is_the_entire_paired_block(trace):
    blocks = [1.0]*19
    assert trace.interval(blocks) is None
    assert trace.interval([1.03]*20) == {"median": 1.03, "confidence_interval": [1.03, 1.03]}
    assert trace.interval([0.96]*10+[1.04]*10)["confidence_interval"] == [0.96, 1.04]
    with pytest.raises(ValueError):
        trace.interval([1.0]*21)


def test_actual_periodic_dumps_are_distinct_from_the_planned_phase(trace, source):
    fixed = source["fixed_at_due"]
    assert len(fixed) == len(source["contexts"]) and 0 < sum(fixed) < len(fixed)
    latency = trace.describe(source)["lanes"]["h2"]
    overlap = latency["target_context_ms"]["fixed"]
    assert sum(r["count"] for r in overlap.values()) == 360
    assert overlap["unknown"]["count"] == 0
    source["fixed"] = False
    with pytest.raises(ValueError):
        trace.describe(source)
    source["fixed_at_due"] = None
    control = trace.describe(source)
    assert control["lanes"]["h2"]["target_context_ms"]["fixed"]["unknown"]["count"] == 360


def test_paired_targets_match_offsets_and_keep_one_sided_outcomes(trace, source):
    from copy import deepcopy
    other = deepcopy(source)
    other["epoch_ns"] += 3
    for context in other["contexts"]:
        context[0] += 3
    for r in other["uploads"]:
        r["dispatch_ns"]["due"] += 3
    first = next(r for r in other["uploads"] if r["lane"] == "h3" and 300 < r["start_s"] < 500)
    first["outcome"] = "upload_integrity"
    slots = trace.paired_targets(source, other, "h3")
    assert (slots["matched_success"], slots["a_success_only"], slots["b_success_only"]) == (359, 1, 0)
    assert slots["worker_ms"]["mean"] == 0 and slots["phases_ms"]["backhaul_tls"]["mean"] == 0
    assert slots["above_a_p95"] == 18
    assert trace.paired_targets(source, other, "h2")["matched_success"] == 360


def test_disjoint_request_phases_reconstruct_worker_time(trace, source):
    row = source["uploads"][242]
    times = row["dispatch_ns"]
    phases = trace.phases(row)
    assert sum(phases.values()) == pytest.approx((times["end"]-times["start"])/1e6)
    assert phases["prepare"] == (times["send"]-times["start"])/1e6
    assert phases["to_edge"] == (times["span"][0]-times["send"])/1e6
    assert phases["backhaul_tls"] == (times["span"][3]-times["span"][2])/1e6
    assert phases["managed_exchange"] == (times["span"][6]-times["span"][5])/1e6


def test_matched_timers_preserve_every_delta_and_the_unobserved_category(trace):
    levels = [(1, 2), (5_000_000, 3), (4, 6_000_000), (7_000_000, 9_000_000), (None, 8)]
    a, b = ({"epoch_ns": i, "contexts": [[n+i, 0, pair[i], 0, 0] for n, pair in enumerate(levels)]}
            for i in range(2))
    result = trace.matched_timers(a, b, {i: i-2 for i in range(5)})
    assert [result["guest"][k]["mean"] for k in ("quiet", "a_only", "b_only", "both", "unknown")] == [-2, -1, 0, 1, 2]
    assert result["loop"]["quiet"] == {"count": 5, "mean": 0}
    assert result["host"]["both"] == {"count": 0, "mean": None}
    b["contexts"].pop()
    with pytest.raises(ValueError, match="timer"):
        trace.matched_timers(a, b, {i: i-2 for i in range(5)})


def test_count_above_uses_the_observed_rank_before_display_rounding(trace):
    # 54.01445 ms displays as 54.014 ms. A tie at the rank is not an exceedance.
    left = [40]*189+[54.01445]+[60]*10
    assert trace.above_p95(left, [54.0144, 54.01445, 54.01446]) == 1
    assert trace.above_p95(left, left) == 10
    assert trace.above_p95(left[:-1], left) is None
