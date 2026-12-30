"""Ordinary v3 lifecycle paths with only the privileged OS transition simulated."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import pytest
import pytest_asyncio
import httpx
from fastapi import FastAPI

from app_engine import execution_grants
from app_engine.code_approval import tree_digest
from app_engine.contracts import (
    AppId, ApprovalReceipt, AuthorizationError, ConfigurationError, ConfigurationValue,
    HealthCheckError, HostSubject, LaunchError, LaunchRequest, OpenAppRequest, RuntimeState, StopReason,
)
from app_engine.isolated_units import UnitBoundary
from app_engine.isolation_broker import decode_request
from app_engine.isolation_client import IsolatedProcess
from app_engine.process_isolation import ProcessIsolationPolicy
from app_engine.routes import create_app_engine_router
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter


pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(os.name == "nt", reason="Unix runner")]


class UnitFixture(IsolatedProcess):
    """The process end of a Linux unit. No service or host command is started."""

    def __init__(self, request):
        self.request = request
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.returncode = None
        self.finished = asyncio.Event()

    def exit(self, code):
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.finished.set()

    async def wait(self):
        await self.finished.wait()
        return self.returncode

    async def stop(self):
        if self.returncode is None:
            self.exit(0)


@pytest_asyncio.fixture
async def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_PROCESS_ISOLATION", "enforce")
    monkeypatch.setenv("USERPROFILE", "must-not-inherit")
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "aarch64")
    app = tmp_path / "apps/demo"
    app.mkdir(parents=True)
    raw = json.loads((Path(__file__).parent / "fixtures/managed-v3/app.json").read_text())
    profile = raw["targets"]["web"]["execution"]
    profile.update(secrets=["TOKEN"], loopback_tcp=[18081], data="read-write")
    (app / "app.json").write_text(json.dumps(raw))
    (app / "server.py").write_text("# no host execution")
    state = tmp_path / "state"
    for kind in ("data", "build"):
        (state / kind / "demo").mkdir(parents=True)
    host = LocalHostAdapter(apps_roots=(app.parent,), state_root=state, trusted_roots=(app.parent,),
                            subject_policy=lambda s: s.role == "admin")
    await host.save_configuration(host.subject, AppId("demo"), (
        ConfigurationValue("TOKEN", "fixture-canary", True),
        ConfigurationValue("OTHER", "unrelated-canary", True),
    ))
    runtime = DefaultAppEngineRuntime(host=host, subject=host.subject, runtime_root=state,
                                      max_active_executions_per_app=1)
    grant = execution_grants.ExecutionGrant.parse({
        "app_id": "demo", "target_id": "web", "execution": profile,
        "subject_sha256": hashlib.sha256(host.subject.subject_id.encode()).hexdigest(),
        "package_sha256": tree_digest(app),
    })
    request = LaunchRequest(AppId("demo"), None, host.subject)
    grants, units, probes = [grant], [], []
    monkeypatch.setattr(execution_grants, "operator_grants", lambda: tuple(grants))
    boundary = UnitBoundary((app.parent,), state, os.getuid(), "appengine",
                            service_ports=(("demo", (18081, 18082)),))

    async def start(request):
        unit = decode_request(json.dumps(request).encode()).unit
        boundary.command("ae-demo-start-123", boundary.prepare_request(unit), "app-engine-runner@7.service")
        process = UnitFixture(request)
        units.append(process)
        return process

    def health(url, token, timeout=0.2):
        probes.append((url, token))
        return 200

    monkeypatch.setattr(IsolatedProcess, "start", start)
    monkeypatch.setattr(runtime.lifecycle, "_health_status", health)
    await runtime.start()
    try:
        yield SimpleNamespace(runtime=runtime, manager=runtime.lifecycle, app=app, state=state,
                              grants=grants, grant=grant, request=request, host=host,
                              units=units, probes=probes)
    finally:
        await runtime.close(1)


async def test_trusted_code_still_needs_exact_subject_target_and_package_grant(lab):
    lab.grants.clear()
    with pytest.raises(AuthorizationError):
        await lab.manager.preview(lab.request)
    with pytest.raises(AuthorizationError):
        await lab.runtime.gateway.open(OpenAppRequest(lab.request))
    lab.grants.append(lab.grant)
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(replace(lab.request, subject=HostSubject("other", "admin")), None)
    lab.grants[:] = [replace(lab.grant, target_id="api")]
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(lab.request, None)
    lab.grants[:] = [lab.grant]
    (lab.app / "undeclared.py").write_text("# changed")
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(lab.request, None)
    assert lab.units == [] and not list((lab.state / "data/demo").iterdir())


@pytest.mark.parametrize("mode", ["legacy", "audit"])
async def test_no_fallback_to_host_process(lab, mode, monkeypatch):
    monkeypatch.setattr(lab.manager, "_isolation_policy", ProcessIsolationPolicy.from_value(mode))
    with pytest.raises(AuthorizationError, match="isolated"):
        await lab.manager.launch(lab.request, None)
    assert not lab.units


async def test_no_unsupported_platform_fallback(lab, monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    with pytest.raises(AuthorizationError, match="isolated"):
        await lab.manager.launch(lab.request, None)
    assert not lab.units


async def test_approved_gateway_open_is_scoped_reusable_and_silent(lab):
    preview = await lab.manager.preview(lab.request)
    assert not preview.approval_required
    assert {"secret:TOKEN", "loopback_tcp:18081", "data:read-write"} <= set(preview.requested_capabilities)
    first = await lab.runtime.gateway.open(OpenAppRequest(lab.request))
    reused = await lab.runtime.gateway.open(OpenAppRequest(lab.request))
    assert first.launch_id == reused.launch_id and len(lab.units) == 1
    unit = lab.units[0]
    env = unit.request["plan"]["env"]
    assert env["APP_SECRET_TOKEN"] == "fixture-canary"
    assert "USERPROFILE" not in env and "unrelated-canary" not in repr(unit.request)
    assert Path(unit.request["data_dir"]).name == lab.grant.scope_digest
    assert lab.probes == [(env["APP_BASE_URL"] + "ready", env["APP_PROXY_TOKEN"])]
    unit.stdout.feed_data(b"fixture-")
    unit.stdout.feed_data(b"canary\n")
    unit.stderr.feed_data(env["APP_PROXY_TOKEN"].encode() + b"\n")
    lab.grants.clear()
    with pytest.raises(AuthorizationError):
        await lab.runtime.gateway.open(OpenAppRequest(lab.request))
    await lab.runtime.gateway.close(reused.session_id)
    await lab.runtime.gateway.close(first.session_id)
    await lab.manager.stop(first.launch_id, StopReason.USER)
    assert (await lab.manager.logs(first.launch_id, None, 20)).records == ()
    assert not lab.manager._records[first.launch_id].configuration.values
    assert "canary" not in repr(lab.host.recorded_events)
    assert not lab.manager.active_launch_ids()


async def test_grant_cannot_substitute_for_code_approval(lab, monkeypatch):
    monkeypatch.setattr(lab.host, "_trusted_roots", ())
    plan = await lab.manager.preview(lab.request)
    assert plan.approval_required
    with pytest.raises(AuthorizationError) as missing:
        await lab.manager.launch(lab.request, None)
    assert missing.value.code == "approval_required"
    receipt = ApprovalReceipt(plan.fingerprint, lab.request.subject.subject_id, datetime.now(timezone.utc))
    handle = await lab.manager.launch(lab.request, receipt)
    assert handle.initial_state is RuntimeState.READY
    lab.grants.clear()
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(lab.request, receipt)


async def test_revocation_during_activation_stops_and_releases_capacity(lab, monkeypatch):
    def revoke(*_args):
        lab.grants.clear()
        return 200

    monkeypatch.setattr(lab.manager, "_health_status", revoke)
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(lab.request, None)
    assert len(lab.units) == 1 and lab.units[0].returncode is not None
    assert not lab.manager.active_launch_ids()
    lab.grants.append(lab.grant)
    monkeypatch.setattr(lab.manager, "_health_status", lambda *_: 200)
    assert (await lab.manager.launch(lab.request, None)).initial_state is RuntimeState.READY


@pytest.mark.parametrize("change", ["revoke", "code", "secret", "none"])
async def test_watch_rechecks_before_automatic_restart(lab, change):
    handle = await lab.manager.launch(lab.request, None)
    if change == "revoke":
        lab.grants.clear()
    elif change == "code":
        (lab.app / "server.py").write_text("# changed")
    elif change == "secret":
        await lab.host.save_configuration(lab.request.subject, lab.request.app_id,
                                          (ConfigurationValue("TOKEN", "rotated", True),))
    watcher = lab.manager._records[handle.launch_id].watcher
    lab.units[0].exit(70)
    await asyncio.wait_for(watcher, 3)
    current = await lab.manager.status(handle.launch_id)
    if change == "none":
        assert len(lab.units) == 2 and current.state is RuntimeState.READY
    else:
        assert current.state is RuntimeState.FAILED and len(lab.units) == 1
        assert not lab.manager.active_launch_ids()


async def test_watch_enforces_one_deadline_across_an_approved_restart(lab):
    path = lab.app / "app.json"
    raw = json.loads(path.read_text())
    raw["targets"]["web"]["execution"]["deadline_seconds"] = 2
    raw["targets"]["web"]["runtime"]["health"]["timeout_seconds"] = 1
    path.write_text(json.dumps(raw))
    await lab.runtime.catalog.refresh(lab.runtime.catalog_key)
    lab.grants[:] = [replace(lab.grant, package_sha256=tree_digest(lab.app),
                             execution=replace(lab.grant.execution, deadline_seconds=2))]
    handle = await lab.manager.launch(lab.request, None)
    record = lab.manager._records[handle.launch_id]
    original = record.execution_deadline
    lab.units[0].exit(70)
    await asyncio.wait_for(record.watcher, 3)
    assert len(lab.units) == 2 and record.execution_deadline == original
    await asyncio.wait_for(record.watcher, 4)
    assert record.state is RuntimeState.FAILED
    assert record.failure.code == "execution_deadline"
    assert not lab.manager.active_launch_ids() and lab.units[1].returncode is not None


@pytest.mark.parametrize("cause", ["exit", "deadline"])
async def test_dispatch_readiness_withdrawn_before_and_during_watcher_cleanup(lab, monkeypatch, cause):
    handle = await lab.manager.launch(lab.request, None)
    record = lab.manager._records[handle.launch_id]
    watcher = record.watcher
    child = lab.units[0]
    stop, stopping, resume = child.stop, asyncio.Event(), asyncio.Event()

    async def paused_stop():
        stopping.set()
        await resume.wait()
        await stop()

    monkeypatch.setattr(child, "stop", paused_stop)
    try:
        # No yield between launch and the status check. The newly scheduled
        # watcher has not had an opportunity to update the stored state yet.
        if cause == "exit":
            child.exit(70)
        else:
            record.execution_deadline = asyncio.get_running_loop().time()
        assert record.state is RuntimeState.READY
        before = await lab.manager.status(handle.launch_id)
        assert before.state is RuntimeState.STOPPING and before.endpoint is None
        with pytest.raises(LaunchError, match="ready"):
            await lab.manager.retain(handle.launch_id)
        await asyncio.wait_for(stopping.wait(), 2)
        assert record.state is RuntimeState.STOPPING
        during = await lab.manager.status(handle.launch_id)
        assert during.state is RuntimeState.STOPPING and during.endpoint is None
        assert record.execution_reserved and lab.manager.active_launch_ids() == (handle.launch_id,)
    finally:
        resume.set()
        await asyncio.wait_for(watcher, 3)
    final = await lab.manager.status(handle.launch_id)
    if cause == "exit":
        assert final.state is RuntimeState.READY and final.endpoint is not None
        assert len(lab.units) == 2
    else:
        assert final.state is RuntimeState.FAILED and final.failure.code == "execution_deadline"
        assert not lab.manager.active_launch_ids() and child.returncode is not None


async def test_revoke_during_second_preview_blocks_warm_reuse(lab, monkeypatch):
    await lab.manager.launch(lab.request, None)
    original = lab.host.authorize
    calls = 0

    async def change(subject, plan):
        nonlocal calls
        calls += 1
        if calls == 2:
            lab.grants.clear()
        return await original(subject, plan)

    monkeypatch.setattr(lab.host, "authorize", change)
    with pytest.raises(AuthorizationError):
        await lab.manager.launch(lab.request, None)
    assert calls == 2 and len(lab.units) == 1


async def test_revoked_host_subject_cannot_be_restarted(lab, monkeypatch):
    handle = await lab.manager.launch(lab.request, None)
    watcher = lab.manager._records[handle.launch_id].watcher
    monkeypatch.setattr(lab.host, "subject", HostSubject("changed", "operator"))
    monkeypatch.setattr(lab.host, "_subject_policy", None)
    lab.units[0].exit(70)
    await asyncio.wait_for(watcher, 3)
    assert (await lab.manager.status(handle.launch_id)).state is RuntimeState.FAILED
    assert len(lab.units) == 1 and not lab.manager.active_launch_ids()


async def test_mislabelled_configuration_is_neither_echoed_nor_injected(lab):
    await lab.host.save_configuration(lab.request.subject, lab.request.app_id,
                                      (ConfigurationValue("TOKEN", "unmarked-canary", False),))
    form = await lab.runtime.studio.configuration_form(lab.request.subject, lab.request.app_id)
    assert not form.values
    with pytest.raises(ConfigurationError):
        await lab.manager.launch(lab.request, None)
    assert not lab.units


async def test_missing_secret_refuses_before_creating_state_or_spawning(lab):
    await lab.host.save_configuration(lab.request.subject, lab.request.app_id, ())
    with pytest.raises(ConfigurationError):
        await lab.manager.preview(lab.request)
    assert not lab.units and not list((lab.state / "data/demo").iterdir())


async def test_scope_symlink_does_not_change_permissions_or_open_a_process(lab, tmp_path):
    victim = tmp_path / "other"
    victim.mkdir(mode=0o700)
    (lab.state / "data/demo" / lab.grant.scope_digest).symlink_to(victim, target_is_directory=True)
    with pytest.raises(LaunchError):
        await lab.manager.launch(lab.request, None)
    assert victim.stat().st_mode & 0o777 == 0o700
    assert not lab.units and not lab.manager.active_launch_ids()


@pytest.mark.parametrize("restart", [False, True], ids=["activate", "restart"])
@pytest.mark.parametrize("stage", ["port", "dirs", "request"])
async def test_pre_spawn_failure_reclaims_capacity_and_credentials(lab, monkeypatch, restart, stage):
    if restart:
        handle = await lab.manager.launch(lab.request, None)
        record = lab.manager._records[handle.launch_id]

    def fail(*args, **kwargs):
        if stage == "request":
            raise ConfigurationError("invalid_scoped_secret", "The scoped configuration is invalid.")
        raise OSError("setup-canary")

    with monkeypatch.context() as fail_setup:
        if stage == "request":
            fail_setup.setattr("app_engine.lifecycle.managed_request", fail)
        else:
            fail_setup.setattr(lab.manager, "_free_port" if stage == "port" else "_runtime_dirs", fail)
        if restart:
            lab.units[0].exit(70)
            await asyncio.wait_for(record.watcher, 3)
        else:
            with pytest.raises(ConfigurationError if stage == "request" else LaunchError):
                await lab.manager.launch(lab.request, None)
            (record,) = lab.manager._records.values()
    assert len(lab.units) == int(restart)
    assert record.state is RuntimeState.FAILED
    assert not record.configuration.values and not record.execution_reserved
    assert record.endpoint is None or record.endpoint.proxy_token is None
    assert not lab.manager._active_executions and not lab.manager.active_launch_ids()
    assert "canary" not in repr(lab.host.recorded_events)
    assert (await lab.manager.launch(lab.request, None)).initial_state is RuntimeState.READY


def _short_probe(lab):
    _, target = lab.manager._resolve_target(lab.request)
    health = replace(target.runtime.health, timeout_seconds=0.08, interval_seconds=10)
    target = replace(target, runtime=replace(target.runtime, health=health))
    endpoint = SimpleNamespace(port=12000, proxy_token="fixture-token")
    return SimpleNamespace(process=None, endpoint=endpoint, execution_deadline=None), target


async def test_stalled_probe_does_not_hold_readiness_past_its_budget(lab, monkeypatch):
    record, target = _short_probe(lab)
    release = threading.Event()

    def stalled(*args):
        release.wait(2)
        return 200

    monkeypatch.setattr(lab.manager, "_health_status", stalled)
    try:
        with pytest.raises(HealthCheckError, match="timeout"):
            await asyncio.wait_for(lab.manager._wait_for_health(record, target), timeout=1)
    finally:
        release.set()


@pytest.mark.parametrize("status", [200, 503])
async def test_probe_budget_limits_socket_retry_and_late_success(lab, monkeypatch, status):
    record, target = _short_probe(lab)
    now, timeouts, sleeps = [0.0], [], []

    class LocalProbe:
        def __init__(self, host, port, timeout):
            timeouts.append(timeout)

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            now[0] += 0.08 if status == 200 else 0.04
            return SimpleNamespace(status=status)

        def close(self):
            pass

    async def sleep(delay):
        sleeps.append(delay)
        now[0] += delay

    # Advance only the lifecycle's observed clock, leaving the event loop
    # running normally. A delayed 2xx must fail even if its callback wins.
    loop = SimpleNamespace(time=lambda: now[0])
    clock = SimpleNamespace(get_running_loop=lambda: loop, sleep=sleep, wait_for=asyncio.wait_for,
                            to_thread=asyncio.to_thread, TimeoutError=asyncio.TimeoutError)
    with monkeypatch.context() as probe:
        probe.setattr("app_engine.lifecycle.asyncio", clock)
        probe.setattr("app_engine.lifecycle.http.client.HTTPConnection", LocalProbe)
        probe.setattr(lab.manager, "_health_status", type(lab.manager)._health_status)
        with pytest.raises(HealthCheckError, match="timeout"):
            await lab.manager._wait_for_health(record, target)
    assert timeouts == [0.08]
    assert sum(sleeps) <= 0.04


async def test_probe_fault_context_is_not_logged(lab, monkeypatch, caplog):
    record, target = _short_probe(lab)
    health = replace(target.runtime.health, interval_seconds=0.01)
    target = replace(target, runtime=replace(target.runtime, health=health))

    def failure(*args):
        raise OSError("probe-canary")

    monkeypatch.setattr(lab.manager, "_health_status", failure)
    with pytest.raises(HealthCheckError):
        await lab.manager._wait_for_health(record, target)
    assert "probe-canary" not in caplog.text


async def test_child_exiting_during_successful_probe_cannot_become_ready(lab, monkeypatch):
    loop = asyncio.get_running_loop()

    def exited(*args):
        loop.call_soon_threadsafe(lab.units[0].exit, 70)
        return 200

    monkeypatch.setattr(lab.manager, "_health_status", exited)
    with pytest.raises(LaunchError, match="exited"):
        await lab.manager.launch(lab.request, None)
    assert not lab.manager.active_launch_ids()
    assert not any(event.state is RuntimeState.READY for event in lab.host.recorded_events)


def _api(lab, **options):
    app = FastAPI()
    app.include_router(create_app_engine_router(lab.runtime, authenticate=lambda: lab.request.subject,
                                                 **options))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://testserver/api/app-engine/")


async def test_v3_http_preview_and_open_show_permissions_without_secret_values(lab, monkeypatch):
    monkeypatch.setattr(lab.host, "_trusted_roots", ())
    async with _api(lab) as client:
        plan = await client.post("apps/demo/preview", json={})
        assert plan.status_code == 200
        assert plan.json()["execution"]["secrets"] == ["TOKEN"]
        assert "canary" not in plan.text
        pending = await client.post("apps/demo/open", json={})
        assert pending.status_code == 409
        assert pending.json()["detail"]["execution"] == plan.json()["execution"]
        approved = await client.post(f"plans/{plan.json()['fingerprint']}/approve")
        assert approved.status_code == 204
        opened = await client.post("apps/demo/open", json={})
        assert opened.status_code == 200 and opened.json()["launch_id"]
        lab.grants.clear()
        denied = await client.post("apps/demo/open", json={})
        assert denied.status_code == 400 and denied.json()["detail"]["code"] == "execution_denied"
        assert len(lab.units) == 1


async def test_http_approval_rechecks_grant_before_recording_trust(lab, monkeypatch):
    monkeypatch.setattr(lab.host, "_trusted_roots", ())
    recorded = []
    async with _api(lab, record_app_approval=recorded.append, record_package_approval=recorded.append) as client:
        plan = (await client.post("apps/demo/preview", json={})).json()
        lab.grants.clear()
        stale = await client.post(f"plans/{plan['fingerprint']}/approve")
        assert stale.status_code == 409
        assert not recorded and not lab.units


@pytest.mark.parametrize("legacy_approved", [False, True])
async def test_duplicate_id_approves_only_the_catalog_selected_package(lab, monkeypatch, legacy_approved):
    # Classic discovery lists the first app as incompatible. The managed
    # catalog skips it and selects the independently granted v3 package.
    other = lab.app.parent / "a-legacy"
    other.mkdir()
    (other / "index.html").write_text("legacy")
    (other / "app.json").write_text(json.dumps({
        "id": "demo", "label": "Older", "icon": "D", "min_engine_version": "999.0.0",
    }))
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(lab.state))
    monkeypatch.setenv("APP_ENGINE_APPS_DIR", str(lab.app.parent))
    import engine
    module = importlib.reload(engine)
    monkeypatch.setattr(module, "_review_refusal", lambda *a, **kw: None)
    runtime = module._app_runtime
    await runtime.start()
    try:
        assert module.discover()["demo"].root == str(other)
        assert runtime.catalog.snapshot(runtime.catalog_key).apps[0].manifest.root == lab.app
        wrong = module._managed_code_fingerprint("demo")
        if legacy_approved:
            module._record_code_approval(wrong)
        transport = httpx.ASGITransport(app=module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost/api/app-engine/",
                                     headers={"x-app-engine-admin": module._admin_capability}) as client:
            preview = await client.post("apps/demo/preview", json={})
            assert preview.status_code == 200, preview.text
            assert preview.json()["approval_required"] is True
            result = await client.post(f"plans/{preview.json()['fingerprint']}/approve")
            assert result.status_code == 204
            assert module._code_approved(wrong) is legacy_approved
            assert not (await runtime.lifecycle.preview(lab.request)).approval_required
            script = lab.app / "server.py"
            approved_code = script.read_bytes()
            script.write_text("# changed at the same root")
            lab.grants[:] = [replace(lab.grant, package_sha256=tree_digest(lab.app))]
            assert (await runtime.lifecycle.preview(lab.request)).approval_required
            script.write_bytes(approved_code)
            lab.grants[:] = [lab.grant]
            replacement = lab.app.parent / "b-managed"
            shutil.copytree(lab.app, replacement)
            await runtime.catalog.refresh(runtime.catalog_key)
            assert runtime.catalog.snapshot(runtime.catalog_key).apps[0].manifest.root == replacement
            assert (await runtime.lifecycle.preview(lab.request)).approval_required
    finally:
        await runtime.close(1)


async def test_http_profile_cannot_override_host_app_visibility(lab):
    async with _api(lab, authorize_app=lambda *_: False) as client:
        assert (await client.post("apps/demo/preview", json={})).status_code == 404
        assert (await client.get("apps/demo/configuration")).status_code == 404
        assert (await client.post("apps/demo/open", json={})).status_code == 404
        assert not lab.units


async def test_http_secret_flags_require_boolean_true(lab):
    async with _api(lab) as client:
        path = "apps/demo/configuration"
        malformed = {"values": [{"key": "TOKEN", "value": "unmarked-canary", "secret": "false"}]}
        assert (await client.put(path, json=malformed)).status_code == 400
        correct = {"values": [{"key": "TOKEN", "value": "secret-canary", "secret": True}]}
        assert (await client.put(path, json=correct)).status_code == 200
        form = await client.get(path)
        assert "canary" not in form.text and form.json()["values"][0]["configured"] is True
        assert not lab.units


async def _declare_two_secrets(lab):
    path = lab.app / "app.json"
    raw = json.loads(path.read_text())
    raw["targets"]["web"]["execution"]["secrets"] = ["TOKEN", "OTHER"]
    path.write_text(json.dumps(raw))
    await lab.runtime.catalog.refresh(lab.runtime.catalog_key)
    lab.grants[:] = [replace(lab.grant, package_sha256=tree_digest(lab.app),
                            execution=replace(lab.grant.execution, secrets=("TOKEN", "OTHER")))]


async def test_studio_blank_save_retains_declared_secrets_only(lab):
    async with _api(lab) as client:
        response = await client.put("apps/demo/configuration", json={"values": []})
        assert response.status_code == 200
        assert "canary" not in response.text
    saved = await lab.host.configuration(lab.request.subject, lab.request.app_id)
    assert saved.values == (ConfigurationValue("TOKEN", "fixture-canary", True),)
    await lab.manager.launch(lab.request, None)
    assert lab.units[0].request["plan"]["env"]["APP_SECRET_TOKEN"] == "fixture-canary"


async def test_studio_rotates_one_of_two_secrets_with_flags_intact(lab):
    await _declare_two_secrets(lab)
    async with _api(lab) as client:
        path = "apps/demo/configuration"
        payload = {"values": [{"key": "TOKEN", "value": "new-canary", "secret": True}]}
        response = await client.put(path, json=payload)
        assert response.status_code == 200
        form = await client.get(path)
        assert "canary" not in response.text + form.text
        assert {item["key"] for item in form.json()["values"] if item["configured"]} == {"TOKEN", "OTHER"}
    saved = await lab.host.configuration(lab.request.subject, lab.request.app_id)
    assert saved.values == (ConfigurationValue("TOKEN", "new-canary", True),
                            ConfigurationValue("OTHER", "unrelated-canary", True))
    await lab.manager.launch(lab.request, None)
    env = lab.units[0].request["plan"]["env"]
    assert env["APP_SECRET_TOKEN"] == "new-canary"
    assert env["APP_SECRET_OTHER"] == "unrelated-canary"


@pytest.mark.parametrize("existing", [
    ConfigurationValue("OTHER", "unmarked-canary", False),
    ConfigurationValue("OTHER", "invalid\x00canary", True),
    ConfigurationValue("OTHER", "a" * 16385, True),
], ids=["unmarked", "nul", "oversized"])
async def test_studio_refuses_invalid_retained_secrets_without_writing(lab, existing):
    await _declare_two_secrets(lab)
    original = (ConfigurationValue("TOKEN", "current-canary", True), existing)
    await lab.host.save_configuration(lab.request.subject, lab.request.app_id, original)
    async with _api(lab) as client:
        payload = {"values": [{"key": "TOKEN", "value": "new-canary", "secret": True}]}
        response = await client.put("apps/demo/configuration", json=payload)
        assert response.status_code == 400
        assert "canary" not in response.text
    assert (await lab.host.configuration(lab.request.subject, lab.request.app_id)).values == original


@pytest.mark.parametrize("invalid", ["", "\x00", "\ud800", "x" * 16385], ids=["empty", "nul", "utf8", "oversized"])
async def test_invalid_replacement_preserves_configured_secret(lab, invalid):
    subject, app_id = lab.request.subject, lab.request.app_id
    original = await lab.host.configuration(subject, app_id)
    with pytest.raises(ConfigurationError):
        await lab.runtime.studio.save_configuration(subject, app_id, (ConfigurationValue("TOKEN", invalid, True),))
    assert await lab.host.configuration(subject, app_id) == original


async def test_concurrent_secret_rotations_retain_both_changes(lab, monkeypatch):
    await _declare_two_secrets(lab)
    read = lab.host.configuration

    async def yield_after_read(*args):
        previous = await read(*args)
        await asyncio.sleep(0)
        return previous

    monkeypatch.setattr(lab.host, "configuration", yield_after_read)
    rotated = (ConfigurationValue("TOKEN", "new-token", True), ConfigurationValue("OTHER", "new-other", True))
    subject, app_id = lab.request.subject, lab.request.app_id
    await asyncio.gather(*(lab.runtime.studio.save_configuration(subject, app_id, (item,)) for item in rotated))
    assert (await read(subject, app_id)).values == rotated


async def test_cancelled_writer_cannot_overtake_the_next_secret_rotation(lab, monkeypatch):
    from app_engine.runtime import _FileStateStore

    await _declare_two_secrets(lab)
    subject, app_id = lab.request.subject, lab.request.app_id
    write = _FileStateStore._save
    entered, release = threading.Event(), threading.Event()

    def pause_first(store, data):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return write(store, data)

    monkeypatch.setattr(_FileStateStore, "_save", pause_first)
    rotated = (ConfigurationValue("TOKEN", "new-token", True), ConfigurationValue("OTHER", "new-other", True))
    save = lab.runtime.studio.save_configuration
    first = asyncio.create_task(save(subject, app_id, rotated[:1]))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        first.cancel()
        await asyncio.sleep(0)
        second = asyncio.create_task(save(subject, app_id, rotated[1:]))
        await asyncio.sleep(0)
        pending = not first.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await second
    assert pending, "the merge lock was released before the file replacement finished"
    assert (await lab.host.configuration(subject, app_id)).values == rotated


async def test_lost_save_response_still_invalidates_the_old_launch(lab, monkeypatch):
    await lab.manager.launch(lab.request, None)
    committed, finish = asyncio.Event(), asyncio.Event()
    save = lab.host.save_configuration

    async def pause_after_save(*args):
        result = await save(*args)
        committed.set()
        await finish.wait()
        return result

    monkeypatch.setattr(lab.host, "save_configuration", pause_after_save)
    async with _api(lab) as client:
        payload = {"values": [{"key": "TOKEN", "value": "new-canary", "secret": True}]}
        request = asyncio.create_task(client.put("apps/demo/configuration", json=payload))
        try:
            await asyncio.wait_for(committed.wait(), 5)
            request.cancel()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert lab.units[0].returncode == 0


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
async def test_staged_configuration_file_is_private_before_replacement(lab, monkeypatch):
    subject, app_id = lab.request.subject, lab.request.app_id
    path = lab.host._configuration_path(subject, app_id)
    replace_file = os.replace
    modes = []

    def observe(src, dst):
        if Path(dst) == path:
            modes.append(Path(src).stat().st_mode & 0o777)
        return replace_file(src, dst)

    monkeypatch.setattr(os, "replace", observe)
    await lab.host.save_configuration(subject, app_id, (ConfigurationValue("TOKEN", "new-token", True),))
    assert modes == [0o600]
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("malformed", [
    [{"key": "TOKEN", "value": "bad-canary", "secret": "false"}],
    [{"key": "TOKEN", "value": 7, "secret": True}],
    [{"key": "TOKEN", "value": "first", "secret": True}, {"key": "TOKEN", "value": "second", "secret": True}],
], ids=["flag", "value", "duplicate"])
async def test_malformed_stored_secret_cannot_be_promoted_by_blank_save(lab, malformed):
    path = lab.host._configuration_path(lab.request.subject, lab.request.app_id)
    original = json.dumps({"values": malformed})
    path.write_text(original)
    async with _api(lab) as client:
        response = await client.put("apps/demo/configuration", json={"values": []})
        assert response.status_code == 400
        assert "canary" not in response.text
    assert path.read_text() == original
    with pytest.raises(ConfigurationError):
        await lab.manager.launch(lab.request, None)
    assert not lab.units


async def test_two_grants_use_separate_data_and_secrets(lab):
    first = await lab.manager.launch(lab.request, None)
    await lab.manager.stop(first.launch_id, StopReason.USER)
    other = HostSubject("other", "admin")
    lab.grants.append(replace(lab.grant, subject_sha256=hashlib.sha256(b"other").hexdigest()))
    await lab.host.save_configuration(other, lab.request.app_id, (ConfigurationValue("TOKEN", "second", True),))
    await lab.manager.launch(replace(lab.request, subject=other), None)
    one, two = (unit.request for unit in lab.units)
    assert one["data_dir"] != two["data_dir"] and one["build_dir"] != two["build_dir"]
    assert one["plan"]["env"]["APP_SECRET_TOKEN"] == "fixture-canary"
    assert two["plan"]["env"]["APP_SECRET_TOKEN"] == "second"


async def test_guest_probe_checks_normal_dispatcher_and_live_session_revocation(lab, monkeypatch):
    from security_tests.managed_v3 import exercise

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"managed demo\n"

    async def echo(request):
        assert request.headers["X-App-Proxy-Token"] == lab.units[0].request["plan"]["env"]["APP_PROXY_TOKEN"]
        return httpx.Response(200, stream=Body())

    async def revoke():
        lab.grants.clear()

    monkeypatch.setattr(lab.host, "_trusted_roots", ())
    async with httpx.AsyncClient(transport=httpx.MockTransport(echo)) as local:
        monkeypatch.setattr(lab.runtime.gateway, "_client", local)
        await exercise(lab.runtime, revoke)
        await exercise(lab.runtime, None)
        assert not lab.manager.active_launch_ids() and len(lab.units) == 1
