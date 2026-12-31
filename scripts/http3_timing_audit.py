"""Additional offline checks after verifying the registered static and mixed receipts.

No load, clock reads, grading or changes to the measured drivers. Static polling
cost is descriptive since the registration gives no numeric overhead cutoff.
"""
import math
import statistics


def _check(ok):
    if not ok:
        raise ValueError("inconsistent HTTP/3 measurement clock")


def _ns(milliseconds):
    # Recover integer monotonic timestamps before testing the 40 ms minimum.
    # Subtracting the millisecond floats directly can round the interval down.
    _check(type(milliseconds) in (int, float) and math.isfinite(milliseconds) and milliseconds >= 0)
    value = milliseconds * 1_000_000
    _check(abs(value - round(value)) < 0.001)
    return round(value)


def mixed_timing(workload):
    batch = workload["primary"]
    epochs, samples = batch["epochs"], workload["cpu"]["samples"]
    start, finish = batch["started_monotonic_ns"], batch["finished_monotonic_ns"]
    _check(len(epochs) == 8 and len(samples) == 9 and type(start) is type(finish) is int)
    _check(0 < start < finish and finish - start == _ns(batch["duration_ms"]))
    for s in samples:
        _check(type(s["start_ns"]) is type(s["end_ns"]) is int and 0 < s["start_ns"] <= s["end_ns"])
    _check(samples[0]["end_ns"] <= start)
    delays, intervals = [], []
    previous, between = None, 0
    for i, epoch in enumerate(epochs):
        duration = _ns(epoch["duration_ms"])
        left = start + _ns(epoch["start_offset_ms"])
        right = left + duration
        _check(samples[i]["end_ns"] <= left < right <= samples[i + 1]["start_ns"])
        if previous is not None:
            between += left - previous
        previous = right
        upload = epoch["upload"]
        sends = list(map(_ns, upload["chunk_send_ms"]))
        _check(len(sends) == 16 and sends[-1] <= _ns(upload["response_complete_ms"]) <= duration)
        intervals.extend(b - a for a, b in zip(sends, sends[1:]))
        _check(len(epoch["streams"]) == 4 and all(_ns(s["finish_ms"]) <= duration for s in epoch["streams"]))
        _check(len(epoch["short_requests"]) == 64)
        for row in epoch["short_requests"]:
            fields = ("scheduled", "enqueued", "issued", "complete")
            due, enqueued, issued, done = (_ns(row[k + "_ms"]) for k in fields)
            _check(due <= enqueued <= issued <= done <= duration)
            delays.append(enqueued - due)
    _check(previous == finish and min(intervals) >= 40_000_000)
    return {
        "minimum_chunk_interval_ns": min(intervals),
        "minimum_scheduler_delay_ns": min(delays),
        "maximum_scheduler_delay_ns": max(delays),
        "sampling_ns": sum(s["end_ns"] - s["start_ns"] for s in samples),
        "outside_batch_ns": start - samples[0]["start_ns"] + samples[-1]["end_ns"] - finish,
        "between_epochs_ns": between,
    }


def static_timing(cells):
    def summarize(values):
        values.sort()
        return {"median": statistics.median(values), "p95": values[math.ceil(.95 * len(values)) - 1],
                "max": values[-1]}

    sampling, excess = [], []
    for row in cells:
        poll, bracket, elapsed = row["sampling_ns"], row["bracket_ns"], row["elapsed_ns"]
        _check(type(poll) is type(bracket) is type(elapsed) is int and poll >= 0 and bracket >= elapsed > 0)
        sampling.append(100 * poll / elapsed)
        excess.append(100 * (bracket - elapsed) / elapsed)
    _check(sampling)
    return {"cells": len(sampling), "sampling_percent": summarize(sampling), "excess_percent": summarize(excess)}
