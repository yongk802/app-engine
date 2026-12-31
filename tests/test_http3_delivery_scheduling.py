"""Fail-closed controls for the scheduler diagnostic."""
from collections import Counter
from pathlib import Path

import pytest


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_scheduling
    return run_http3_delivery_scheduling


def test_assignment_balance_and_counts(trial):
    blocks = trial.schedule()
    assert len(blocks) == 12
    assert trial.PAIRS == [("one", "auto"), ("two", "auto"), ("four", "auto")]
    adjacent = Counter()
    for i, spec in enumerate(blocks):
        order = spec["order"]
        assert set(order) == set(trial.ARMS) and spec["number"] == i + 1
        adjacent.update(zip(order, order[1:]))
        assert len(spec["cells"]) == len({trial.screen.cell_key(c) for c in spec["cells"]}) == 12
        assert all(c["mode"] == "warm" or c["workload"] == "small_json" for c in spec["cells"])
        assert Counter(c["protocol"] for c in spec["cells"]) == dict.fromkeys(trial.PROTOCOLS, 4)
    assert len(adjacent) == 12 and set(adjacent.values()) == {3}
    for i in range(4):
        assert Counter(s["order"][i] for s in blocks) == dict.fromkeys(trial.ARMS, 3)
    for specs, total, primes in ((blocks, 147456, 1728), (trial.probes(), 2304, 144)):
        assert sum(s["n"] * len(s["cells"]) * 4 for s in specs) == total
        assert sum(c["workers"] * 4 for s in specs for c in s["cells"] if c["mode"] == "warm") == primes


def test_require_one_exact_parallelism_receipt(trial, tmp_path):
    path = tmp_path / "owner.log"
    good = b'app-engine edge scheduling {"automatic":16,"selected":1,"final":1}\n'
    path.write_bytes(b"unrelated\n" + good)
    assert trial.read_parallelism(tmp_path, "one")["selected"] == 1
    for arm in ("auto", "two", "four"):
        with pytest.raises(ValueError):
            trial.read_parallelism(tmp_path, arm)
    for bad in (b"", good * 2, good[:-1], good.replace(b":16", b":4"),
                good.replace(b'"selected":1', b'"selected":true'),
                good.replace(b'"final":1', b'"final":2'), good.replace(b"}", b',"extra":1}'),
                good.replace(b"}", b',"final":1}')):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            trial.read_parallelism(tmp_path, "one")


def test_unfinished_delivery_preserves_partial_evidence(trial, monkeypatch, tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    spec = trial.probes()[0]

    class Clock:
        def calibrate(self):
            return {}

    def stop(arm, *_):
        arm["cells"].append({"successes": 7})
        raise RuntimeError("synthetic test content")

    monkeypatch.setattr(trial.lab, "Darwin", Clock)
    monkeypatch.setattr(trial.lab.server, "identity", lambda _: None)
    monkeypatch.setattr(trial.stage, "sha", lambda _: "0" * 64)
    monkeypatch.setattr(trial, "launch", stop)
    with pytest.raises(RuntimeError):
        trial.capture({"environment": {"source": "synthetic"}}, spec, folder, tmp_path, None)
    record = trial.ref.load(folder / trial.filename(spec))
    assert record["status"] == "stopped" and record["error"] == "RuntimeError"
    assert record["arms"][0]["cells"] == [{"successes": 7}]
    assert "synthetic test content" not in str(record)
    assert list(folder.iterdir()) == [folder / trial.filename(spec)]
