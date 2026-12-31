"""The static producer comparison must change only the Python worker switch."""
from collections import Counter
from itertools import permutations
from pathlib import Path

import pytest


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_protocols
    return http3_delivery_protocols


def test_every_position_and_order_three_times(study):
    schedules = study.schedule("timing", "worker")
    assert len(schedules) == 12
    pairs = Counter()
    first = Counter()
    assert study.build_tags("identity") == study.build_tags("worker")
    for row in schedules:
        assert set(row["order"]) == set(study.WORKER_ARMS) and row["modes"] == ["warm"] and row["n"] == 256
        assert set(row["workloads"]) == {"large_json", "file_download"}
        pairs.update(zip(row["order"], row["order"][1:]))
        first.update(row["workloads"][:1])
    for i in range(4):
        assert Counter(r["order"][i] for r in schedules) == dict.fromkeys(study.WORKER_ARMS, 3)
    assert pairs == dict.fromkeys(permutations(study.WORKER_ARMS, 2), 3)
    assert first == {"large_json": 6, "file_download": 6}
    probe, = study.schedule("probe", "worker")
    assert probe["modes"] == ["warm", "fresh"] and probe["n"] == 32


def test_ledger_rejects_missing_or_extra_enrollment(study):
    workers = {"admitted": 520, "completed": 520, "failed": 0, "active": 0, "peak": 4,
               "fallback": 0, "limit": 8, "chunk": 65536, "failed_before_eof": 0, "failed_at_terminal": 0}
    for key, bad in (("admitted", 521), ("completed", 519), ("failed", 1), ("active", 1), ("peak", 9),
                     ("fallback", 1), ("limit", 9), ("chunk", 131072), ("peak", False), ("other", 1)):
        with pytest.raises(ValueError):
            study.checked_workers(dict(workers, **{key: bad}))
    assert study.checked_workers(workers) == workers
