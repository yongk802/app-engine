"""Independent post-run checks on CPU windows and the mixed client's monotonic clock."""
from pathlib import Path

import pytest


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_timing_audit
    return http3_timing_audit


def batch():
    # Seconds apart, sample windows ten nanoseconds wide. Include nonintegral
    # millisecond timestamps produced by converting a monotonic nanosecond clock.
    base = 40_000_000_000
    epochs, samples = [], []
    for i in range(9):
        start = base + i * 1_000_000_000
        samples.append({"start_ns": start, "end_ns": start + 10})
        if i == 8:
            break
        epochs.append({
            "start_offset_ms": 1000 * i + 0.000005, "duration_ms": 999.999985,
            "streams": [{"finish_ms": 900}] * 4,
            "short_requests": [
                {"scheduled_ms": 50.000001 + 12.5 * j, "enqueued_ms": (50000001 + 12500000 * j) / 1e6,
                 "issued_ms": 51 + 12.5 * j, "complete_ms": 110 + 12.5 * j}
                for j in range(64)
            ],
            "upload": {"chunk_send_ms": [40.123008 + 40 * j for j in range(16)], "response_complete_ms": 702},
        })
    return {"primary": {"started_monotonic_ns": base + 10, "finished_monotonic_ns": base + 8_000_000_000,
                        "duration_ms": 7999.99999, "epochs": epochs}, "cpu": {"samples": samples}}


def test_exact_intervals_recover_nanoseconds_in_spite_of_float_subtraction(audit):
    data = batch()
    row = data["primary"]["epochs"][0]["short_requests"][2]
    row["enqueued_ms"] += 0.0092
    assert audit.mixed_timing(data) == {
        "minimum_chunk_interval_ns": 40_000_000, "minimum_scheduler_delay_ns": 0,
        "maximum_scheduler_delay_ns": 9200, "sampling_ns": 90, "outside_batch_ns": 20,
        "between_epochs_ns": 105,
    }


@pytest.mark.parametrize("alter", [
    lambda e, c: e[1]["short_requests"][2].update(enqueued_ms=75),
    lambda e, c: e[2]["upload"]["chunk_send_ms"].__setitem__(4, 200.123007),
    lambda e, c: e[0]["short_requests"][0].update(complete_ms=1000),
    lambda e, c: e[1]["streams"][0].update(finish_ms=float("nan")),
    lambda e, c: e[7]["upload"].update(response_complete_ms=1000),
    lambda e, c: e[6].update(start_offset_ms=5999),
    lambda e, c: e[7].update(duration_ms=999.999984),
    lambda e, c: c[0].update(end_ns=c[0]["end_ns"] + 1),
    lambda e, c: c[3].update(start_ns=c[3]["start_ns"] - 1),
    lambda e, c: c[4].update(end_ns=c[4]["end_ns"] + 6),
    lambda e, c: c[8].update(end_ns=0),
    lambda e, c: c.pop(),
])
def test_early_offers_compressed_upload_or_inconsistent_cpu_clock_block_the_audit(audit, alter):
    data = batch()
    alter(data["primary"]["epochs"], data["cpu"]["samples"])
    with pytest.raises(ValueError):
        audit.mixed_timing(data)


def test_measure_sampling_separately_from_other_bracket_cost(audit):
    def cell(i):
        return {"sampling_ns": i, "bracket_ns": 1000 + 2 * i, "elapsed_ns": 1000}

    report = audit.static_timing([cell(i) for i in range(1, 21)])
    assert report == {"cells": 20, "sampling_percent": {"median": 1.05, "p95": 1.9, "max": 2.0},
                      "excess_percent": {"median": 2.1, "p95": 3.8, "max": 4.0}}
    for broken in [[], [cell(-1)], [dict(cell(1), elapsed_ns=0)], [dict(cell(1), bracket_ns=1)]]:
        with pytest.raises(ValueError):
            audit.static_timing(broken)
