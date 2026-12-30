"""Offline bounded-slot replay. No simulated admission counts as a delivery."""
import hashlib
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
PINS = {
    "slot-opportunities.json": "ec33f5c0bbabdb52785cad584b70ed18e4645f2bac1b56767a733675d9d17d3e",
    "slot-replay-9589f65.json": "0ddf9c76fb739fbb3e15f62765aa3021befc28b1068332a11abe862e14387d10",
    "slot-control-9589f65.json": "a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098",
    "slot-wait-9589f65.json": "8ec47ea362c776ad093fc37cea2864d42c04888aafc008edaa3b02a4f0449783",
}
REV = "9589f65c40949a3ed2d305f96f1dba2dc4c067bd"


def read(key):
    path = RESULTS / (key + ".json")
    assert not path.is_symlink()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINS[path.name]
    return json.loads(data)


def test_compile_identity_and_independent_short_window_replay():
    control = read("slot-control-9589f65")
    wait = read("slot-wait-9589f65")
    assert control["edge"] == wait["edge"]
    assert control["resource-client"]["sha256"] != wait["resource-client"]["sha256"]
    for build in (control, wait):
        assert set(build) == {"edge", "resource-client"}
        for binary in build.values():
            assert binary["vcs.revision"] == REV and binary["vcs.modified"] == "false"
            assert (binary["version"], binary["GOOS"], binary["GOARCH"]) == ("go1.27.5", "linux", "arm64")
    windows = read("slot-opportunities")
    replay = read("slot-replay-9589f65")
    assert replay["source"] == REV and replay["compiler"] == "go version go1.27.5 darwin/arm64"
    assert replay["kind"] == "synthetic" and replay["go_default"] is False and replay["release"] == "BLOCKED"
    assert replay["inputs_sha256"] == PINS["slot-opportunities.json"] and windows["units"] == "ns"
    totals = {"shared": (36, 16, 12, 8), "isolated-pair-01-control": (47, 33, 12, 2)}
    assert set(replay["cases"]) == set(totals)
    for name, counts in totals.items():
        row, spans = replay["cases"][name], windows[name]
        assert tuple(row[k] for k in ("offers", "admitted", "expired", "late")) == counts
        assert row["offers"] == len(spans) == row["admitted"] + row["expired"] + row["late"]
        assert row["late"] == sum(wake >= 100_000_000 for wake, _ in spans)
        assert len(row["wait_ns"]) == row["admitted"]
        assert row["wait_ns"] == sorted(hold for wake, hold in spans if wake + hold < 100_000_000)
        assert len(row["passed"]) == 15 and "TestShortSlotDeadlineRaces" in row["passed"]
        assert "TestShortSlotSeries/held_through_emit" in row["passed"]
