"""Bounded, opt-in scheduling evidence in the disposable transport lab."""
import asyncio
import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "scripts" / "http3-buffer-lab"


@pytest.fixture(autouse=True)
def observer_paths(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))


def test_overlay_requires_the_joint_observer_and_anchors(tmp_path):
    overlay = importlib.import_module("build_overlay")
    with pytest.raises(ValueError):
        overlay.create_overlay(tmp_path, dispatch=True)
    patch = importlib.import_module("dispatch_overlay")
    with pytest.raises(ValueError):
        patch.client("package main")
    with pytest.raises(ValueError):
        patch.bridge("package main")


@pytest.mark.asyncio
async def test_asgi_stamps_only_the_authentic_managed_span_and_removes_untrusted_values():
    trace = importlib.import_module("dispatch_engine")

    async def exchange(path, status, upstream):
        sent = []

        async def app(scope, receive, send):
            if upstream:
                with trace.upstream():
                    await asyncio.sleep(0)
            await send({"type": "http.response.start", "status": status,
                        "headers": [(trace.HEADER, b"untrusted"), (b"content-length", b"2")]})
            await send({"type": "http.response.body", "body": b"ok"})

        async def record(msg):
            sent.append(msg)

        await trace.instrument(app)({"path": path, "type": "http"}, None, record)
        assert sent[-1]["body"] == b"ok"
        return sent[0]["headers"]

    a, b = await asyncio.gather(*(exchange("/api/app-engine/sessions/lab/proxy/short", 200, True) for _ in range(2)))
    for result in a, b:
        assert len(result) == 2
        assert result[0] == (b"content-length", b"2")
        times = [int(n) for n in dict(result)[trace.HEADER].split(b",")]
        assert times == sorted(times) and len(times) == 4 and min(times) > 0
    assert a != b
    for suffix, status, upstream in (("other", 200, True), ("short", 401, False), ("upload", 200, False)):
        result = await exchange("/api/app-engine/sessions/lab/proxy/" + suffix, status, upstream)
        assert trace.HEADER not in dict(result)


def test_helper_and_loop_threads_must_share_the_engine_mask(monkeypatch):
    vm = importlib.import_module("dispatch_vm")
    engine_threads = {121, 144}
    assigned = {}
    monkeypatch.setattr(vm.os, "sched_setaffinity", lambda tid, cores: assigned.update({tid: cores}), raising=False)
    monkeypatch.setattr(vm.os, "sched_getaffinity", assigned.__getitem__, raising=False)
    vm.pin_engine(engine_threads, {3})
    assert assigned == {121: {3}, 144: {3}}


@pytest.mark.asyncio
async def test_body_meter_preserves_every_byte_and_closes_exactly_once():
    probe = importlib.import_module("dispatch_engine")
    import httpx

    closed = []

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"part one"
            yield b"part two"

        async def aclose(self):
            closed.append(True)

    span = [1, 2, 3, 0, 0]
    stream = probe.timed_stream(Source(), span)
    assert [v async for v in stream] == [b"part one", b"part two"]
    assert span[4] >= span[3] > span[2]
    await stream.aclose()
    assert closed == [True]


def test_placement_rejects_missing_or_shared_cpu_in_split():
    vm = importlib.import_module("dispatch_vm")
    assert vm.masks("shared", {0, 1, 2, 3}) == ({0, 1, 2, 3}, {0, 1, 2, 3})
    assert vm.masks("wire", {0, 1, 2, 3}) == vm.masks("shared", {0, 1, 2, 3})
    assert vm.masks("split", {0, 1, 2, 3}) == ({3}, {0, 1, 2})
    with pytest.raises(ValueError):
        vm.masks("split", {0, 1, 2})
    with pytest.raises(ValueError):
        vm.masks("unknown", {0, 1, 2, 3})


def test_deadline_probe_skips_lost_ticks_without_a_catch_up_burst():
    vm = importlib.import_module("dispatch_vm")
    assert vm.next_tick(100, 100, 20) == 120
    assert vm.next_tick(100, 159, 20) == 160
    assert vm.next_tick(100, 160, 20) == 180


def test_private_socket_pairs_use_one_fresh_socket_and_never_disable_nodelay():
    import socket

    trace = importlib.import_module("dispatch_engine")

    class Sock:
        def __init__(self, setting):
            self.setting = setting

        def getsockopt(self, level, key):
            assert (level, key) == (socket.IPPROTO_TCP, socket.TCP_NODELAY)
            return self.setting

        def setsockopt(self, level, key, value):
            assert (level, key, value) == (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.setting = value

    assign = trace.SocketPairs()
    with pytest.raises(RuntimeError):
        assign.observe(Sock(1))
    values = []
    for _ in range(40):
        sock = Sock(0)
        assert assign.observe(sock) == len(values)+1
        values.append(sock.setting)
    assert set(zip(values[::2], values[1::2])) == {(0, 1), (1, 0)}


@pytest.mark.asyncio
async def test_private_socket_probe_only_touches_successful_short_responses():
    trace = importlib.import_module("dispatch_engine")
    sockets = []

    class Pulse:
        def start(self):
            pass

        def before_headers(self, scope):
            sockets.append(scope["path"])

    async def app(scope, receive, send):
        with trace.upstream():
            pass
        await send({"type": "http.response.start", "status": scope["status"], "headers": []})

    async def ignore(msg):
        pass

    measured = trace.instrument(app, Pulse())
    path = "/api/app-engine/sessions/test/proxy/"
    for op, status in (("upload", 200), ("short", 403), ("short", 200)):
        await measured({"path": path + op, "type": "http", "status": status}, None, ignore)
    assert sockets == [path+"short"]
