"""Separate lab-only instrumentation comparison. No live sockets or guests."""
import asyncio
import gc
import importlib
import io
import json
import weakref
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LAB = SCRIPTS / "http3-buffer-lab"


@pytest.fixture
def lab(monkeypatch):
    for path in (SCRIPTS, LAB, LAB / "isolated"):
        monkeypatch.syspath_prepend(str(path))
    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "7777")
    return SimpleNamespace(**{name: importlib.import_module(name) for name in (
        "dispatch_engine", "observe_engine", "queue_changes", "instrument_cost",
    )})


@pytest.mark.asyncio
async def test_independent_stream_clocks_bytes_and_close(lab, monkeypatch):
    trace = lab.dispatch_engine
    candidate = lab.instrument_cost

    async def collect(factory, module):
        ticks = iter((100, 110, 120, 130))
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks)))
        closed = []

        class Source(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b""
                await asyncio.sleep(0)
                yield b"first"
                yield b"last"

            async def aclose(self):
                closed.append(True)

        async def read():
            span = [1, 2, 3, 0, 0]
            stream = factory(Source(), span)
            assert isinstance(stream, httpx.AsyncByteStream)
            try:
                return [chunk async for chunk in stream], span
            finally:
                await stream.aclose()

        results = await asyncio.gather(read(), read())
        assert next(ticks, None) is None and closed == [True, True]
        return results

    assert await collect(trace.timed_stream, trace) == await collect(candidate.TimedStream, candidate)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read", "close", "cancel"])
async def test_stream_failure_and_cancellation_are_not_replayed(lab, failure):
    async def exercise(factory):
        entered = asyncio.Event()
        events = []

        class Source(httpx.AsyncByteStream):
            async def __aiter__(self):
                events.append("read")
                yield b"content"
                entered.set()
                if failure == "cancel":
                    await asyncio.Event().wait()
                if failure == "read":
                    raise httpx.ReadError("fixture")

            async def aclose(self):
                events.append("close")
                if failure == "close":
                    raise httpx.CloseError("fixture")

        async def run(stream):
            try:
                async for chunk in stream:
                    events.append(chunk)
            finally:
                await stream.aclose()

        task = asyncio.create_task(run(factory(Source(), [1, 2, 3, 0, 0])))
        if failure == "cancel":
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
        with pytest.raises({"read": httpx.ReadError, "close": httpx.CloseError, "cancel": asyncio.CancelledError}[failure]):
            await task
        assert events == ["read", b"content", "close"]

    await exercise(lab.dispatch_engine.timed_stream)
    await exercise(lab.instrument_cost.TimedStream)


@pytest.mark.asyncio
async def test_one_stream_type_does_not_retain_the_previous_source(lab):
    cls = lab.instrument_cost.TimedStream
    source = httpx.ByteStream(b"ok")
    ref = weakref.ref(source)
    stream = cls(source, [1, 2, 3, 0, 0])
    assert type(stream) is cls
    await stream.aclose()
    del source, stream
    assert ref() is None
    gc.collect()
    assert ref() is None


@pytest.mark.parametrize("fast", [False, True])
def test_every_tls_observation_matches_control(lab, monkeypatch, tmp_path, fast):
    observer, q = lab.observe_engine, lab.queue_changes
    sample = lab.instrument_cost.idle_sampler(observer)
    now = 1
    monkeypatch.setattr(observer, "time", SimpleNamespace(monotonic_ns=lambda: now, time_ns=lambda: now))
    a, b = (observer.Staging(io.StringIO()) for _ in range(2))
    calls = [[], []]
    for stage, record in zip((a, b), calls, strict=True):
        stage.mcp_probe = SimpleNamespace(observe=lambda owner, values, r=record: r.append((owner, values)))
    for name in ("a", "b"):
        (tmp_path/name).mkdir(mode=0o700)
    with q.Table(tmp_path/"a", create=True, fast=fast) as left, q.Table(tmp_path/"b", create=True, fast=fast) as right:
        a.changes, b.changes = left, right
        for port in (observer.MCP+1, observer.MCP):
            first, second = (type("Protocol", (), {})() for _ in range(2))
            # Drain a largest owner, report at zero and exercise selector-only
            # frames on each prefix before teardown.
            for i, (owner, size, selector) in enumerate((
                (first, 0, 0), (first, 0, 0), (first, 8192, 0), (second, 1024, 0),
                (first, 256, 0), (first, 0, 0), (first, 0, 0), (second, 0, 3),
                (second, 0, 0), (second, 0, 0), (second, 0, 0), (first, 16, 0),
            )):
                now += observer.REPORT_INTERVAL_NS if i in (1, 6, 9) else 1
                reads = []
                owner._transport = SimpleNamespace(
                    get_extra_info=lambda key, p=port: ("localhost", p),
                    get_write_buffer_size=lambda log=reads, n=selector: log.append("selector") or n,
                )
                owner._incoming = SimpleNamespace(pending=size)
                owner._outgoing = SimpleNamespace(pending=size*2)
                owner._write_buffer_size = size
                owner._sslobj = SimpleNamespace(pending=lambda log=reads, n=size: log.append("pending") or n)
                observer.sample(owner, staging=a)
                sample(owner, staging=b)
                assert reads == ["pending", "selector"] * 2
                assert left.capture() == right.capture()
                assert a.live == b.live and a.gauges == b.gauges and calls[0] == calls[1]
                assert a.next_report == b.next_report and a.output.getvalue() == b.output.getvalue()
            first._transport = None
            observer.sample(first, staging=a)
            sample(first, staging=b)
            assert left.capture() == right.capture() and not a.live and not b.live
        assert set(a.gauges) == set(q.ENGINE) and a.version == b.version > 0
        assert len(a.output.getvalue().splitlines()) == 6
        for row in a.output.getvalue().splitlines():
            assert row.startswith(observer.PREFIX)
            assert json.loads(row.removeprefix(observer.PREFIX))["provider"] == "asyncio_ssl"


@pytest.mark.asyncio
async def test_microprofile_checks_each_arm_separately(lab):
    import tracemalloc

    profile = importlib.import_module("profile_instrument_cost")
    prior = gc.isenabled(), tracemalloc.is_tracing()
    result = await profile.compare(cycles=1, pairs=2)
    assert (gc.isenabled(), tracemalloc.is_tracing()) == prior
    assert result["schema"] == "app-engine.instrument-cost.v1"
    assert result["fixture"]["short_bytes"] == len(b'{"ok":true}')
    assert result["fixture"]["upload_bytes"] == 1 << 20
    for case in ("stream", "tls"):
        rows = [row for row in result["trials"] if row["case"] == case]
        assert [row["variant"] for row in rows] == ["control", case, case, "control"]
        assert len({row["state_sha256"] for row in rows}) == 1
        assert all(row["cpu_ns"] > 0 and row["traced_peak_bytes"] > 0 for row in rows)
        assert all(row["traced_live_blocks"] >= 0 for row in rows)
        if case == "stream":
            assert all(row["observations"] == 102 for row in rows)
    with pytest.raises(ValueError):
        await profile.compare(cycles=0, pairs=1)
