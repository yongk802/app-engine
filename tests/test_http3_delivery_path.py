"""Prove assignment, protection, lifecycle and negative controls offline."""
from collections import Counter
from pathlib import Path

import pytest


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_path
    return run_http3_delivery_path


def test_counterbalanced_delivery_probes_and_timing(runner):
    path = runner.path
    pre, timing = path.schedule("probe"), path.schedule("timing")
    assert len(pre) == 2 and len(timing) == 16
    assert [s["n"] for s in pre] == [32, 32] and all(s["n"] == 200 for s in timing)
    assert all(s["modes"] == ["warm"] and sorted(s["order"]) == sorted(path.ARMS) and
               sorted(s["workloads"]) == ["file_download", "small_json"] for s in pre + timing)
    assert {s["seed"] for s in pre} == {20261222, 20261224}
    adjacent = Counter()
    for i, spec in enumerate(timing):
        assert spec["number"] == i + 1
        adjacent.update(zip(spec["order"], spec["order"][1:]))
    assert len(adjacent) == 12 and set(adjacent.values()) == {4}
    for slot in range(4):
        counts = Counter((s["order"][slot], s["seed"], s["workloads"][0]) for s in timing)
        assert len(counts) == 16 and set(counts.values()) == {1}
    for specs, total, primes in ((pre, 512, 64), (timing, 25600, 512)):
        assert sum(s["n"] * len(s["workloads"]) * len(path.ARMS) for s in specs) == total
        assert sum(len(s["workloads"]) * len(path.ARMS) * 4 for s in specs) == primes
    with pytest.raises(ValueError):
        path.schedule("other")


def test_nothing_published_or_shared_and_shaper_port_and_seeds_locked(runner):
    spec = runner.path.schedule("probe")[0]
    for name in runner.path.ARMS:
        args = runner.application("probe", spec, name, b"test")
        assert args[:3] == ["--network=none", "--user=65534:65534", "--init"]
        assert runner.inputs.IMAGE in args
        assert not any(v.startswith(("-p", "--publish", "--mount", "--privileged", "--cap-add", "-v")) for v in args)
        assert args[-3:] == ["probe", "1", name]
        ready = dict(event="ready", port=30000, arm=runner.path.ROLES[name], netns=4026536000)
        shape = runner.box.shaper(ready, "0" * 64, spec["seed"])
        assert shape[0] == "--network=container:" + "0" * 64
        assert shape[-3:] == ["tcp" if name == "nginx" else "udp", "30000", str(spec["seed"])]
        assert "--cap-add=NET_ADMIN" in shape and "--privileged" not in shape
        for field in (dict(port=80), dict(netns=4026531993), dict(arm="custom")):
            with pytest.raises(ValueError):
                runner.box.shaper(ready | field, "0" * 64, spec["seed"])
        with pytest.raises(ValueError):
            runner.box.shaper(ready, "0" * 64, 20261226)
    for altered in (spec | {"n": 1}, spec | {"modes": ["fresh"]}, spec | {"seed": 1}):
        with pytest.raises(ValueError):
            runner.application("probe", altered, "stock", b"test")


def test_never_accept_one_percent_or_unrestored_link(runner):
    mixed = runner.mixed
    seed = runner.path.SEEDS[0]
    baseline = dict(event="end", profile=mixed.profile(seed), restored=True, status="PASS", stage="finished",
                    protocol="udp", seed=seed)
    for direction in mixed.DIRECTIONS:
        def result(percent, selected=direction):
            ratios = {key: percent if key == selected else 0.5 for key in mixed.DIRECTIONS}
            stats = {key: dict(bytes=150000, packets=10000 - round(p * 100), drops=round(p * 100))
                     for key, p in ratios.items()}
            return baseline | dict(observed_loss_percent=ratios, counters=stats)
        assert mixed.verify_shape(result(0.99), "go_h3", None, seed, True)
        assert not mixed.verify_shape(result(1.0), "go_h3", None, seed, True)
        for patch in (dict(restored=False), dict(protocol="tcp"), dict(seed=seed + 2),
                      dict(profile=mixed.profile(seed) | {"loss_percent_per_direction": 1}),
                      dict(observed_loss_percent={k: 0.5 for k in mixed.DIRECTIONS})):
            with pytest.raises(ValueError):
                mixed.verify_shape(result(0.99) | patch, "go_h3", None, seed, True)


