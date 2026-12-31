"""Counterbalancing, launch checks and preservation of incomplete comparisons."""
from collections import Counter
from itertools import permutations
from pathlib import Path

import pytest


@pytest.fixture
def screen(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_screen
    return run_http3_delivery_screen


def test_balance_every_position_and_predecessor(screen):
    schedule = screen.schedule()
    assert len(schedule) == screen.BLOCKS == 10 and screen.N == 256
    assert schedule == screen.schedule()
    pairs = Counter()
    for i, block in enumerate(schedule):
        order = block["order"]
        assert block["number"] == i + 1 and set(order) == set(screen.ARMS)
        if i % 2:
            assert order == list(reversed(schedule[i - 1]["order"]))
        pairs.update(zip(order, order[1:]))
        assert len(block["cells"]) == 6
        assert all(c["mode"] == "warm" and c["workers"] == 4 for c in block["cells"])
        assert {tuple(sorted(x.items())) for x in block["cells"]} == {
            tuple(sorted(x.items())) for x in screen.lab.specs(("warm",))}
    for i in range(len(screen.ARMS)):
        assert Counter(block["order"][i] for block in schedule) == dict.fromkeys(screen.ARMS, 2)
    assert pairs == dict.fromkeys(permutations(screen.ARMS, 2), 2)


def test_partial_measurement_saved_with_no_error_detail(screen, tmp_path, monkeypatch):
    def partial(plan, spec, attempt, root, client, block):
        block["arms"].append({"name": "stock", "cells": []})
        raise RuntimeError("unexportable")

    monkeypatch.setattr(screen, "run_block", partial)
    with pytest.raises(RuntimeError):
        screen.capture({}, screen.schedule()[0], tmp_path, None, None)
    record = screen.ref.load(tmp_path / "block-01.json.gz")
    assert record["status"] == "stopped" and record["error"] == "RuntimeError"
    assert record["arms"] == [{"name": "stock", "cells": []}] and "unexportable" not in str(record)


def test_no_claim_after_missed_work_or_socket_discrepancy(screen):
    cell = {"n": 256, "successes": 256, "issued": 256, "errors": 0, "prime_errors": 0, "exit": 0,
            "mode": "warm", "primes": [{}] * 4, "cpu": {"valid": True}, "workload": "large_json"}
    assert screen.accounting({"name": "nginx", "cells": [cell]})
    counters = {**screen.lab.SIZES, **dict.fromkeys(screen.lab.LOANS, 4)}
    for key, limit in screen.lab.LIMITS.items():
        counters[key] = {"peak": 4, "active": 0, "limit": limit, "refused": 0}
    arm = {"name": "lease", "cells": [cell], "counters": counters}
    reads = dict.fromkeys(screen.lab.PRIVATE, 0)
    reads.update(peak_idle=4, idle_limit=16, hits=256, dials=4)
    counters["private_reads"] = reads
    assert screen.accounting(arm)
    reads["dials"] += 1
    assert not screen.accounting(arm)
    reads["dials"] -= 1
    cell["successes"] -= 1
    assert not screen.accounting(arm)
    reads["idle"] = 1
    with pytest.raises(ValueError):
        screen.accounting(arm)


def test_gains_need_the_entire_interval_and_every_pair(screen):
    import http3_delivery_screen as grade

    assert grade.interval("cpu", [0.9] * screen.BLOCKS)["verdict"] == "better"
    assert grade.interval("throughput", [0.9] * screen.BLOCKS)["verdict"] == "worse"
    assert grade.interval("p95", [0.8, 1.2] * 5)["verdict"] == "uncertain"
    missed = [1.3] * 9 + [None]
    assert grade.interval("throughput", missed)["verdict"] == "FAILED_WORK"
    with pytest.raises(ValueError):
        grade.interval("throughput", missed[:-1])
