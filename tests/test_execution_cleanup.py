"""Runtime cleanup retains ownership through failures, cancellation and timeouts."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app_engine.contracts import HostSubject
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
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
