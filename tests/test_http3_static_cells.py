"""Offline tests for the registered conventional request cells."""
import copy
import hashlib
from pathlib import Path

import pytest


@pytest.fixture
def cells(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_static_cells
    return http3_static_cells


def test_schedule_balanced_in_each_complete_pair(cells):
    assert cells.schedule(1, False) == cells.schedule(1, False)
    for n in range(1, 25, 2):
        for control in [True, False]:
            odd, even = (cells.schedule(i, control) for i in (n, n + 1))
            assert [x["arm"] for x in odd] == [x["arm"] for x in reversed(even)]
            for group in [odd, even]:
                assert sum(len(x["cells"]) for x in group) == (108 if control else 144)
                for protocol in ["plain", "h1", "h2"]:
                    trials = [[c for c in arm["cells"] if c["protocol"] == protocol] for arm in group]
                    trials = [a for a in trials if a]
                    assert len(trials) == (2 if protocol == "plain" or control else 3)
                    assert all(items == trials[0] and len(items) == 18 for items in trials)
                    assert len({(x["mode"], x["workload"], x["workers"]) for x in trials[0]}) == 18
    for n in [0, 25, True]:
        with pytest.raises(ValueError):
            cells.schedule(n, False)


def make(cells, protocol="h2", mode="warm"):
    spec = {"workers": 1, "protocol": protocol, "workload": "small_json", "mode": mode}
    data = b'{"name":"app-engine","version":"0.3.6"}'
    raw = {"worker": 0, "latency_ns": 15000, "ttfb_ns": 13000, "connect_ns": 130, "handshake_ns": 410,
           "bytes": len(data), "http": "HTTP/2.0", "status": 200, "alpn": "h2", "tls": "TLS1.3",
           "group": "X25519MLKEM768", "cipher": "TLS_AES_128_GCM_SHA256", "resumed": False,
           "reused": False, "dials": 1, "handshakes": 1, "error": ""}
    if protocol != "h2":
        raw.update(http="HTTP/1.1", alpn="http/1.1")
    if protocol == "plain":
        raw.update(alpn="", tls="", group="", cipher="", handshakes=0, handshake_ns=0)
    sample = copy.deepcopy(raw)
    if mode == "warm":
        sample.update(reused=True, dials=0, handshakes=0, handshake_ns=0, connect_ns=0)
    report = {**spec, "warmups": [raw] if mode == "warm" else [], "event": "result", "requests": 1,
              "samples": [sample], "errors": 0, "successes": 1, "elapsed_ns": 18000,
              "expected_bytes": len(data), "expected_sha256": hashlib.sha256(data).hexdigest()}
    return spec, report


@pytest.mark.parametrize("protocol", ["plain", "h1", "h2"])
@pytest.mark.parametrize("mode", ["fresh", "warm"])
def test_accepts_only_complete_handshake_and_byte_verified_rows(cells, protocol, mode):
    spec, report = make(cells, protocol, mode)
    cell = cells.compact(spec, 1, report)
    assert cell["n"] == cell["successes"] == 1 and cell["p99_ns"] is None
    assert cell["errors"] == 0 and cell["latency_ns"] == [15000]
    for key, value in [("bytes", 3), ("dials", 2), ("latency_ns", 1), ("status", 407), ("group", "X25519"),
                       ("alpn", "h3"), ("http", "HTTP/3.0"), ("resumed", True), ("worker", 1),
                       ("reused", mode == "fresh"), ("handshake_ns", -1), ("handshakes", 4)]:
        changed = copy.deepcopy(report)
        changed["samples"][0][key] = value
        with pytest.raises(ValueError):
            cells.compact(spec, 1, changed)
    for key in ("expected_bytes", "expected_sha256", "elapsed_ns", "samples"):
        with pytest.raises(ValueError):
            cells.compact(spec, 1, {**report, key: None})


def test_nearest_rank_and_unexpected_outcomes_survive(cells):
    spec, data = make(cells)
    data.update(requests=1000, successes=1000, elapsed_ns=1_000_000_000)
    data["samples"] = [{**data["samples"][0], "latency_ns": 15000 + i} for i in range(1000)]
    cell = cells.compact(spec, 1000, data)
    assert (cell["p95_ns"], cell["p99_ns"], cell["p999_ns"]) == (15949, 15989, None)
    data.update(successes=999, errors=1)
    data["samples"][0].update(error="timeout", bytes=0, status=0)
    cell = cells.compact(spec, 1000, data)
    assert cell["errors"] == 1 and cell["n"] == 1000 and cell["p99_ns"] is None
    assert cell["failures"] == [{"index": 0, "status": 0, "reason": "timeout"}]


def test_line_frames_are_bounded_and_cannot_be_forged_by_extra_keys(cells):
    assert cells.decode(b'{"event":"ready","primed":1,"errors":0}\n', 4096)["primed"] == 1
    for data in (b'{"x":0,"x":1}\n', b'{}', b'[]\n', b'{"event":"ready"}\n{}\n', b'{"x":NaN}\n'):
        with pytest.raises(ValueError):
            cells.decode(data, 4096)
    with pytest.raises(ValueError):
        cells.decode(b'{"event":"ready"}\n', 10)


@pytest.mark.parametrize("mode", ["warm", "fresh"])
def test_h3_requires_explicit_delivery_study_and_actual_wire_proof(cells, mode):
    spec, report = make(cells, "h3", mode)
    with pytest.raises(ValueError):
        cells.compact(spec, 1, report, allow_h3=True)
    for row in report["warmups"] + report["samples"]:
        row.update(http="HTTP/3.0", alpn="h3")
    with pytest.raises(ValueError):
        cells.compact(spec, 1, report)
    good = cells.compact(spec, 1, report, allow_h3=True)
    assert good["http"] == "HTTP/3.0" and good["alpn"] == "h3"
    for key, value in [("group", "X25519"), ("alpn", "h2"), ("http", "HTTP/2.0"),
                       ("resumed", True), ("reused", mode != "warm"), ("bytes", 1)]:
        bad = copy.deepcopy(report)
        bad["samples"][0][key] = value
        with pytest.raises(ValueError):
            cells.compact(spec, 1, bad, allow_h3=True)
