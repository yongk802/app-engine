"""Independent checks of the periodic P04 comparison using only archived data."""

import gzip
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import median

import pytest

ROOT = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-28-http3-periodic-p04"
NS = 1_000_000_000
FIXED_GUESTS = ("fixed", "original-fixed", "original-fixed-2", "fixed-return")


def rows(guest, name):
    with gzip.open(ROOT/guest/(name + ".jsonl.gz"), "rt") as stream:
        for line in stream:
            yield json.loads(line)


@pytest.fixture(scope="module")
def study():
    return json.loads(ROOT.with_suffix(".json").read_bytes())


def test_reference_misses_and_slot_holders(study):
    name = "original-fixed"
    shorts = [r for r in rows(name, "sustained") if r["op"] == "short"]
    misses = [r for r in shorts if r["outcome"] != "ok"]
    assert Counter(r["outcome"] for r in misses) == {"client_queue_full": 15, "schedule_miss": 2}
    assert all(set(r["dispatch_ns"]) == {"due", "wake"} for r in misses)
    held = {}
    late = {}
    for miss in misses:
        lane, clock = miss["lane"], miss["dispatch_ns"]
        wake = clock["wake"]
        if miss["outcome"] == "schedule_miss":
            late[lane] = wake - clock["due"]
            continue
        busy = [s for r in shorts if r["lane"] == lane and r["outcome"] == "ok"
                and (s := r["dispatch_ns"])["start"] <= wake < s["end"]]
        assert len(busy) == 6
        # One call can occupy a slot at several refusals. Its elapsed time counts once.
        for s in busy:
            held[lane, s["due"]] = s
    assert late == {"h2": 118093739, "h3": 118583031}
    assert len(held) == 32
    groups = study["trials"][name]["analysis"]["groups"]
    budgets = [groups[f"{lane}/short"]["in_progress_at_full"] for lane in ("h2", "h3")]
    total = sum(s["end"] - s["start"] for s in held.values())
    assert total == sum(b["worker_ns"] for b in budgets) == 24723910929
    for label, index, expected in (("managed_headers", 5, 12942632799), ("backhaul_tls", 2, 6756766760)):
        elapsed = sum(s["span"][index+1] - s["span"][index] for s in held.values())
        assert elapsed == sum(b["phase_ns"][label] for b in budgets) == expected


def test_longest_reference_loop_delay_uses_the_thread_clock():
    name = "original-fixed"
    start = min(r["dispatch_ns"]["due"] for r in rows(name, "sustained") if r["op"] == "short") - NS//10
    # The timer and the load generator both stamp guest CLOCK_MONOTONIC.
    # The third timer column is thread CPU time, not runnable wait.
    before, after = max(((a, b) for a, b in pairwise(rows(name, "dispatch-loop"))
                         if 300*NS <= b[0]-start < 2100*NS), key=lambda pair: pair[1][1])
    assert before[0] - start < 1769*NS < after[0] - start
    assert (after[1], after[0]-before[0], after[2]-before[2]) == (340898190, 342460167, 331860206)


def test_host_compressor_growth_also_occurred_in_clean_intervals(study):
    # Coarse wall-clock comparison only. The host records ten-second samples
    # outside the guest. Check that a one-second shift cannot move the misses
    # into an adjacent interval. This is not a measure of application RSS.
    deltas = {}
    for name in ("original-fixed", "original", "fixed"):
        trial = study["trials"][name]
        origin = trial["interval"]["start_ns"]
        intervals = [(a, b) for a, b in pairwise(rows(name, "host-context"))
                     if origin + 300*NS <= a["start_ns"] < b["end_ns"] < origin + 2100*NS]

        def change(pair):
            a, b = pair
            assert a["page_bytes"] == b["page_bytes"]
            return (b["compressed_pages"] - a["compressed_pages"]) * a["page_bytes"]

        first, last = max(intervals, key=change)
        deltas[name] = change((first, last))
        if name == "original-fixed":
            left, right = [(h["start_ns"]-origin)/NS for h in (first, last)]
            misses = trial["cost"]["misses"]["examples"]
            assert len(misses) == 17 and all(left+1 < m["at_s"] < right-1 for m in misses)
            assert first["swap_outs"] == last["swap_outs"]
        else:
            assert trial["outcomes"]["all_unexpected"] == 0
    assert deltas["original-fixed"] == 3498541056 < min(deltas["original"], deltas["fixed"])


@pytest.mark.parametrize("name", FIXED_GUESTS)
def test_each_fixed_guest_has_its_own_delivery_and_memory_evidence(study, name):
    trial = study["trials"][name]
    counts = Counter(r["outcome"] for r in rows(name, "sustained") if 300 <= r["start_s"] < 2100)
    measured = trial["offered"]["measured"]
    assert (counts.total(), counts["ok"]) == (measured["offered"], measured["ok"])
    assert trial["checks"]["measurement_clean"] is (counts.total() == counts["ok"])
    samples = [s for s in rows(name, "sustained-resources") if 300 <= s["elapsed_s"] < 2100]
    assert len(samples) == trial["memory"]["observations"]
    for role in ("engine", "app", "edge", "nginx", "sum"):
        bins = [[] for _ in range(6)]
        for sample in samples:
            rss = sum(p["rss_bytes"] for k, group in sample["roles"].items()
                      if role in (k, "sum") for p in group)
            bins[int(sample["elapsed_s"]//300)-1].append(rss)
        medians = [median(b) for b in bins]
        summary = trial["memory"]["roles"][role]
        assert medians == summary["medians"]
        assert medians[-1] - medians[0] == summary["growth"]
        assert summary["passed"] is (summary["growth"] <= max(10*1024**2, 0.05*medians[0]))


@pytest.mark.parametrize("name", FIXED_GUESTS)
def test_registered_bytes_reconcile_with_provider_exports_and_kernel_reads(study, name):
    raw = json.loads((ROOT/name/"run.json").read_bytes())["queue_changes"]
    reported = study["trials"][name]["queue_changes"]
    terminal = raw["final"]
    gauges = dict(zip(raw["gauges"], terminal["gauges"], strict=True))
    assert reported["gauges"] == gauges and len(gauges) == 44
    assert all(g[0] == g[1] == 0 and g[3] == g[4] for g in gauges.values())
    assert terminal["slots"] == [] and terminal["unmatched"] == [0, 0]
    assert terminal["peak"][0] <= 16*1024**2 and terminal["peak"][1] <= 256*1024
    observed = {}
    for row in rows(name, "engine-provider"):
        if row["kind"] != "buffer":
            continue
        for key, point in row["gauges"].items():
            _, changes, peak, largest = observed.get(key, (0, 0, 0, 0))
            observed[key] = (point["live_bytes"], changes + point["changes"],
                             max(peak, point["window_peak_bytes"]), max(largest, point["window_owner_peak_bytes"]))
    assert len(observed) == 38
    for key, values in observed.items():
        assert values == tuple(gauges[key][i] for i in (0, 2, 5, 6))

    interfaces = Counter()
    for scan in rows(name, "queue-kernel"):
        first, middle, last = scan["kernel"]
        if first != last or first[0] != 1 or first[:2] != middle[:2]:
            interfaces["moving"] += 1
            continue
        assert first == middle
        _, received, unread, unsent, queued, other_unsent = middle
        assert received == scan["delivered"] + unread
        assert unsent == other_unsent <= queued
        interfaces["ok"] += 1
    assert interfaces == reported["kernel"]["interfaces"]
    assert interfaces.total() == raw["probe"]["events"]
