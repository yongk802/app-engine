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


def test_stopped_worker_probes_are_rejected(study):
    import hashlib
    import http3_delivery_replay as replay
    root = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery"
    original = (
        ("plan.json.gz", "233d1d4fe14b8fec08dbd5d222189050d200a215b6bd6c2ecfcab87724102497"),
        ("block-01.json.gz", "1ef80821beb8ff20c102021042d561c1e912deae8acf2061853caa490d385b1a"),
    )
    repeat = (
        ("plan.json.gz", "c085912b1a3ac12510fb6d8b02e72e9c9f815e3fc25e45f0c643511be595a11c"),
        ("block-01.json.gz", "3334e6f6e450265b459890e9ea50fbd9cb938511a5cd72d3d081d87cce3a4cf6"),
    )
    for index, pins in enumerate((original, repeat), 1):
        folder = root / f"worker-stop-{index}"
        for name, expected in pins:
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected
        plan = replay.ref.load(folder / "plan.json.gz")
        block = replay.ref.load(folder / "block-01.json.gz")
        assert block["end"]["status"] == "FAIL" and block["cleanup"] == {"app": "absent"}
        assert sum(c["successes"] for a in block["arms"] + [block["end"]["row"]] for c in a["cells"]) == 512
        with pytest.raises(ValueError):
            replay.observation(block, plan["schedule"][0], plan)
        if index == 2:
            r = block["end"]["row"]["workers"]
            assert r["admitted"] == 64 and r["completed"] == 62 and r["failed"] == r["failed_before_eof"] == 2
            with pytest.raises(ValueError):
                study.checked_workers(r)


def test_confirmation_preserves_order_and_increases_samples(study):
    first = study.schedule("timing", "worker")
    schedule = study.schedule("timing", "confirm")
    assert len(schedule) == 20 and all(b["n"] == 1024 and b["modes"] == ["warm"] for b in schedule)
    pairs = Counter()
    for n, row in enumerate(schedule):
        assert row["design"] == "confirm" and row["number"] == n + 1
        if n < 12:
            assert row["order"] == first[n]["order"] and row["workloads"] == first[n]["workloads"]
        pairs.update(zip(row["order"], row["order"][1:]))
    assert pairs == dict.fromkeys(permutations(study.WORKER_ARMS, 2), 5)
    assert study.builds("confirm") == study.builds("worker")
    assert study.schema("confirm") != study.schema("worker")
    probe, = study.schedule("probe", "confirm")
    assert probe["n"] == 32 and probe["modes"] == ["warm", "fresh"]
