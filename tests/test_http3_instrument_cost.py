"""Separate lab-only instrumentation comparison. No live sockets or guests."""
import argparse
import asyncio
import gc
import importlib
import importlib.util
import io
import json
import os
import tracemalloc
import weakref
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
LAB = SCRIPTS / "http3-buffer-lab"
posix_only = pytest.mark.skipif(os.name != "posix", reason="Lab ledger and verifier use fcntl and resource")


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


@posix_only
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
async def test_stream_allocation_state_is_taken_after_tracing(lab, monkeypatch):
    profile = importlib.import_module("profile_instrument_cost")
    original = profile.Streams.state
    states = []

    def record(subject):
        states.append((subject.size, gc.isenabled(), tracemalloc.is_tracing()))
        return original(subject)

    monkeypatch.setattr(profile.Streams, "state", record)
    row = await profile.trial("stream", "stream", 2, (b"a", b"bc"))
    assert states == [(208, True, False), (104, True, False)]
    assert row["allocation_state_sha256"] != row["state_sha256"]


@pytest.mark.asyncio
async def test_microprofile_rejects_allocation_only_drift(lab, monkeypatch):
    profile = importlib.import_module("profile_instrument_cost")

    async def drift(case, variant, cycles, bodies):
        return {"case": case, "variant": variant, "observations": cycles,
                "allocation_observations": 1, "state_sha256": "same", "allocation_state_sha256": variant}

    monkeypatch.setattr(profile, "trial", drift)
    with pytest.raises(ValueError, match="allocation"):
        await profile.compare(cycles=2, pairs=1)


@posix_only
@pytest.mark.asyncio
async def test_microprofile_checks_each_arm_separately(lab):
    profile = importlib.import_module("profile_instrument_cost")
    prior = gc.isenabled(), tracemalloc.is_tracing()
    result = await profile.compare(cycles=1, pairs=2)
    assert (gc.isenabled(), tracemalloc.is_tracing()) == prior
    assert result["schema"] == "app-engine.instrument-cost.v1"
    assert result["fixture"]["short_bytes"] == len(b'{"ok":true}')
    assert result["fixture"]["upload_bytes"] == 1 << 20
    for case in ("stream", "tls", "tls_idle"):
        rows = [row for row in result["trials"] if row["case"] == case]
        candidate = "stream" if case == "stream" else "tls"
        assert [row["variant"] for row in rows] == ["control", candidate, candidate, "control"]
        assert len({row["state_sha256"] for row in rows}) == 1
        assert all(row["allocation_state_sha256"] == row["state_sha256"] for row in rows)
        assert all(row["cpu_ns"] > 0 and row["traced_peak_bytes"] > 0 for row in rows)
        assert all(row["traced_live_blocks"] >= 0 for row in rows)
        if case == "stream":
            assert all(row["observations"] == 102 for row in rows)
    with pytest.raises(ValueError):
        await profile.compare(cycles=0, pairs=1)


@pytest.fixture
def launcher(lab):
    spec = importlib.util.spec_from_file_location("cost_launcher", LAB / "isolated" / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["control", "stream", "tls", "both"])
def installed_receipt(lab, request):
    variant = request.param
    observer = SimpleNamespace(**vars(lab.observe_engine))
    trace = SimpleNamespace(**vars(lab.dispatch_engine))
    receipt = lab.instrument_cost.install(variant, observer, trace)
    assert receipt["variant"] == variant
    assert (trace.timed_stream is not lab.dispatch_engine.timed_stream) == (variant in ("stream", "both"))
    assert (observer.sample is not lab.observe_engine.sample) == (variant in ("tls", "both"))
    return receipt


@pytest.mark.parametrize("reader", ["fixed", "control"])
def test_distinct_cost_cohort_requires_explicit_flag(launcher, reader, installed_receipt):
    cli = ["group", "trial", "private", "--upload-study", reader, "--isolate-client"]
    original = launcher.guest_flags(launcher.options(cli))
    option = ["--instrument-cost", installed_receipt["variant"]]
    assert launcher.guest_flags(launcher.options(cli + option)) == original + option
    flags = launcher.guest_flags(launcher.options(cli + option + ["--smoke"]))
    assert flags[3:8] == ["2", "--measure", "20", "--sample", "0.5"]
    assert launcher.cpu_count(flags) == 5


@posix_only
@pytest.mark.parametrize("reader", ["fixed", "control"])
def test_distinct_cost_cohort_requires_engine_confirmation(tmp_path, reader, installed_receipt):
    import http3_upload_diagnostic as registered
    import verify_http3_resource_policy as verify

    receipt = installed_receipt
    variant = receipt["variant"]
    args = argparse.Namespace(
        instrument_cost=variant, upload_study=True, isolate_client=True, dispatch="private",
        queue_periodic=reader == "fixed", queue_changes=True, queue_fast=True, mcp_discovery=False,
        warmup=300, measure=1200, sample=5, joint=True, live_buffers=True, backpressure=True,
        direct_scan=False, cancel_repetitions=0, tcp_unsent=True, loss_every=200,
        execution_capacity_only=False, equal_expiry_control=False,
    )
    verify.validate_dedicated_options(args, argparse.ArgumentParser())
    env, report = {}, {}
    verify.record_upload_profile(args, report)
    verify.configure_lab(env, args, tmp_path, report)
    assert env["LAB_INSTRUMENT_COST"] == variant
    assert report["instrument_cost"] == {"reader": reader, "variant": variant}
    assert "upload_diagnostic" not in report
    with pytest.raises(ValueError, match="wrong upload diagnostic"):
        registered.identify(report)

    with pytest.raises(FileNotFoundError):
        verify.check_instrument_receipt(tmp_path, report)
    path = tmp_path / "instrument-cost.json"
    path.write_text(json.dumps(dict(receipt, stream=not receipt["stream"])))
    with pytest.raises(RuntimeError, match="observer"):
        verify.check_instrument_receipt(tmp_path, report)
    path.write_text(json.dumps(receipt))
    verify.check_instrument_receipt(tmp_path, report)
    assert report["instrument_cost"]["engine"] == receipt

    args.instrument_cost = None
    env, report = {}, {}
    verify.record_upload_profile(args, report)
    verify.configure_lab(env, args, tmp_path, report)
    assert report["upload_diagnostic"] == reader and "instrument_cost" not in report
    assert "LAB_INSTRUMENT_COST" not in env


