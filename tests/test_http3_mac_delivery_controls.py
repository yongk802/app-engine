"""Ensure fair control assignment, normalized counters and isolated Caddy configuration."""
from collections import Counter
import json
from pathlib import Path

import pytest


@pytest.fixture
def controls(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_mac_delivery_controls
    return http3_mac_delivery_controls


@pytest.mark.parametrize("workers,cells,total,primes", [(4, 40, 819200, 2400), (16, 21, 430080, 6720)])
def test_order_and_profiles(controls, workers, cells, total, primes):
    blocks = controls.schedule(workers, False)
    assert len(blocks) == 20 and len(controls.schedule(workers, True)) == 2
    adjacent, successes, outside = Counter(), 0, 0
    for i, block in enumerate(blocks):
        order = block["order"]
        assert block["number"] == i + 1 and sorted(order) == sorted(controls.ARMS)
        adjacent.update(zip(order, order[1:]))
        cases = {k: controls.profiles(block, k) for k in order}
        assert cases["auto"] == cases["two"]
        assert cases["caddy"] == cases["caddy2"] == [c for c in cases["two"] if c["protocol"] == "h3"]
        assert cases["nginx"] == [c for c in cases["two"] if c["protocol"] != "h3"]
        all_cases = [c for rows in cases.values() for c in rows]
        assert len(all_cases) == cells and all(v["workers"] == workers for v in all_cases)
        assert all(v["mode"] == "warm" or workers == 4 and v["workload"] == "small_json" for v in all_cases)
        successes += block["n"] * cells
        outside += sum(c["workers"] for c in all_cases if c["mode"] == "warm")
    assert successes == total and outside == primes
    assert len(adjacent) == 20 and set(adjacent.values()) == {4}
    for i in range(5):
        assert Counter(b["order"][i] for b in blocks) == dict.fromkeys(controls.ARMS, 4)


def test_matched_alternative_reports_same_gain(controls):
    blocks = []
    for spec in controls.schedule(4, False):
        arms = {}
        for name in spec["order"]:
            gain = 2 if name in ("two", "caddy2") else 1
            arms[name] = {controls.screen.cell_key(c): dict.fromkeys(controls.METRICS, gain)
                          for c in controls.profiles(spec, name)}
        blocks.append({"arms": arms})
    effects = controls.comparisons(blocks)
    key = "h3-file_download-warm-4"
    assert effects["two.h3/caddy2.h3"][key]["throughput"]["median"] == 1
    for pair in ("two.h3/auto.h3", "caddy2.h3/caddy.h3", "two.h3/nginx.h2"):
        assert effects[pair][key]["throughput"]["median"] == 2
    assert len(effects) == 14 and all(len(cases) == 4 for cases in effects.values())


def test_overflow_needs_full_workers_and_all_bytes(controls):
    record = dict(limit=8, active=0, peak=8, admitted=25, completed=25, failed=0, fallback=7, chunk=65536,
                  failed_before_eof=0, failed_at_terminal=0)
    controls.trial.saturated_workers(record, 32)
    with pytest.raises(ValueError):
        controls.study.checked_workers(record)
    for key, value in (("limit", 9), ("peak", 7), ("completed", 24), ("admitted", 23), ("failed", 1),
                       ("active", 1), ("fallback", 6), ("chunk", 131072), ("failed_at_terminal", 1)):
        with pytest.raises(ValueError):
            controls.trial.saturated_workers(record | {key: value}, 32)


def test_proxy_only_on_loopback_and_matching_schedule(controls, tmp_path):
    caddy = controls.caddy
    _, *cmd = caddy.mixed.control("caddy_h3", tmp_path, tmp_path, 18700, 18701)
    config = json.loads(Path(cmd[-1]).read_bytes())
    assert config["admin"] == {"disabled": True, "config": {"persist": False}}
    assert config["apps"]["tls"]["session_tickets"]["disabled"] is True
    http = config["apps"]["http"]["servers"]["benchmark"]
    assert http["automatic_https"]["disable"] and http["allow_0rtt"] is False
    assert http["listen"] == ["127.0.0.1:18700"]
    assert http["routes"][0]["handle"][0]["upstreams"] == [{"dial": "127.0.0.1:18701"}]
    log = tmp_path / "control.log"
    row = json.dumps({"msg": 'maxprocs: Honoring GOMAXPROCS="2" as set in environment'}) + "\n"
    log.write_text(row)
    assert caddy.parallelism(log, "caddy2") == 2
    with pytest.raises(ValueError):
        caddy.parallelism(log, "caddy")
    for invalid in ("", row * 2, row.replace("2", "4")):
        log.write_text(invalid)
        with pytest.raises(ValueError):
            caddy.parallelism(log, "caddy2")
