"""Runtime cleanup retains ownership through failures, cancellation and timeouts."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app_engine.contracts import HostSubject, TargetProviderError
from app_engine.gateway import GatewayCleanupError
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
from test_execution_cancellation import gateway_for, request
from test_gateway_service import _Lifecycle, _open_request
from test_runtime_routes import _write_managed_app


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["gateway_error", "gateway_cancel"])
async def test_runtime_closes_real_autostart_after_gateway_failure(tmp_path, fault):
    apps = tmp_path / "apps"
    _write_managed_app(apps)
    path = apps / "demo" / "app.json"
    manifest = json.loads(path.read_text())
    manifest["targets"]["web"]["runtime"].update(autostart=True, scope="per_user")
    path.write_text(json.dumps(manifest))
    subject = HostSubject("local", "admin")
    host = LocalHostAdapter(apps_roots=(apps,), state_root=tmp_path / "state",
                            subject=subject, trusted_roots=(apps,))
    runtime = DefaultAppEngineRuntime(host=host, subject=subject, runtime_root=tmp_path / "runtime")
    gateway_closed = asyncio.Event()
    shutdown = runtime.gateway.shutdown

    async def faulty_shutdown(*, grace_seconds):
        await shutdown(grace_seconds=grace_seconds)
        gateway_closed.set()
        if fault == "gateway_error":
            raise httpx.ReadError("gateway close failed")
        await asyncio.Event().wait()

    pending = None
    try:
        await runtime.start()
        launch, = runtime.lifecycle.active_launch_ids()
        process = runtime.lifecycle._records[launch].process
        assert process.returncode is None and not runtime.gateway._scopes
        runtime.gateway.shutdown = faulty_shutdown
        pending = asyncio.create_task(runtime.close(0.0))
        await asyncio.wait_for(gateway_closed.wait(), 2)
        if fault == "gateway_cancel":
            pending.cancel()
        expected = asyncio.CancelledError if fault == "gateway_cancel" else httpx.ReadError
        with pytest.raises(expected):
            await asyncio.wait_for(pending, 5)
        assert process.returncode is not None
        assert runtime.lifecycle.active_launch_ids() == ()
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await shutdown()
        await runtime.lifecycle.shutdown()


@pytest.mark.asyncio
async def test_repeated_cancel_during_lifecycle_shutdown_waits_for_autostarts():
    started, finish = asyncio.Event(), asyncio.Event()
    effects = []

    async def gateway_shutdown(**kwargs):
        return ()

    async def lifecycle_shutdown():
        started.set()
        await finish.wait()
        effects.append("autostart stopped")
        return ()

    runtime = SimpleNamespace(
        gateway=SimpleNamespace(shutdown=gateway_shutdown),
        lifecycle=SimpleNamespace(shutdown=lifecycle_shutdown, active_launch_ids=lambda: ()), _closed=False)
    pending = asyncio.create_task(DefaultAppEngineRuntime.close(runtime, 0))
    await asyncio.wait_for(started.wait(), 2)
    for _ in range(2):
        pending.cancel()
        await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, 2)
    assert effects == ["autostart stopped"]


@pytest.mark.asyncio
async def test_runtime_preserves_failures_from_both_shutdown_stages():
    gateway_failure = httpx.ReadError("gateway")
    lifecycle_failure = RuntimeError("autostart")

    async def gateway_shutdown(**kwargs):
        raise gateway_failure

    async def lifecycle_shutdown():
        raise lifecycle_failure

    runtime = SimpleNamespace(gateway=SimpleNamespace(shutdown=gateway_shutdown),
                              lifecycle=SimpleNamespace(shutdown=lifecycle_shutdown), _closed=False)
    with pytest.raises(RuntimeError) as caught:
        await DefaultAppEngineRuntime.close(runtime, 0)
    assert caught.value is lifecycle_failure
    assert caught.value.__context__ is gateway_failure


class DisposalLog(_Lifecycle):
    def __init__(self):
        super().__init__()
        self.events = []

    async def release(self, launch_id):
        self.events.append("release")
        await super().release(launch_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("session_count", [1, 3])
async def test_independent_stalls_share_a_close_window_before_lease_release(
        tmp_path, monkeypatch, session_count):
    monkeypatch.setattr("app_engine.gateway.PROXY_CLOSE_TIMEOUT", 0.12)
    lifecycle = DisposalLog()

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            lifecycle.events.append("begin")
            try:
                await asyncio.Event().wait()
            finally:
                lifecycle.events.append("end")

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Stalled()), lifecycle)
    count = 6
    try:
        for _ in range(session_count):
            session = await gateway.open(_open_request())
            for _ in range(count // session_count):
                await gateway.proxy(session, request())
        start = asyncio.get_running_loop().time()
        with pytest.raises(GatewayCleanupError) as caught:
            if session_count == 1:
                await gateway.close(session.session_id)
            else:
                await gateway.shutdown()
        elapsed = asyncio.get_running_loop().time() - start
        # Each cooperative close must start before *any* times out. No
        # release is allowed until all readers and disposers have finished.
        assert lifecycle.events == ["begin"] * count + ["end"] * count + ["release"] * session_count
        assert elapsed < 0.30, elapsed  # A serial schedule would take at least 0.72 seconds.
        assert len(caught.value.exceptions) == count
        assert all(isinstance(error, asyncio.TimeoutError) for error in caught.value.exceptions)
        assert lifecycle.leases[session.launch_id] == 0
    finally:
        await gateway.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["drain", "disposal"])
async def test_caller_cancellation_preserves_every_independent_close_error(tmp_path, stage):
    lifecycle = DisposalLog()
    entered, finish = asyncio.Event(), asyncio.Event()
    failures = [httpx.ReadError("provider A"), OSError("provider B"), RuntimeError("provider C")]
    sources = iter(failures)

    class Broken(httpx.AsyncByteStream):
        def __init__(self):
            self.failure = next(sources)

        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            entered.set()
            await finish.wait()
            lifecycle.events.append("end")
            raise self.failure

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Broken()), lifecycle)
    for _ in range(3):
        session = await gateway.open(_open_request())
        await gateway.proxy(session, request())
    closing = asyncio.create_task(gateway.shutdown(grace_seconds=2 if stage == "drain" else 0))
    try:
        if stage == "drain":
            await asyncio.sleep(0)
            assert gateway._shutdown and not entered.is_set()
        else:
            await asyncio.wait_for(entered.wait(), 2)
        closing.cancel()
        await asyncio.wait_for(entered.wait(), 2)
        finish.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await asyncio.wait_for(closing, 2)
        assert set(caught.value.__cause__.exceptions) == set(failures)
        assert lifecycle.events == ["end"] * 3 + ["release"] * 3
        assert not gateway._sessions and gateway._client.is_closed
    finally:
        finish.set()
        await asyncio.gather(closing, return_exceptions=True)


@pytest.mark.asyncio
async def test_late_reader_close_uses_remaining_deadline_and_reports_its_timeout(tmp_path, monkeypatch):
    budget = 0.20
    monkeypatch.setattr("app_engine.gateway.PROXY_CLOSE_TIMEOUT", budget)
    lifecycle = DisposalLog()
    reading, first_close = asyncio.Event(), asyncio.Event()
    closed = {}

    class Stalled(httpx.AsyncByteStream):
        def __init__(self, path):
            self.path = path

        async def __aiter__(self):
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                await first_close.wait()
                await asyncio.sleep(budget * 0.60)
            yield b"unreachable"

        async def aclose(self):
            first_close.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed[self.path] = asyncio.get_running_loop().time()
                lifecycle.events.append("end")

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Stalled(req.url.path)), lifecycle)
    session = await gateway.open(_open_request())
    await gateway.proxy(session, request("/early"))
    active = await gateway.proxy(session, request("/late"))
    reader = asyncio.create_task(anext(active.body))
    try:
        await asyncio.wait_for(reading.wait(), 2)
        with pytest.raises(GatewayCleanupError) as caught:
            await gateway.shutdown()
        assert set(closed) == {"/early", "/late"}
        assert abs(closed["/late"] - closed["/early"]) < budget * 0.40
        assert lifecycle.events == ["end", "end", "release"]
        assert len(caught.value.exceptions) == 2
        assert all(isinstance(error, asyncio.TimeoutError) for error in caught.value.exceptions)
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_simultaneous_session_close_joins_shutdown_without_holding_the_launch_lock(tmp_path):
    lifecycle = DisposalLog()
    entered, all_entered, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Paused(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            lifecycle.events.append("begin")
            entered.set()
            if lifecycle.events.count("begin") == 3:
                all_entered.set()
            await finish.wait()
            lifecycle.events.append("end")

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Paused()), lifecycle)
    sessions = [await gateway.open(_open_request()) for _ in range(3)]
    for session in sessions:
        await gateway.proxy(session, request())
    closing = [asyncio.create_task(gateway.close(item.session_id)) for item in sessions]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        closing.append(asyncio.create_task(gateway.close(sessions[0].session_id)))
        await asyncio.wait_for(all_entered.wait(), 0.5)
        for item in sessions:
            with pytest.raises(TargetProviderError) as denied:
                await gateway.proxy(item, request())
            assert denied.value.code == "invalid_app_session"
        closing.append(asyncio.create_task(gateway.shutdown()))
        await asyncio.sleep(0)
        assert not lifecycle.release_calls
    finally:
        finish.set()
        await asyncio.wait_for(asyncio.gather(*closing), 2)
        await gateway.shutdown()
    assert lifecycle.events.count("begin") == lifecycle.events.count("end") == 3
    assert lifecycle.events.count("release") == 3
    assert len(lifecycle.stop_calls) == 1


@pytest.mark.asyncio
async def test_timeout_waits_for_provider_finalizer_despite_caller_cancellation(tmp_path, monkeypatch):
    monkeypatch.setattr("app_engine.gateway.PROXY_CLOSE_TIMEOUT", 0.01)
    lifecycle = DisposalLog()
    entered, finish = asyncio.Event(), asyncio.Event()

    class Delayed(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            try:
                await asyncio.Event().wait()
            finally:
                entered.set()
                await finish.wait()
                lifecycle.events.append("closed")

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Delayed()), lifecycle)
    session = await gateway.open(_open_request())
    await gateway.proxy(session, request())
    closing = asyncio.create_task(gateway.shutdown())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        closing.cancel()
        await asyncio.sleep(0)
        assert not closing.done() and not lifecycle.release_calls
        finish.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await asyncio.wait_for(closing, 2)
        assert isinstance(caught.value.__cause__, asyncio.TimeoutError)
        assert lifecycle.events == ["closed", "release"]
    finally:
        finish.set()
        await asyncio.gather(closing, return_exceptions=True)


@pytest.mark.asyncio
async def test_exhausted_reader_budget_still_initiates_disposal(tmp_path, monkeypatch):
    monkeypatch.setattr("app_engine.gateway.PROXY_CLOSE_TIMEOUT", 0.01)
    lifecycle = DisposalLog()
    reading = asyncio.Event()

    class SlowReader(httpx.AsyncByteStream):
        async def __aiter__(self):
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.03)
            yield b"unreachable"

        async def aclose(self):
            lifecycle.events.append("closed")

    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=SlowReader()), lifecycle)
    session = await gateway.open(_open_request())
    result = await gateway.proxy(session, request())
    reader = asyncio.create_task(anext(result.body))
    try:
        await asyncio.wait_for(reading.wait(), 2)
        with pytest.raises(asyncio.TimeoutError):
            await gateway.shutdown()
        assert lifecycle.events == ["closed", "release"]
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await gateway.shutdown()