def test_illegal_observer_cohorts_fail_before_startup(lab, launcher):
    for flags in ([], ["--p04"], ["--p04-control"], ["--upload-study", "fixed"],
                  ["--upload-study", "control", "--isolate-client", "--mcp-discovery"]):
        with pytest.raises(SystemExit):
            launcher.options(["group", "trial", "private", "--instrument-cost", "tls", *flags])
    with pytest.raises(ValueError):
        lab.instrument_cost.install("unknown", lab.observe_engine, lab.dispatch_engine)


@posix_only
def test_verifier_rejects_illegal_observer_cohorts(lab):
    import verify_http3_resource_policy as verify

    for switches in ({"isolate_client": False, "upload_study": True},
                     {"isolate_client": True, "upload_study": False}):
        with pytest.raises(SystemExit):
            verify.validate_dedicated_options(
                argparse.Namespace(instrument_cost="tls", **switches), argparse.ArgumentParser())


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["short", "upload", "events"])
async def test_real_timing_hooks_preserve_pulses_headers_and_socket_policy(lab, monkeypatch, path):
    trace, observer, cost = lab.dispatch_engine, lab.observe_engine, lab.instrument_cost
    monkeypatch.setenv("LAB_SCHEDULE", "private")

    async def fake_exchange(self, request):
        return httpx.Response(200, request=request, stream=httpx.ByteStream(b"response"))

    # Stub only the network transport. The dispatch hooks, header scrubber,
    # stream wrapper, pulse and the gate for measured paths stay in the loop.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_exchange)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "__init__", lambda obj, **kw: setattr(obj, "settings", kw))

    async def exchange(variant):
        stamps = iter(range(100, 120))
        clock = SimpleNamespace(monotonic_ns=lambda: next(stamps))
        events = []
        pulse = SimpleNamespace(
            start=lambda: events.append("start"),
            before_headers=lambda scope: events.append("headers"),
            write_body=lambda scope, span, start, end, pos: events.append((span, start, end, pos)),
        )
        with monkeypatch.context() as local:
            local.setattr(trace, "time", clock)
            local.setattr(cost, "time", clock)
            local.setattr(trace, "timed_stream", trace.timed_stream)
            local.setattr(observer, "sample", observer.sample)
            cost.install(variant, observer, trace)
            hooks = []
            adapter = observer.observed_transport(register=hooks.append, nodelay=True)
            assert len(hooks) == 1 and adapter.settings["retries"] == 0
            assert adapter.settings["limits"].keepalive_expiry == 4.0

            async def app(scope, receive, send):
                request = httpx.Request("GET", "https://fixture.invalid/")
                response = await adapter.handle_async_request(request)
                await send({"type": "http.response.start", "status": 200, "headers": [(trace.HEADER, b"spoof")]})
                async for chunk in response.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk})

            async def send(message):
                events.append(message)

            scope = {"type": "http", "path": "/api/app-engine/sessions/lab/proxy/" + path}
            await trace.instrument(app, pulse)(scope, None, send)
            assert trace.CURRENT.get() is None
            return events, adapter.settings

    result, policy = await exchange("control")
    assert result[0] == "start"
    if path == "events":
        assert result[1]["headers"] == [] and len(result) == 3
    else:
        assert result[-1] == ([100, 101, 102, 104, 105], 106, 107, None)
        assert result[-3]["headers"] == [(trace.HEADER, b"100,101,102,103")]
    assert await exchange("both") == (result, policy)


def test_idle_still_sets_up_the_responder_and_reads_each_field(lab, monkeypatch):
    import joint_probe
    from profile_instrument_cost import Protocol

    observer = lab.observe_engine
    sample = lab.instrument_cost.idle_sampler(observer)
    stage = observer.Staging(io.StringIO())
    stage.changes = SimpleNamespace(fast=True)
    owner = Protocol(observer.MCP)
    owner.set((0, 0, 0, 0, 0))
    sample(owner, staging=stage)
    stage.directory = object()
    responder = object()
    monkeypatch.setattr(joint_probe, "Responder", lambda directory, role, snapshot: responder)
    sample(owner, staging=stage)
    assert stage.endpoint is responder

    def failed_read():
        raise OSError("provider unavailable")

    owner._sslobj.pending = failed_read
    with pytest.raises(OSError, match="provider unavailable"):
        sample(owner, staging=stage)
