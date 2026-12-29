"""Cadence sensitivity cannot repair an earlier measurement or choose a lucky offset."""
import gzip
import importlib
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "benchmarks/results/2026-12-29-http3-mcp-p04"


@pytest.fixture
def cadence(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("http3_periodic_cadence")


def test_all_offsets_count_even_when_empty_or_without_a_match(cadence):
    phases = [cadence.empty_phase() for _ in range(24)]
    for i in range(6):
        # Offset zero covers all windows with one pair. Offset one covers
        # them without a pair. Offset two has a pair in every window.
        phases[0]["witnesses"][i] = phases[1]["witnesses"][i] = phases[2]["witnesses"][i] = 1
        phases[2]["paired"][i] = 1
        phases[3 + i]["witnesses"][i] = 1
    phases[0]["paired"][4] = 1
    phases[0]["wide"][4] = phases[0]["paired_wide"][4] = 1
    phases[7]["skipped"] = 2
    results = cadence.cadences(phases)
    assert [r["stride"] for r in results] == [1, 2, 3, 4, 6, 8, 12, 24]
    slow = results[-1]
    assert slow["nominal_ns"] == 487_000_008
    assert slow["narrow"]["all_windows"] == [3, 24]
    assert slow["narrow"]["all_windows_and_pair"] == [2, 24]
    assert slow["narrow"]["paired_every_window"] == [1, 24]
    assert slow["narrow"]["paired_by_window"] == [[1, 24]]*4 + [[2, 24], [1, 24]]
    assert slow["wide"]["all_windows"] == [0, 24]
    assert results[3]["offsets"][3]["skipped"] == 2
    for row in results:
        stride = row["stride"]
        assert [o["offset"] for o in row["offsets"]] == list(range(stride))
        for offset, record in enumerate(row["offsets"]):
            for name in ("witnesses", "paired", "wide", "paired_wide"):
                expected = [sum(p[name][i] for p in phases[offset::stride]) for i in range(6)]
                assert record[name] == expected
        assert sum(o["skipped"] for o in row["offsets"]) == 2


def test_do_not_borrow_pairs_from_other_offsets_or_windows(cadence):
    phases = [cadence.empty_phase() for _ in range(24)]
    phases[0]["witnesses"] = [1]*6
    phases[1]["witnesses"] = phases[1]["paired"] = [0, 1, 0, 0, 0, 0]
    narrow = cadence.cadences(phases)[-1]["narrow"]
    assert narrow["all_windows"] == narrow["paired_anywhere"] == [1, 24]
    assert narrow["all_windows_and_pair"] == [0, 24]
    with pytest.raises(ValueError):
        cadence.cadences(phases[:-1])
    phases[0]["paired_wide"][0] = 1
    with pytest.raises(ValueError):
        cadence.cadences(phases)


def stable_scan(cadence):
    rows = cadence.buffers.load_prefixed(ARCHIVE / "concurrent/fixed-smoke", "sustained-joint")
    row = deepcopy(next(r for r in rows if r["stable"] and r["first"]["adapter"]["slots"]))
    for role in ("first", "last"):
        row[role]["adapter"].update(slots=[[3, 0, 1, 0, 0, 0, 0]], unmatched=[0, 0])
        row[role]["quic"]["bytes"]["stream_send_total"] = [1, 1]
    row["kernel"] = {name: [1]+[0]*8 for name in cadence.analysis.REQUIRED}
    row["kernel"]["managed_app:app"][2:4] = [32, 1]
    return row


def test_missing_hops_moving_state_and_ack_only_are_excluded(cadence):
    row = stable_scan(cadence)
    tx = row["kernel"]["managed_app:app"]
    tx[3] = 0
    assert cadence.rejection(row, []) == "ack_only"
    tx[3] = 1
    assert cadence.rejection(row, []) is None
    closing = row["time_ns"][-1]
    assert cadence.rejection(row, [(closing, closing + 1)]) == "overlap"
    row["kernel"].pop("public_tcp:client")
    assert cadence.rejection(row, []) == "missing_hops"
    assert cadence.rejection(row, None) is None  # preserve the distinct legacy rule
    row["last"]["engine"]["version"] += 1
    row["stable"] = False
    assert cadence.rejection(row, []) == "moving_backlog"


def test_original_gate_replays_a_pass_and_rejects_one_empty_window(cadence):
    row = stable_scan(cadence)
    # Synthetic, successive readings of one unchanged, fully paired state.
    times = [*range(300, 2100, 5), 2099]
    rows = [dict(row, sequence=i, elapsed_s=t, time_ns=[t * 10**9 + j for j in range(4)])
            for i, t in enumerate(times, 1)]
    assert cadence.legacy_diagnostic(rows)["joint_measurement"] is True
    for sample in rows:
        if 900 <= sample["elapsed_s"] < 1200:
            sample["kernel"] = deepcopy(sample["kernel"])
            sample["kernel"]["managed_app:app"][3] = 0
    measured = cadence.legacy_diagnostic(rows)
    assert measured["joint_measurement"] is False
    assert measured["checks"] == {"covered": True, "valid": True, "all_windows": False, "paired": True}


def test_short_runs_cannot_claim_six_windows(cadence):
    with pytest.raises(ValueError, match="sustained"):
        cadence.analyze(ARCHIVE / "concurrent/fixed-smoke")


def test_disagreeing_kernel_calibration_is_not_validated_evidence(cadence, monkeypatch):
    path = ARCHIVE / "concurrent/fixed"
    header = cadence.read(path / "run.json")
    header["queue_survey"]["calibration"] = {}
    monkeypatch.setattr(cadence, "read", lambda _: header)
    with pytest.raises(ValueError, match="calibration"):
        cadence.analyze(path)


def test_fixed_replay_rejects_false_stability_and_preserves_skips(cadence):
    path = ARCHIVE / "concurrent/fixed-smoke"
    origin = cadence.read(path / "run.json")["queue_survey"]["origin_ns"]
    with gzip.open(path / cadence.survey.FILE, "rt") as source:
        row = next(entry for entry in map(json.loads, source) if entry.get("last") and not entry["raced"])
    # Offset the first tick into the first measurement window. Missing
    # ticks must not be compacted or silently assigned to that offset.
    row["tick"] += 15_000
    for column in ("time_ns", "outer_ns"):
        row[column] = [t + 15_000 * cadence.survey.PERIOD_NS for t in row[column]]
    phases = [cadence.empty_phase() for _ in range(24)]
    stats = Counter()
    list(cadence.fixed_rows([json.dumps(row)], origin, stats, phases, [], None))
    assert [p["skipped"] for p in phases] == [len(range(i, row["tick"], 24)) for i in range(24)]
    assert sum(p["attempts"][0] for p in phases) == phases[row["tick"] % 24]["attempts"][0] == 1
    bad = dict(row, same=not row["same"])
    with pytest.raises(ValueError, match="stability"):
        list(cadence.fixed_rows([json.dumps(bad)], origin, Counter(), phases, [], None))


def test_archived_concurrent_trial_reproduces_both_readers(cadence):
    saved = json.loads(ARCHIVE.with_suffix(".json").read_bytes())["trials"]["concurrent/fixed"]
    result = cadence.analyze(ARCHIVE / "concurrent/fixed")
    assert result == json.loads(json.dumps(result, allow_nan=False))
    old = result["legacy"]
    assert old["joint_measurement"] is saved["checks"]["joint_measurement"] is False
    assert old["diagnosis"] == saved["legacy_diagnosis"]
    assert sum(old["rejected"]["ack_only"]) == 41
    assert sum(old["rejected"]["moving_backlog"]) == 620
    assert old["backlog_revisions"] == {
        "unavailable": 49, "unchanged": 0, "before_only": 0, "after_only": 87, "both": 484,
    }
    assert old["witnesses"] == old["paired"] == [0]*6
    fixed = result["fixed"]
    assert fixed["whole_run"] == saved["periodic"]["whole_run"]
    widths = saved["periodic"]["paired_widths"]
    for key in ("witnesses", "paired", "moving", "unavailable", "wide", "paired_wide"):
        assert fixed[key] == widths[key]
    assert sum(fixed["moving"]) == 130 and sum(fixed["unavailable"]) == 19
    assert sum(fixed["wide"]) == 2 and sum(fixed["paired_wide"]) == 0
    assert sum(map(sum, fixed["rejected"].values())) + sum(fixed["witnesses"]) == sum(fixed["attempts"])
    assert [r["narrow"]["all_windows_and_pair"] for r in result["cadences"]] == [
        [1, 1], [2, 2], [3, 3], [4, 4], [5, 6], [6, 8], [7, 12], [2, 24],
    ]
    slow = result["cadences"][-1]
    assert sum(o["skipped"] for o in slow["offsets"]) == 11
    for recorded, actual in zip(widths["phases"], slow["offsets"], strict=True):
        assert all(actual[k] == counts for k, counts in recorded.items())


def test_busy_legacy_intervals_only_compare_on_the_same_clock(cadence):
    row = stable_scan(cadence)
    row.update(elapsed_s=305, time_ns=[10, 12, 14, 20])
    other = deepcopy(row)
    other.update(elapsed_s=605, time_ns=[30, 31, 32, 40], stable=False)
    other["last"]["engine"]["version"] += 1
    other["last"]["tls"]["version"] += 1
    startup = dict(row, elapsed_s=29)
    empty = dict(row, elapsed_s=605, kernel={})
    result = cadence.concurrence([startup, row, other, empty], fixed=[(20, 21)], exact=[(8, 10)],
                                 calls=[(17, 25)])
    assert result["touching"] == {"fixed": 1, "exact": 1, "discovery": 1, "any": 1}
    alone = result["outside_all"]
    assert alone["private_backlog"] == 1 and alone["stable_backlog"] == 0
    assert alone["changed_by_role"]["tls"] == alone["changed_by_role"]["engine"] == 1
    assert result["outside_discovery"] == alone
    assert cadence.concurrence([row], fixed=[], exact=[], calls=[])["outside_all"]["witnesses"] == 1
    with pytest.raises(ValueError):
        cadence.concurrence([row], fixed=[], exact=[], calls=[(11, 31), (21, 32)])
