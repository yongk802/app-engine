"""Descriptive tables must keep request-level phase subtraction and block pairing."""
from pathlib import Path

import pytest


@pytest.fixture
def render(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_reference_table
    return http3_reference_table


def sample():
    # Per-request other times are 3, 3, 9, 10 ms. Subtracting separate
    # medians instead gives 8.5 ms and obscures the actual distribution.
    def ticks(*items):
        return [i * 1_000_000 for i in items] * 256

    return {"issued": 1024, "successes": 1024, "prime_errors": 0,
            "connect_ns": ticks(1, 7, 1, 2), "handshake_ns": ticks(4, 5, 3, 2),
            "ttfb_ns": ticks(8, 15, 13, 14), "latency_ns": ticks(12, 15, 15, 18),
            "p50_ns": 15_000_000, "p95_ns": 18_000_000,
            "cpu": {"processes": {"engine": {"rss_before": 16 << 20, "rss_after": 10 << 20},
                                  "edge": {"rss_before": 2 << 20, "rss_after": 7 << 20}}}}


def test_derive_intervals_on_the_same_exchange_and_sum_rss_at_matching_boundaries(render):
    rows = [sample()] * 20
    assert render.context(rows) == ["1.500", "3.500", "13.500", "6.000", "3.000", "15.000", "18.000", "18.0"]
    assert render.context(rows[1:]) == ["unavailable"] * 8
    assert render.context([dict(sample(), successes=1023), *rows[1:]]) == ["unavailable"] * 8


@pytest.mark.parametrize("change", [
    lambda row: row["ttfb_ns"].pop(),
    lambda row: row["ttfb_ns"].__setitem__(0, 5_000_000),
    lambda row: row["latency_ns"].__setitem__(0, 7_999_999),
])
def test_phase_tables_reject_missing_or_impossible_times(render, change):
    row = sample()
    change(row)
    with pytest.raises(ValueError):
        render.context([row] * 20)
