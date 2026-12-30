"""Wake-time occupancy, repeated worker attribution and prior local refusals."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def short(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import http3_short_dispatch
    return http3_short_dispatch


def call(due, wake, start=None, end=None, outcome="ok"):
    timing = {"due": due, "wake": wake}
    if start is not None:
        timing.update(start=start, end=end)
    return {"dispatch_ns": timing, "outcome": outcome}


def test_wake_is_before_current_start_and_end_is_exclusive(short):
    rows = [call(100, 100, 100, 300), call(200, 200, 200, 270),
            call(300, 300, 301, 500), call(400, 402, 405, 420)]
    assert short.visible(rows, 0, 500) == {"0": 2, "1": 2}
    assert short.visible(rows, 200, 400) == {"1": 1, "0": 1}
    with pytest.raises(ValueError):
        short.visible(rows[::-1], 0, 500)


def test_never_invent_a_seventh_slot_or_recount_a_miss_as_work(short):
    rows = [call(i, i, i+1, 200) for i in range(6)]
    full = call(70, 71, outcome="client_queue_full")
    late = call(72, 170, outcome="schedule_miss")
    assert short.visible(rows+[full, late], 69, 180) == {"6": 2}
    with pytest.raises(ValueError):
        short.visible(rows+[call(10, 10, 11, 200), late], 69, 180)


def test_opposite_lane_and_repeated_workers_are_separate(short):
    def miss(t):
        return {"at_s": t, "lane": "h2", "outcome": "client_queue_full", "sent": False,
                "wake_late_ms": 2, "op": "short", "timing": {"max_lateness_ms": {"guest": 20}},
                "concurrent_successes": [
                    {"lane": lane, "start_s": i / 10, "end_s": 6, "phase_at_wake": "managed_headers",
                     "phase_ms": {"managed_headers": 500, "backhaul_tls": 5}}
                    for i in range(6) for lane in ("h2", "h3")]}
    report = short.attribution([miss(2), miss(3)])
    assert report["full_with_six"] == 2 and report["slot_hits"] == {"managed_headers": 12}
    assert report["distinct_workers"] == 6
    assert report["worker_largest_phase"] == {"managed_headers": 6}
    with pytest.raises(ValueError):
        short.attribution([{**miss(3), "sent": True}])


def test_original_36_were_local_and_the_eight_late_wakes_are_four_pairs(short):
    result = short.original()
    assert result["misses"] == 36 and result["queue_full"] == result["full_with_six"] == 28
    assert result["late"] == 8 and result["both_late_targets"] == 4
    assert sum(result["slot_hits"].values()) == 168
    assert result["distinct_workers"] < 168
    assert result["late_wake_ms"][0] >= 100


def test_missing_worker_is_explicitly_unresolved(short):
    row = {"lane": "h3", "op": "short", "outcome": "client_queue_full", "sent": False,
           "at_s": 3.1, "wake_late_ms": 1.1, "concurrent_successes": [],
           "timing": {"max_lateness_ms": {"host": None}}}
    report = short.attribution([row])
    assert report["queue_full"] == 1 and report["full_with_six"] == 0 and not report["distinct_workers"]
