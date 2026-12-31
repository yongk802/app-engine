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


def test_order_summary_keeps_the_true_parity_after_the_instrument_stop(render):
    numbers = [i for i in range(1, 22) if i != 12]

    def rows(arm):
        scaling = [1 if arm == "direct_a" else (3 if n % 2 else 2) for n in numbers]
        return [{"issued": 1024, "successes": 1024, "prime_errors": 0, "rps": s,
                 "p99_ns": 10 * s, "cpu": {"valid": True, "cpu_ns": 40 * s}} for s in scaling]

    lookup = {(name, "plain", mode, workload, workers): rows(name)
              for name in ("direct_a", "default") for mode in ("warm", "fresh")
              for workload in render.LABELS for workers in (1, 4, 16)}
    lines = render.order_lines(lookup)
    primary, = [s for s in lines if s.startswith("| Conventional direct ")]
    assert primary.count("3.000 (18/18) / 2.000 (18/18)") == 3
    lookup["default", "plain", "warm", "small_json", 4][0]["cpu"]["valid"] = False
    line, = [s for s in render.order_lines(lookup) if s.startswith("| Conventional direct ")]
    assert line.endswith("| 3.000 (17/18) / 2.000 (17/18) |")
    assert line.count("(18/18)") == 4
    lookup["direct_a", "plain", "warm", "large_json", 16][15] = {
        "issued": 0, "successes": 0, "prime_errors": 2,
    }
    line, = [s for s in render.order_lines(lookup) if s.startswith("| Conventional direct ")]
    assert line.count("(17/18)") == 4
    assert line.endswith("| 3.000 (16/18) / 2.000 (16/18) |")


def test_cpu_shares_use_the_processes_in_each_same_block(render):
    def row(scale, engine, edge=None):
        processes = {"engine": {"user_ticks": engine - 1, "system_ticks": 1}}
        if edge is not None:
            processes["edge"] = {"user_ticks": edge, "system_ticks": 0}
        return dict(issued=1024, successes=1024, prime_errors=0,
                    cpu=dict(valid=True, cpu_ns=scale * 1024 * 1000, processes=processes))

    # The block medians are not the product of independent median costs and shares.
    rows = [row(40, 2, 2), row(200, 4, 1), row(500, 1, 9), row(100, 3, 1)] * 5
    assert render.cpu_split(rows) == ["62.50", "32.50"]
    assert render.cpu_split([row(111, 3)] * 20) == ["111.00", "—"]
    assert render.cpu_split(rows[:-1]) == ["unavailable", "unavailable"]
    with pytest.raises(ValueError):
        render.cpu_split([row(40, 2), *rows[1:]])
    with pytest.raises(ValueError):
        render.cpu_split([row(40, 2, 0), *rows[1:]])
    rows[0]["cpu"]["valid"] = False
    assert render.cpu_split(rows) == ["unavailable", "unavailable"]