def test_capture_preserves_stopped_block_and_never_restarts(tmp_path, monkeypatch, runner):
    spec = runner.path.schedule("timing")[0]
    plan = {"inputs": {"source": "clean"}}
    called = []

    def stopped(docker, work, raw, arm, spec, plan):
        called.append(arm["name"])
        arm.update(stage="restore", result={"cells": [{"errors": 1}]})
        raise ValueError("private detail")

    monkeypatch.setattr(runner.stage, "identity", lambda: "clean")
    monkeypatch.setattr(runner, "exchange", stopped)
    with pytest.raises(ValueError):
        runner.capture(None, tmp_path, spec, plan, b"payload")
    record = runner.ref.load(tmp_path / "block-01.json.gz")
    assert record["status"] == "stopped" and record["error"] == "ValueError"
    arm, = record["arms"]
    assert called == spec["order"][:1] and arm["stage"] == "restore"
    assert arm["result"]["cells"] == [{"errors": 1}]
    assert "private detail" not in str(record) and "payload" not in str(record)


def test_guest_never_runs_driver_before_permitted_window(runner, monkeypatch, tmp_path):
    path = runner.path
    events = []

    class Clock:
        def calibrate(self):
            return {}

    class Input:
        def readline(self, maximum):
            events.append("wait")
            return b"wrong\n"

    def launch(row, spec, clock, host, probe, root, *, window):
        with window("go_h3", 35000, None, None):
            pytest.fail("measurement without shaper")

    from types import SimpleNamespace
    monkeypatch.setattr(path, "sys", SimpleNamespace(argv=["guest", "probe", "1", "worker"],
                                                        stdin=SimpleNamespace(buffer=Input())))
    monkeypatch.setattr(path, "os", SimpleNamespace(stat=lambda _: SimpleNamespace(st_ino=4026536000)))
    monkeypatch.setattr(path.guest, "ROOT", tmp_path)
    monkeypatch.setattr(path.guest, "runtime", lambda: {})
    monkeypatch.setattr(path.guest, "Linux", Clock)
    monkeypatch.setattr(path.guest, "emit", lambda **r: events.append(r["event"]))
    monkeypatch.setattr(path.guest, "launch", launch)
    with pytest.raises(SystemExit) as stopped:
        path.main()
    assert stopped.value.code == 1 and events == ["ready", "wait", "end"]


def test_shaper_and_confirmed_engine_tree_are_pinned(runner):
    assert runner.stage.sha(runner.box.SHAPER) == runner.proof.SHAPER
    folder = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery"
    earlier = runner.ref.load(folder / "mac-overflow-confirmation/plan.json.gz")
    assert runner.proof.ARCHIVES["candidate"] == earlier["archives"]["checked"]["archive"]


def test_diagnostics_only_count_bounded_literals_and_preserve_writer_offset(runner, tmp_path):
    path = runner.path
    with (tmp_path / "proxy").open("w+b") as stream:
        stream.write(b'[error] upstream prematurely closed connection while reading response header from upstream, '
                     b'request: "GET /api/engine HTTP/2.0", example-sensitive-data\n')
        stream.flush()
        pos = stream.tell()
        counts = path.counts(stream, path.PROXY)
        assert stream.tell() == pos
        assert {k: v for k, v in counts.items() if v} == {
            "error": 1, "early_close": 1, "during_headers": 1, "metadata": 1,
        }
        assert "sensitive" not in str(counts)
        stream.truncate(path.LIMIT)
        with pytest.raises(ValueError):
            path.counts(stream, path.PROXY)


def test_diagnostics_fail_closed(runner):
    path = runner.path
    engine = dict.fromkeys(path.ENGINE, 0)
    proxy = dict.fromkeys(path.PROXY, 0)
    valid = {"engine_errors": engine, "proxy_errors": proxy}
    check = runner.proof.check_diagnostics
    check(valid, "nginx")
    check(valid, "caddy")
    check({"engine_errors": engine}, "worker")
    for values in ({"engine_errors": engine}, valid | {"proxy_errors": {}},
                   valid | {"engine_errors": engine | {"error": False}},
                   valid | {"engine_errors": engine | {"asgi": 1}},
                   valid | {"proxy_errors": proxy | {"reset": 1}},
                   valid | {"proxy_errors": proxy | {"secret": 0}}):
        with pytest.raises(ValueError):
            check(values, "nginx")
    with pytest.raises(ValueError):
        check(valid, "stock")


def test_clean_teardown_cannot_mark_failed_work_as_passing(tmp_path, monkeypatch, runner):
    spec = runner.path.schedule("probe")[0]
    plan = {"inputs": {"source": "clean"}}

    def finished(docker, work, raw, arm, spec, plan):
        arm.update(stage="finished", status="PASS", cleanup={"app": "absent", "shape": "absent"},
                   guest={"event": "end", "stage": "finished", "status": "PASS"}, result={"cells": []})

    monkeypatch.setattr(runner.stage, "identity", lambda: "clean")
    monkeypatch.setattr(runner, "exchange", finished)
    with pytest.raises(KeyError):
        runner.capture(None, tmp_path, spec, plan, b"payload")
    block = runner.ref.load(tmp_path / "block-01.json.gz")
    arm, = block["arms"]
    assert arm["status"] == "FAIL" and arm["guest"]["status"] == "PASS" and block["status"] == "stopped"
