"""The CPU study retains fixed counts and cannot stand in for a timing comparison."""
from pathlib import Path

import pytest


@pytest.fixture
def run(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_cost
    return run_http3_delivery_cost


RAW = """PeriodType: cpu nanoseconds
Period: 10000000
Samples:
samples/count cpu/nanoseconds
        3   30000000: 1 2
        2   20000000: 1 3
        1   10000000: 4
Locations
     1: 0x11 M=1 syscall.Write sensitive/source.go:5:4 s=1
     2: 0x12 M=1 net/http.(*ResponseController).Flush private/path:123:0 s=1
             main.staticWriter.FlushError another/file:1:1 s=1
     3: 0x13 M=1 crypto/tls.(*Conn).clientHandshake tls.go:1:2 s=1
     4: 0x14 M=1
Mappings
1: 0x0/0x1/0x2 no-export test
"""


def test_overlapping_samples_count_once_and_discard_symbols(run):
    empty = RAW.split("nanoseconds\n        3")[0] + "nanoseconds\nLocations\nMappings"
    assert run.cost.parse(empty) == []
    hist = run.cost.parse(RAW)
    numbers = run.cost.counts(hist)
    assert numbers["samples"] == 6 and numbers["symbol"] == 5
    assert numbers["syscall"] == 5 and numbers["proxy_flush"] == numbers["any_flush"] == 3
    assert numbers["handshake"] == numbers["tls"] == 2
    assert all(type(i) is int for pair in hist for i in pair)
    assert run.cost.aggregate([numbers, numbers])["usable"] is False
    for before, after in (("30000000", "1"), ("1 3", "1 5"), ("1 2", "1 private"), ("0x13", "bad"),
                          ("cpu/nanoseconds", "time"), ("3: 0x13", "2: 0x13"), ("Period: 1", "Period: 2")):
        with pytest.raises(ValueError):
            run.cost.parse(RAW.replace(before, after))


def test_integrity_thresholds_and_both_passes_required(run):
    for bad in ([[0, 5], [0, 6]], [[1, 0]], [[-1, 2]], [[True, 5]], [[1 << 40, 2]]):
        with pytest.raises(ValueError):
            run.cost.counts(bad)
    a = {"samples": 100, "symbol": 90, "proxy_flush": 5, "handshake": 6}
    b = dict(a, handshake=4)
    assert run.cost.aggregate([a, b])["review"] == ["proxy_flush"]
    assert not run.cost.aggregate([dict(a, symbol=89), b])["review"]
    assert not run.cost.aggregate([a, dict.fromkeys(a, 0)])["usable"]
    with pytest.raises(ValueError):
        run.cost.aggregate([a])


def test_cost_study_has_all_registered_cases(run):
    plans = run.schedule()
    assert len(plans) == 30 and [p["number"] for p in plans] == list(range(1, 31))
    assert all(s["n"] == 32 and s["pass"] == 0 for s in plans[:6])
    assert all(s["cell"]["workers"] == 4 for s in plans)
    assert [p["cell"] for p in plans[6:18]] == [p["cell"] for p in reversed(plans[18:])]
    assert [p["pass"] for p in plans[6:]] == [1] * 12 + [2] * 12
    assert {p["cell"]["protocol"] for p in plans} == {"h1", "h2", "h3"}
    assert sum(p["n"] for p in plans[6:]) == 79872
    assert len([p for p in plans[6:] if p["cell"]["mode"] == "warm"]) * 4 == 72
