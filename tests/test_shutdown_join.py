"""A failed stop must not detach a sibling or erase its successful retirement."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app_engine.contracts import HostSubject, LaunchId, StopReason, StopResult
from app_engine.gateway import GatewayCleanupError
from app_engine.lifecycle import ProcessLifecycleManager
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
from test_execution_cancellation import gateway_for
from test_gateway_service import _Lifecycle, _open_request
from test_runtime_routes import _write_managed_app


@pytest.mark.asyncio
async def test_launcher_incomplete_shutdown_fails_after_closing_every_service(tmp_path, monkeypatch):
    from app_engine.contracts import ShutdownReport
    from app_engine.diagnostics import Signals
    from test_public_origin import load_engine

    module = load_engine(tmp_path, monkeypatch)
    signals = Signals()
    monkeypatch.setattr(module, "_signals", signals)
    visited = []

    async def incomplete(grace):
        visited.append("runtime")
        return ShutdownReport((), (LaunchId("private"),))

    def service(name):
        async def close():
            visited.append(name)
        return SimpleNamespace(close=close, aclose=close, is_closed=False)

    monkeypatch.setattr(module._app_runtime, "close", incomplete)
    services = ["_atrium_status_probe", "_proxy", "_ollama_manager", "_multiplayer", "_store_bridge", "_speech"]
    for name in services:
        monkeypatch.setattr(module, name, service(name))
    with pytest.raises(RuntimeError, match="launches active"):
        await module._close_services()
    assert visited == [services[0], "runtime", *services[1:]]
    assert signals.snapshot()["cleanup"]["incomplete_launches"] == 1


@pytest.mark.asyncio
async def test_runtime_can_retry_incomplete_launch_after_unsuccessful_stop(tmp_path, monkeypatch):
    subject = HostSubject("local", "admin")
    host = LocalHostAdapter(apps_roots=(), state_root=tmp_path, subject=subject)
    runtime = DefaultAppEngineRuntime(host=host, subject=subject, runtime_root=tmp_path)
    launch = LaunchId("test-incomplete")
    active = [launch]

    async def stop(launch_id, reason):
        if getattr(stop, "retry", False):
            active.clear()
        return StopResult(launch_id, not active, None)

    monkeypatch.setattr(runtime.lifecycle, "active_launch_ids", lambda: tuple(active))
    monkeypatch.setattr(runtime.lifecycle, "stop", stop)
    first = await runtime.close(0)
    assert first.incomplete_launch_ids == (launch,)
    stop.retry = True
    second = await runtime.close(0)
    assert second.stopped_launch_ids == (launch,)
    assert not second.incomplete_launch_ids and not active


@pytest.mark.asyncio
async def test_runtime_failure_joins_delayed_autostart_and_retains_success(tmp_path):
    apps = tmp_path / "apps"
    for name in ("broken", "delayed"):
        _write_managed_app(apps, name)
        path = apps / name / "app.json"
        manifest = json.loads(path.read_text())
        manifest["targets"]["web"]["runtime"].update(autostart=True, scope="per_user")
        path.write_text(json.dumps(manifest))
    subject = HostSubject("local", "admin")
    host = LocalHostAdapter(apps_roots=(apps,), state_root=tmp_path / "state",
                            subject=subject, trusted_roots=(apps,))
    runtime = DefaultAppEngineRuntime(host=host, subject=subject, runtime_root=tmp_path / "runtime")
    supervisor = runtime.lifecycle
    original = supervisor.stop
    started, failed, finish, stopped = (asyncio.Event() for _ in range(4))
    pending = None
    try:
        await runtime.start()
        launches = {record.manifest.app_id: record for record in supervisor._records.values()}
        broken, delayed = launches["broken"], launches["delayed"]
        assert not runtime.gateway._scopes

        async def stop(launch_id, reason):
            if launch_id == broken.launch_id:
                await started.wait()
                failed.set()
                raise RuntimeError("one stop failed")
            started.set()
            await finish.wait()
            result = await original(launch_id, reason)
            stopped.set()
            return result

        supervisor.stop = stop
        pending = asyncio.create_task(runtime.close(0))
        await asyncio.wait_for(failed.wait(), 2)
        done, _ = await asyncio.wait([pending], timeout=0.05)
        assert not done and delayed.process.returncode is None
        finish.set()
        with pytest.raises(RuntimeError, match="one stop failed"):
            await asyncio.wait_for(pending, 5)
        assert stopped.is_set() and delayed.process.returncode is not None
        assert supervisor.active_launch_ids() == (broken.launch_id,)
        supervisor.stop = original
        report = await runtime.close(0)
        assert report.stopped_launch_ids == (broken.launch_id,)
        assert not supervisor.active_launch_ids()
    finally:
        finish.set()
        try:
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
                if started.is_set():
                    await asyncio.wait_for(stopped.wait(), 5)
        finally:
            supervisor.stop = original
            await runtime.gateway.shutdown()
            await supervisor.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("child_cancelled", [False, True])
async def test_gateway_retains_successful_sibling_on_stop_failure(tmp_path, child_cancelled):
    started, failed, finish = (asyncio.Event() for _ in range(3))
    broken, delayed = LaunchId("broken"), LaunchId("delayed")
    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: pytest.fail("unexpected dispatch"), lifecycle)
    for launch_id in (broken, delayed):
        lifecycle.launch_id = launch_id
        await gateway.open(_open_request())
    calls = []
    fault = asyncio.CancelledError if child_cancelled else RuntimeError

    async def stop(launch_id, reason):
        assert reason == StopReason.SHUTDOWN
        calls.append(launch_id)
        if launch_id == broken and calls.count(broken) == 1:
            await started.wait()
            failed.set()
            raise fault()
        if launch_id == delayed:
            started.set()
            await finish.wait()
        return StopResult(launch_id, True, 0)

    lifecycle.stop = stop
    pending = asyncio.create_task(gateway.shutdown())
    try:
        await asyncio.wait_for(failed.wait(), 2)
        done, _ = await asyncio.wait([pending], timeout=0.05)
        assert not done and not gateway._client.is_closed
        finish.set()
        with pytest.raises(fault):
            await asyncio.wait_for(pending, 2)
        assert gateway._client.is_closed
        assert await gateway.shutdown() == (broken,)
        assert calls.count(delayed) == 1 and calls.count(broken) == 2
        assert not gateway._scopes
    finally:
        finish.set()
        await asyncio.gather(pending, return_exceptions=True)
        await gateway.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_lifecycle_joins_all_stops_and_preserves_multiple_errors_with_cancellation(cancel):
    started, finish, stopped = (asyncio.Event() for _ in range(3))
    failures = {"a": ValueError("failed a"), "b": RuntimeError("failed b")}

    async def stop(launch_id, reason):
        assert reason == StopReason.SHUTDOWN
        if launch_id in failures:
            await started.wait()
            raise failures[launch_id]
        started.set()
        await finish.wait()
        stopped.set()
        return StopResult(launch_id, True, 0)

    manager = SimpleNamespace(active_launch_ids=lambda: ("a", "b", "delayed"), stop=stop)
    pending = asyncio.create_task(ProcessLifecycleManager.shutdown(manager))
    try:
        await asyncio.wait_for(started.wait(), 2)
        if cancel:
            pending.cancel()
        done, _ = await asyncio.wait([pending], timeout=0.05)
        assert not done and not stopped.is_set()
        finish.set()
        with pytest.raises(asyncio.CancelledError if cancel else GatewayCleanupError) as captured:
            await asyncio.wait_for(pending, 2)
        error = captured.value.__cause__ if cancel else captured.value
        assert set(error.exceptions) == set(failures.values())
        assert stopped.is_set()
    finally:
        finish.set()
        await asyncio.gather(pending, return_exceptions=True)
