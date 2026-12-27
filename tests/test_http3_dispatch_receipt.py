"""Replay tests for local scheduling, cross-process spans and admission pressure."""
import importlib
from pathlib import Path

import pytest


@pytest.fixture
def timing(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("http3_dispatch_analysis")


def trace():
    # Reading the edge headers and writing the ASGI body can overlap.
    d = {"due": 1, "wake": 2, "start": 3, "send": 4, "receive": 21, "body": 71, "end": 72,
             "span": [5, 6, 7, 10, 11, 12, 13, 14, 19]}
    return d, [11, 15, 16, 17, 22, 123, 0], [5, 20, 69]


def test_additive_path_keeps_header_and_body_subspans_out_of_the_total(timing):
    d, engine, edge = trace()
    ticks, extra = timing.timeline(d, engine, edge)
    phases = timing.durations(d["start"], ticks)
    assert sum(phases.values()) == 69
    assert phases["backhaul_tls"] == 3 and phases["private_body"] == 52
    assert extra["edge_read"] == 49 and extra["client_after_headers"] == 50
    assert timing.phase_at(17, ticks) == "private_body"
    assert timing.phase_at(69, ticks) == "client_body"
    del d["span"]
    with pytest.raises(ValueError):
        timing.timeline(d, engine, edge)
    control, _ = timing.timeline(d, None, None)
    assert sum(timing.durations(3, control).values()) == 69 and "private_body" not in control


def test_reject_reordered_or_misjoined_probes(timing):
    d, engine, edge = trace()
    for i, bad in [(0, 12), (2, 8), (4, 9), (5, -1), (6, 2)]:
        with pytest.raises(ValueError):
            timing.timeline(d, engine[:i]+[bad]+engine[i+1:], edge)
    with pytest.raises(ValueError):
        timing.timeline(d, engine, [6, 20, 69])
    with pytest.raises(ValueError):
        timing.timeline(d, engine, [5, 20, 80])
    with pytest.raises(ValueError):
        timing.timeline(d, None, None)


def test_attribution_is_half_open_and_does_not_count_repeated_workers_twice(timing):
    workers = [
        (33, 38, {"send": 35, "wait": 38}),
        (34, 41, {"send": 35, "wait": 41}),
        (40, 50, {"send": 45, "wait": 50}),
    ]
    result, seen = timing.occupancy([40, 38, 38], workers, 2)
    assert result == {"visible": {"1": 2, "2": 1}, "at_limit": 1, "misses": 3,
                      "phase_hits": {"wait": 3, "send": 1}, "unique_workers": 2}
    assert seen == {1, 2}
    with pytest.raises(ValueError):
        timing.occupancy([40], workers, 1)


def short_schedule():
    rows = []
    for lane in ("h2", "h3"):
        for op, step in (("short", 100_000_000), ("upload", 5_000_000_000)):
            for offset in range(step, 5_000_000_001, step):
                due = offset + 50_000_000_000
                rows.append({"lane": lane, "op": op, "start_s": offset/1e9, "end_s": offset/1e9+0.002,
                                 "outcome": "client_queue_full", "dispatch_ns": {"due": due, "wake": due+2_000_000}})
    return rows


def test_every_tick_must_be_present_once_on_both_clocks_even_at_drain(timing):
    rows = short_schedule()
    assert timing.schedule_origin(rows, 5) == 50_000_000_000
    for bad in (rows[:-1], rows + rows[:1], rows[1:] + rows[1:2], [dict(rows[0], start_s=1)] + rows[1:]):
        with pytest.raises(ValueError):
            timing.schedule_origin(bad, 5)
    rows[0]["dispatch_ns"]["send"] = 5
    with pytest.raises(ValueError):
        timing.schedule_origin(rows, 5)


def test_sparse_tail_and_stall_classification(timing):
    result = timing.stats([2_000_000, 10_000_000])
    assert result["p50"] == 2 and result["max"] == 10 and result["p95"] is None
    assert timing.stats([])["mean"] is None
    assert timing.is_slow("short", 600_000_000)
    assert not timing.is_slow("short", 599_999_999)
    assert not timing.is_slow("upload", 4_999_999_999)
    assert timing.is_slow("upload", 5_000_000_000)


@pytest.fixture
def clocks(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("http3_dispatch_scheduling")


def test_clock_bounds_use_all_rounds_and_interpolate(clocks):
    start = [[x, x-100, x+2] for x in range(1000, 1060, 10)]
    end = [[x, x-104, x+2] for x in range(2000, 2060, 10)]
    convert, summary = clocks.calibration(start, end)
    assert summary["offset_change_ns"] == 4
    assert convert(1423) == 1526
    with pytest.raises(ValueError):
        clocks.calibration(start[:5], end)
    with pytest.raises(ValueError):
        clocks.calibration(start[:-1] + [[1050, 903, 1053]], end)


def test_thread_audit_rejects_one_unpinned_helper_and_missing_components(clocks):
    masks = {k: [7] for k in ("client", "app", "edge", "sampler")}
    masks["engine"] = [8, 8]
    assert clocks.placed(masks, "split")
    assert not clocks.placed({**masks, "engine": [8, 7]}, "split")
    assert not clocks.placed({**masks, "edge": []}, "split")
    assert not clocks.placed(masks, "shared")


def test_missed_ticks_are_not_filled_with_zeroes_in_the_timer_series(clocks):
    groups = clocks.timer_bins([(1, 1), (60_000_000, 40_000_000), (2_010_000_000, 1_950_000_000)], 0, 3)
    assert groups == [40_000_000, None, 1_950_000_000]
    assert clocks.indicators(groups, 20_000_000, [0, 2, 1]) == {
        "high_seconds": 2, "high_misses": 1, "low_seconds": 0, "low_misses": 0,
        "unknown_seconds": 1, "unknown_misses": 2, "high_or_adjacent_misses": 3,
    }
    with pytest.raises(ValueError):
        clocks.timer_bins([(5, 1), (4, 0)], 0, 3)


def test_counter_interpolation_marks_a_wait_close_to_the_threshold(clocks):
    rows = [[i * 500_000_000 + 250_000_000, 0, 0, i * 25_000_000, 0, 0] for i in range(6)]
    counter, ambiguous = clocks.counter_bins(rows, 500_000_000, 2)
    assert counter["engine_wait"] == [50_000_000, 50_000_000] and ambiguous == 2
    rows[3][3] = 0
    with pytest.raises(ValueError):
        clocks.counter_bins(rows, 500_000_000, 2)


def test_a_legacy_full_wake_can_have_only_a_lower_bound_on_visible_workers(timing):
    rows = [{"lane": "h3", "op": "short", "outcome": "ok", "start_s": 299.5, "end_s": 300.2},
            {"lane": "h3", "op": "short", "outcome": "client_queue_full", "start_s": 300., "end_s": 300.01},
            {"lane": "h3", "op": "short", "outcome": "schedule_miss", "start_s": 301., "end_s": 301.2},
            {"lane": "h3", "op": "short", "outcome": "client_queue_full", "start_s": 2100., "end_s": 2100.01}]
    result = timing.previous(rows)
    measured = result["measured"]
    assert measured["late"] == measured["queue_full"] == 1 and not measured["at_limit"]
    assert measured["groups"]["h3/short"]["occupancy"]["visible"] == {"1": 1}
    assert result["drain"]["queue_full"] == 1


def test_duplicate_or_missing_body_ids_are_not_counted(timing):
    d, engine, edge = trace()
    with pytest.raises(ValueError):
        timing.body_index([engine, engine])
    bodies = timing.body_index([engine]), {(5, 11): edge}
    timing.join(d, bodies)
    with pytest.raises(ValueError):
        timing.join(d, bodies)


@pytest.fixture
def receipt(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("summarize_http3_dispatch")


def test_a_single_miss_cannot_be_pooled_away(receipt):
    trials = {k: {"outcomes": {"all_unexpected": int(k == "split-1")}, "failed_checks": [],
                  "memory": {"passed": True}} for k in receipt.SERIES}
    result = receipt.verdict(trials, {"matched": True})
    assert result["experiment"] == "FAIL" and result["full_P04"] == "BLOCKED"
    trials["split-1"]["outcomes"]["all_unexpected"] = 0
    assert receipt.verdict(trials, {"matched": True})["experiment"] == "PASS"
    trials["split-1"]["failed_checks"] = ["placement"]
    assert receipt.verdict(trials, {"matched": True})["experiment"] == "INCOMPLETE_OR_FAILED"
    assert receipt.verdict(trials, {"matched": False})["experiment"] != "PASS"
    with pytest.raises(ValueError):
        receipt.verdict({"shared-1": trials["shared-1"]}, {"matched": True})


def test_uncounted_observer_files_invalidate_the_archive(receipt, tmp_path):
    (tmp_path / "unknown.jsonl").touch()
    with pytest.raises(ValueError):
        receipt.raw_hashes(tmp_path, {"raw_file_sha256": {}}, ())


def test_same_limit_gate_preserves_actual_outcomes_and_frozen_counts(receipt):
    groups = {"h2/short": {"outcomes_by_start": {"ok": 17999, "client_queue_full": 1},
                           "outcomes_by_due": {"ok": 17999, "client_queue_full": 1}}}
    assert not receipt.counts_ok(groups, 1800)
    for lane in ("h2", "h3"):
        for op, n in (("short", 18000), ("upload", 360)):
            groups.setdefault(lane+"/"+op, {"outcomes_by_start": {"ok": n}, "outcomes_by_due": {"ok": n}})
    assert receipt.counts_ok(groups, 1800)
    groups["h2/short"]["outcomes_by_due"]["ok"] = 17998
    assert not receipt.counts_ok(groups, 1800)


def test_same_tick_edge_reads_require_unique_causal_joins(timing):
    x, _, edge = trace()
    y = {**x, "span": [5, 8, 9, 10, 12, 13, 14, 15, 22], "receive": 24}
    alt = [5, 23, 70]
    events = [{"op": "short", "outcome": "ok", "dispatch_ns": d} for d in (y, x)]
    edges, collisions = timing.edge_index(events, [alt, edge])
    assert collisions == 1 and edges == {(5, 11): edge, (5, 12): alt}
    with pytest.raises(ValueError, match="ambiguous"):
        timing.edge_index(events, [alt, [5, 25, 68]])
    with pytest.raises(ValueError):
        timing.edge_index(events, [alt])


def test_socket_diagnostic_replays_pair_order_and_never_cherry_picks(receipt):
    import random

    pair = importlib.import_module("summarize_http3_socket_pairs")
    rng = random.Random(20261227)
    rows = []
    for i in range(12):
        flag = rng.getrandbits(1)
        rows.extend([[i, 0, 0, 0, 0, 0, flag, 2*i+1], [i, 0, 0, 0, 0, 0, 1-flag, 2*i+2]])
    assert pair.sequence(list(reversed(rows))) == 24
    rows[9][6] ^= 1
    with pytest.raises(ValueError):
        pair.sequence(rows)
    with pytest.raises(ValueError):
        pair.sequence(rows[1:])


def test_upper_one_percent_preserves_individual_phase_sums_and_small_samples(timing):
    workers = [(i, i+v, {"prepare": i+1, "rest": i+v}) for i, v in enumerate(range(2, 202))]
    result = timing.longest_workers(workers, list(range(200)), 0)
    assert result["upper_one_percent"]["workers"] == 2
    assert result["upper_one_percent"]["phase_ns"] == {"prepare": 2, "rest": 399}
    assert result["worst"]["elapsed_ns"] == sum(result["worst"]["phase_ns"].values()) == 201
    assert not timing.longest_workers(workers, [], 0)["worst"]
    assert timing.longest_workers(workers, list(range(20)), 0)["upper_one_percent"] is None


def test_wait_strata_include_only_started_shorts_and_keep_unobserved_seconds(clocks):
    t = {"start": 150_000_000_000, "end": 150_820_000_000}
    r = {"op": "short", "lane": "h2", "start_s": 3.2, "outcome": "ok", "dispatch_ns": t}
    rows = [r, {**r, "start_s": 4.1}, {**r, "start_s": 5.9, "lane": "h3"}, {**r, "start_s": 6.0},
            {**r, "outcome": "schedule_miss"}, {**r, "op": "upload"}]
    selected = clocks.conditional(rows, 3, [49_000_000, 50_000_000, None], 50_000_000)
    assert selected["low"]["h2"]["p50"] == 820
    assert selected["high"]["h2"]["n"] == 1 and selected["unknown"]["h3"]["n"] == 1
    assert sum(v["n"] for group in selected.values() for v in group.values()) == 3

def test_fresh_run_may_omit_only_the_nonqualifying_pilot(receipt, tmp_path):
    for k in (*receipt.DIAGNOSTICS, "rollback"):
        (tmp_path / k).mkdir()
    assert receipt.trial_set(tmp_path, fresh=True) == set(receipt.DIAGNOSTICS) | {"rollback"}
    with pytest.raises(ValueError):
        receipt.trial_set(tmp_path, fresh=False)
    (tmp_path / "split-2").rmdir()
    with pytest.raises(ValueError):
        receipt.trial_set(tmp_path, fresh=True)


def test_same_deadline_pairing_keeps_one_sided_misses_and_external_timing_separate(timing):
    x, _, _ = trace()
    y = {**x, "end": 8_000_072}
    def row(lane, stamps, outcome="ok"):
        return {"op": "short", "lane": lane, "dispatch_ns": stamps, "start_s": 0.2, "outcome": outcome}
    samples = [row("h2", x), row("h3", y),
               row("h2", {"due": 2_000_000}, "client_queue_full"), row("h3", {**y, "due": 2_000_000})]
    result = timing.paired_short(samples, 0, 0, 1)
    assert result["paired"] == 1 and result["joint_outcomes"] == {"ok/ok": 1, "client_queue_full/ok": 1}
    assert result["h3_minus_h2_ms"]["worker"]["mean"] == 8
    assert result["h3_minus_h2_ms"]["backhaul_tls"]["mean"] == 0
    assert result["wake_gap_ms"]["max"] == 0
    del x["span"]
    del y["span"]
    assert list(timing.paired_short(samples[:2], 0, 0, 1)["h3_minus_h2_ms"]) == ["worker"]


def test_preflight_failure_is_required_in_archived_results_and_blocks_a_clean_series(receipt, tmp_path):
    for k in (*receipt.DIAGNOSTICS, "rollback", "pilot"):
        (tmp_path / k).mkdir()
    with pytest.raises(ValueError):
        receipt.trial_set(tmp_path, fresh=False)
    (tmp_path / "wire-incomplete").mkdir()
    assert "wire-incomplete" in receipt.trial_set(tmp_path, fresh=False)
    trials = {k: {"outcomes": {"all_unexpected": 0}, "failed_checks": [],
                  "memory": {"passed": True}} for k in receipt.SERIES}
    trials["wire-incomplete"] = {"failed_checks": ["pressure_h2_client"], "outcomes": {"all_unexpected": None}}
    result = receipt.verdict(trials, {"matched": True})
    assert result["unexpected_offers"]["wire-incomplete"] is None
    assert not result["run_checks"]["wire-incomplete"] and result["experiment"] != "PASS"

def test_uncertain_historical_occupancy_retains_adjacent_boundaries(timing):
    calls = [(0.1, 0.4, {}), (0.3, 1.2, {}), (0.6, 1.4, {})]
    assert timing.missing_boundaries([0.35, 0.5], calls, 2) == [
        {"wake_s": 0.5, "last_finish_ms_before": 100., "next_start_ms_after": 100., "visible": 1}
    ]


def test_socket_followup_accepts_only_frozen_windows_and_keeps_unpaired_outcomes(receipt):
    import random

    pair = importlib.import_module("summarize_http3_socket_pairs")
    assert pair.interval({"warmup_s": 5, "measure_s": 120, "sample_s": 5}) == (5, 125)
    assert pair.interval({"warmup_s": 300, "measure_s": 1800, "sample_s": 5}) == (300, 2100)
    with pytest.raises(ValueError):
        pair.interval({"warmup_s": 300, "measure_s": 1799, "sample_s": 5})
    flag = random.Random(20261227).getrandbits(1)
    assert pair.sequence([[1, 1, 1, 1, 1, 0, flag, 1]]) == 1
    with pytest.raises(ValueError):
        pair.sequence([[1, 1, 1, 1, 1, 0, 1-flag, 1]])
    row = {"lane": "h2", "enabled": 0, "when": 1, "due": 1, "private_body": 5,
           "headers": 6, "elapsed": 8}
    other = {**row, "lane": "h3", "enabled": 1, "when": 2}
    result = pair.effects({1: row, 2: other, 4: other})
    assert result["paired"] == result["same_deadline"] == result["other_measured"] == 1
    result = pair.effects({1: row, 2: {**other, "due": 2}})
    assert result["same_deadline"] == 0 and result["paired"] == 1
