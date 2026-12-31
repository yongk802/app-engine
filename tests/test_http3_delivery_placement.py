"""Validate the placement treatments without changing CPU masks on the host."""
from __future__ import annotations

import copy
import itertools
from collections import Counter
from pathlib import Path

import pytest


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_placement
    return http3_delivery_placement


def test_cpu_assignment_balanced_independently_of_seed_body_and_order(audit):
    rows = audit.schedule()
    assert [r["index"] for r in rows] == list(range(1, 19))
    assert [r["mode"] for r in rows] == ["probe"] * 2 + ["timing"] * 16
    assert [r["spec"]["n"] for r in rows] == [32] * 2 + [200] * 16
    assert all(sorted(r["order"]) == ["shared", "split"] for r in rows)
    factors = [(r["spec"]["seed"], r["spec"]["workloads"][0], r["order"][0], r["assigned"])
               for r in rows[2:]]
    assert len(set(factors)) == 16
    for i, j in itertools.combinations(range(4), 2):
        counts = Counter((r[i], r[j]) for r in factors)
        assert len(counts) == 4 and set(counts.values()) == {4}


def test_guest_uses_only_its_assigned_cpus(audit):
    masks = audit.path.masks
    assert masks("shared", [3, 9]) == {"engine": [3, 9], "edge": [3, 9]}
    assert masks("first", [3, 9]) == {"engine": [9], "edge": [3]}
    assert masks("second", [3, 9]) == {"engine": [3], "edge": [9]}
    for cores in ([1], [1, 2, 3], [0, 0], [-1, 5], [2, 1], [False, 1]):
        with pytest.raises(ValueError):
            masks("first", cores)
    with pytest.raises(ValueError):
        masks("unrestricted", [3, 9])


def test_mask_drift_or_empty_thread_snapshot_invalidates_the_pair(audit):
    cpus = [0, 1]

    def record(mode):
        return {k: {"cpus": v, "threads": 5} for k, v in audit.path.masks(mode, cpus).items()}

    data = {"mode": "first", "original": record("shared"), "start": record("first"), "end": record("first")}
    audit.check_placement(data, "first", cpus)
    for field, value in (("cpus", [2]), ("cpus", [0, 1]), ("cpus", [False]), ("threads", 0),
                         ("threads", True), ("threads", 129), ("extra", 1)):
        bad = copy.deepcopy(data)
        bad["end"]["edge"][field] = value
        with pytest.raises(ValueError):
            audit.check_placement(bad, "first", cpus)
    for bad in (data | {"original": record("first")}, data | {"mode": "shared"},
                data | {"end": record("shared")}):
        with pytest.raises(ValueError):
            audit.check_placement(bad, "first", cpus)


def test_only_narrow_after_verified_original_masks(audit, monkeypatch):
    guest = audit.path
    visits = []

    def observe(stack, wanted, *, narrow=False):
        visits.append((wanted, narrow))
        return {}

    monkeypatch.setattr(guest, "thread_masks", observe)
    shared, first = (guest.masks(name, [0, 1]) for name in ("shared", "first"))
    guest.place({}, [0, 1], "first")
    assert visits == [(shared, False), (first, True), (first, False)]
    visits.clear()
    guest.place({}, [0, 1], "shared")
    assert visits == [(shared, False), (shared, False)]
