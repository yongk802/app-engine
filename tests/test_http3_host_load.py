"""The host load average supplies scheduling context only."""
from pathlib import Path

import pytest


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_host_load
    return http3_host_load


N = 1_000_000_000


def host(*pairs):
    return [{"start_ns": t*N, "end_ns": t*N+N//2, "one_minute_load": value} for t, value in pairs]


def vm(last=40):
    return [{"monotonic_s": 1, "time_s": 11}, {"monotonic_s": 30, "time_s": last}]


def target(due, outcome="ok"):
    return {"op": "short", "dispatch_ns": {"due": due*N}, "outcome": outcome}


def test_before_after_are_disjoint_and_shifts_recorded(study):
    h = host((10, 15.9), (20, 32), (30, 64), (40, 16))
    result = study.bin_events([target(5), target(15, "schedule_miss"), target(25, "client_queue_full")], h, vm())
    prior, later = result["previous"], result["next"]
    assert prior["lt16"]["offered"] == 1
    assert prior["32to64"]["schedule_miss"] == later["ge64"]["schedule_miss"] == 1
    assert prior["ge64"]["client_queue_full"] == later["16to32"]["client_queue_full"] == 1
    assert result["stable_previous"] == prior and result["stable_next"] == later
    assert result["invalid_clock"] is False


def test_load_transition_makes_assignment_uncertain_not_a_success(study):
    h = host((10, 12), (20, 90), (30, 14), (40, 16))
    result = study.bin_events([target(10, "schedule_miss")], h, vm())
    assert result["previous"]["lt16"]["schedule_miss"] == 1
    assert result["next"]["ge64"]["schedule_miss"] == 1
    assert result["stable_previous"]["unknown"]["schedule_miss"] == 1
    assert result["stable_next"]["unknown"]["schedule_miss"] == 1


def test_drop_no_offers_after_clock_change_or_stale_read(study):
    h = host((10, 12), (40, 72))
    off = study.bin_events([target(5), target(25, "client_queue_full")], h, vm(41))
    assert off["invalid_clock"]
    for mode in study.MODES:
        assert off[mode]["unknown"]["offered"] == 2
        assert off[mode]["unknown"]["client_queue_full"] == 1
    assert study.bin_events([target(21)], h, vm())["previous"]["unknown"]["offered"] == 1
    h[0]["end_ns"] += 2*N
    assert study.bin_events([target(5)], h, vm())["previous"]["unknown"]["offered"] == 1


def test_missing_data_and_order_retain_unknown(study):
    h = host((10, 11), (20, 16), (40, 17))
    for data, pulses in ((h, vm()[::-1]), ([], vm()), (h[::-1], vm()), (h, [])):
        summary = study.bin_events([target(25)], data, pulses)
        assert summary["invalid_clock"] and summary["next"]["unknown"]["offered"] == 1


def test_infinite_or_negative_load_is_rejected(study):
    for value in (float("inf"), float("nan"), -1, True):
        h = host((10, value), (40, 16))
        with pytest.raises((AssertionError, ValueError, RuntimeError)):
            study.bin_events([target(11)], h, vm())
