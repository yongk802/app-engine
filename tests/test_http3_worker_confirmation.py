"""Conventional confirmation stays on TCP with full byte and worker accounting."""
from collections import Counter
from copy import deepcopy
from itertools import permutations, product
from pathlib import Path

import pytest


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_worker_confirmation
    return run_http3_worker_confirmation


def test_registered_conventional_order_and_same_executable(study):
    rows = study.schedule()
    assert len(rows) == 20 and rows == study.schedule()
    assert study.ARMS == ("nginx", "stock", "identity", "worker")
    pairs = Counter()
    for i, row in enumerate(rows):
        assert row["number"] == i + 1 and row["n"] == 1024
        order = row["order"]
        assert set(order) == set(study.ARMS)
        pairs.update(zip(order, order[1:]))
        assert len(row["cells"]) == 6
        assert {(c["protocol"], c["workload"], c["workers"], c["mode"]) for c in row["cells"]} == set(
            product(("h1", "h2"), ("small_json", "large_json", "file_download"), (4,), ("warm",)))
    assert pairs == dict.fromkeys(permutations(study.ARMS, 2), 5)
    for i in range(4):
        assert Counter(row["order"][i] for row in rows) == dict.fromkeys(study.ARMS, 5)
    for probe in (True, False):
        assert study._bin("worker", probe) == study._bin("identity", probe) != study._bin("stock", probe)
    assert study._bin("worker", True) != study._bin("worker", False)


def test_conventional_worker_cannot_claim_other_work_or_retain_resources(study):
    cells = [dict(c, n=1024, issued=1024, successes=1024, errors=0, prime_errors=0,
                  exit=0, cpu={"valid": True}, primes=[{}] * 4) for c in study.schedule()[0]["cells"]]
    totals = {**study.lab.SIZES, **dict.fromkeys(study.lab.LOANS, 4)}
    for k, limit in study.lab.LIMITS.items():
        totals[k] = {"peak": 4, "limit": limit, "active": 0, "refused": 0}
    totals["private_reads"] = dict.fromkeys(study.lab.PRIVATE | study.study.IDENTITY_FIELDS, 0)
    totals["private_reads"].update(hits=4096, dials=16, peak_idle=4, idle_limit=16)
    worker = {"admitted": 4112, "completed": 4112, "limit": 8, "peak": 4, "active": 0, "failed": 0,
              "fallback": 0, "chunk": 65536, "failed_before_eof": 0, "failed_at_terminal": 0}
    arm = dict(name="worker", released=True, tcp_released=2, udp_rebound=False, stack=["engine", "edge"],
               cells=cells, workers=worker, counters=totals)
    assert study.check_arm(arm, False)
    for key, value in (("hits", 4097), ("dials", 15), ("identity_dials", 1), ("idle", 1),
                       ("late_empty_fresh", 1), ("remaining_sockets", 1)):
        bad = deepcopy(arm)
        bad["counters"]["private_reads"][key] = value
        with pytest.raises(ValueError):
            study.check_arm(bad, False)
    for change in (dict(udp_rebound=True), dict(released=False), dict(name="stock"),
                   dict(workers=dict(worker, completed=4111, admitted=4111))):
        with pytest.raises(ValueError):
            study.check_arm(dict(arm, **change), False)
    cells[0]["issued"] -= 1
    assert not study.check_arm(arm, False)


def test_first_failure_preserved_without_private_detail(study, tmp_path, monkeypatch):
    def fail(plan, spec, attempt, root, client, block):
        block["arms"].append({"name": "nginx", "cells": []})
        raise RuntimeError("unexportable")

    monkeypatch.setattr(study, "run_block", fail)
    with pytest.raises(RuntimeError):
        study.capture({}, study.schedule()[0], tmp_path, None, None)
    record = study.ref.load(tmp_path / "block-01.json.gz")
    assert record["status"] == "incomplete" and record["error"] == "RuntimeError"
    assert record["arms"] == [{"name": "nginx", "cells": []}] and "unexportable" not in str(record)
