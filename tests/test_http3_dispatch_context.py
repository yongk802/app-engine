"""Clock neighborhoods are descriptive. A late observer is not a stopped guest."""
from pathlib import Path

import pytest


@pytest.fixture
def context(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"scripts"))
    import http3_dispatch_context
    return http3_dispatch_context


def test_late_window_inclusive_clocks_keep_missing(context):
    ns = context.NS
    classify = context.neighborhood([[ns, 100_000_000], [4*ns, 99_999_999]])
    assert classify(2*ns) == "late"
    assert classify(800_000_000) == "late"
    assert classify(799_999_999) == "unknown"
    assert classify(2*ns+1) == "unknown"
    assert classify(4*ns) == "below"


def test_only_wholly_observed_work_counts(context):
    t = 500_000_000
    host = [[t, 200_000_000], [t+1_000_000, 1_000_000]]
    def event(due, end, outcome="ok"):
        return {"dispatch_ns": {"due": due, "start": due+1, "end": end}, "outcome": outcome}
    rows = [event(310_000_000, 400_000_000), event(320_000_000, 490_000_000), event(430_000_000, 470_000_000),
            event(450_000_000, 496_000_000), event(100_000_000, 400_000_000), event(470_000_000, 480_000_000, "no")]
    result = context.host_gaps(host, rows, 0, 2*t, 10_000_000)
    assert result["observed"] == 1
    assert result["guard_ns"] == 10_000_000
    assert result["longest"]["scheduled"] == 4
    assert result["longest"]["completed_inside"] == 1
    assert context.host_gaps(host, rows, 0, 2*t, 0)["guard_ns"] == 5_000_000


def test_cpu_between_engine_callbacks_is_not_attributed_to_a_single_request(context):
    data = context.engine_delays([(0, 0, 10), (180_000_000, 160_000_000, 9_000_010),
                                  (200_000_000, 0, 10_000_010)], 0, context.NS)
    assert data["observed"] == 1
    assert data["elapsed_ns"] == 180_000_000
    assert data["thread_cpu_ns"] == 9_000_000
    assert data["cpu_fraction"] == pytest.approx(0.05)
    with pytest.raises(ValueError):
        context.engine_delays([(0, 0, 10), (180_000_000, 160_000_000, 1)], 0, context.NS)
