"""Bounded offline tests for the optional private-read comparison."""

import copy
import io
import json
from pathlib import Path

import pytest


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_read_study
    return http3_read_study


def test_only_the_opted_in_go_lab_accepts_the_additional_seeds(study):
    lab = study.mixed.containers
    ready = {"event": "ready", "port": 34001, "netns": 1002, "arm": "go_h3"}
    cid = "a" * 64
    assert lab.shaper(ready, cid, 20261244, study=True)[-2:] == ["20261244", "reads-v1"]
    assert lab.application("go_h3", "reads-mixed", b"input")[-1] == "reads-mixed"
    with pytest.raises(ValueError):
        lab.application("caddy_h3", "reads-mixed", b"input")
    with pytest.raises(ValueError):
        lab.shaper(ready, cid, 20261244)
    with pytest.raises(ValueError):
        lab.shaper({**ready, "arm": "nginx_h2"}, cid, 20261224, study=True)
    for other in (20261220, 20261246, 20261223, 20261244.0, True):
        with pytest.raises(ValueError):
            lab.shaper(ready, cid, other, study=True)
    assert [seed for seed, _ in study.schedule("pairs")] == list(range(20261222, 20261246, 2))
    for seed, _ in study.schedule("pairs"):
        assert study.mixed.profile(seed)["loss_percent_per_direction"] == .5


def metrics():
    return {"connections": {"limit": 32, "peak": 5, "active": 0, "refused": 0},
            "exchanges": {"limit": 64, "peak": 14, "active": 0, "refused": 0},
            "private_reads": {"active": 0, "idle": 2, "peak_idle": 4, "hits": 317,
                              "dials": 204, "remaining_sockets": 0, "idle_limit": 16}}


def test_scope_checks_do_not_credit_missing_reuse_or_open_sockets(study):
    counts = metrics()
    study.resources(counts, "reuse", True)
    with pytest.raises(ValueError):
        study.resources(counts, "reuse", False)
    with pytest.raises(ValueError):
        study.resources(counts, "fresh", True)
    for part, k, v in (("connections", "active", 1), ("exchanges", "refused", 1),
                       ("exchanges", "limit", 128), ("private_reads", "remaining_sockets", 1),
                       ("private_reads", "idle_limit", 17), ("private_reads", "peak_idle", 17),
                       ("private_reads", "active", True), ("private_reads", "hits", 0),
                       ("private_reads", "hits", 9), ("private_reads", "peak_idle", 6),
                       ("private_reads", "dials", 205)):
        altered = copy.deepcopy(counts)
        altered[part][k] = v
        with pytest.raises(ValueError):
            study.resources(altered, "reuse", True)
    counts.pop("private_reads")
    study.resources(counts, "fresh", True)
    with pytest.raises(ValueError):
        study.resources(counts, "reuse", True)


def test_sanitized_postflight_exports_only_the_counter_fields(study):
    import http3_mixed_server as server
    prefix = b"app-engine edge resources "
    wanted = metrics()
    raw = prefix + json.dumps({**wanted, "other": "no export"}).encode() + b"\n"
    result = {}
    server._read_counters(io.BytesIO(b"private startup\n" + raw), result)
    assert result == wanted
    for row in (b"", raw + raw, b"x" * (512 << 10) + raw,
                raw.replace(b'"hits"', b'"extra"'), raw.replace(b'317', b'"non-numeric"')):
        with pytest.raises((ValueError, RuntimeError)):
            server._read_counters(io.BytesIO(row), {})


def test_reversed_pairs_keep_the_denominator_and_require_both_bounds(study):
    def trials(costs, latency):
        result = []
        for i, (seed, order) in enumerate(study.schedule("pairs")):
            for variant in order:
                result.append({"variant": variant, "seed": seed, "status": "PASS",
                               "cpu_ns": 100 if variant == "fresh" else costs[i],
                               "p95_ms": 100 if variant == "fresh" else latency[i]})
        return result

    arms = trials(list(range(77, 89)), [100] * 12)
    assert [a["variant"] for a in arms[:4]] == ["fresh", "reuse", "reuse", "fresh"]
    result = study.compare(arms, "pairs")
    assert result["decision"] == "FURTHER_TESTING_ONLY"
    assert result["cpu_ns"]["interval"] == [.78, .87]
    assert result["cpu_ns"]["median"] == pytest.approx(.825)
    assert result["p95_ms"]["lower_count"] == 0
    for costs, latency in (([91] * 12, [100] * 12), ([80] * 10 + [100] * 2, [100] * 12),
                           ([80] * 12, [100] * 10 + [111] * 2)):
        assert study.compare(trials(costs, latency), "pairs")["decision"] == "HOLD"
    for broken in (arms[:-1], list(reversed(arms)), arms + arms[:1], [dict(arms[0], status="FAIL"), *arms[1:]]):
        with pytest.raises(ValueError):
            study.compare(broken, "pairs")
