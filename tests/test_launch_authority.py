"""Revoked work must not enter a delayed preparation or child launch."""
import asyncio
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_assistant import engine_client as fixture, rpc
from test_lifecycle import _manager, _manifest, _request, _write_counter

from app_engine.contracts import AuthorizationError, CommandStep
from app_engine.process_isolation import ProcessIsolationPolicy

engine_client = fixture


@pytest.mark.parametrize('stage', ['gateway', 'scope', 'preparation', 'starting'])
def test_key_revoked_while_managed_launch_waits(engine_client, monkeypatch, stage):
    module, client, admin = engine_client
    root = module.APPS_DIR / 'notes'
    (root / 'server.py').write_text("raise RuntimeError('unexpected start')")
    (root / 'app.json').write_text(json.dumps({
        'manifest_version': 2, 'id': 'notes', 'label': 'Notes', 'icon': 'N', 'default_target': 'web',
        'targets': {'web': {'kind': 'web', 'runtime': {'driver': 'process',
            'start': {'argv': [sys.executable, 'server.py']},
            'health': {'path': '/health', 'timeout_seconds': 2, 'interval_seconds': 0.02}}}},
    }))
    (root / 'app-tools.json').write_text(json.dumps({'schema_version': 1, 'tools': [{
        'name': 'act', 'path': '/do', 'description': 'Fixture',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    }]}))
    assert client.post('/api/app-engine/catalog/refresh', headers=admin).status_code == 200
    plan = client.post('/api/app-engine/apps/notes/preview', headers=admin, json={}).json()
    assert client.post('/api/app-engine/plans/' + plan['fingerprint'] + '/approve', headers=admin).status_code == 204
    issued = client.post('/api/assistant/scoped-keys', headers=admin, json={
        'name': 'temporary', 'apps': ['notes'], 'tools': ['app__notes__act']}).json()
    entered, release = threading.Event(), threading.Event()
    gateway, manager = module._app_runtime.gateway, module._app_runtime.lifecycle
    attempts = []
    delayed = {'gateway': (gateway, 'open'), 'scope': (manager, 'preview'),
               'preparation': (manager, '_prepare'), 'starting': (manager, '_spawn')}
    target, name = delayed[stage]
    original = getattr(target, name)
    previews = 0

    async def pause(*args, **kwargs):
        nonlocal previews
        previews += 1
        # The first preview is the tool's approval lookup. The second
        # is inside the real lifecycle, before the single-flight lock.
        if stage != 'scope' or previews == 2:
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)
        return await original(*args, **kwargs)

    async def forbidden(*args, **kwargs):
        attempts.append('spawn')
        raise OSError('fixture process launch refused')

    monkeypatch.setattr(target, name, pause)
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', forbidden)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(rpc, client, issued['key'], 'tools/call', {'name': 'app__notes__act'})
        try:
            assert entered.wait(5)
            assert client.delete('/api/assistant/scoped-keys/' + issued['id'], headers=admin).status_code == 204
        finally:
            release.set()
        response = pending.result(timeout=6)
    assert not attempts and not gateway._sessions and not manager._active
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_revocation_inside_preparation_lock_blocks_install(tmp_path):
    root = tmp_path / 'app'
    root.mkdir()
    _write_counter(root)
    install = CommandStep(argv=(sys.executable, 'counter.py', 'install.count', 'install.out'),
                          outputs=('install.out',))
    manager = _manager(tmp_path, _manifest(root, install=(install,)), max_active_executions_per_app=1)
    request = _request()
    plan = await manager.preview(request)
    allowed = True

    def check():
        if not allowed:
            raise PermissionError('authorization changed')

    class Gate(asyncio.Lock):
        async def acquire(self):
            nonlocal allowed
            allowed = False
            return await super().acquire()

    manager._prepare_locks[plan.fingerprint] = Gate()
    try:
        with pytest.raises(AuthorizationError, match='authorization'):
            await manager.launch_authorized(request, None, check)
        assert not (root / 'install.count').exists()
        assert not manager._active and not manager._active_executions
    finally:
        await manager.shutdown()


@pytest.mark.skipif(os.name != 'posix', reason='Unix socket fixture')
@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['install', 'start'])
async def test_revocation_while_connecting_to_execution_broker(tmp_path, monkeypatch, phase):
    root = tmp_path / 'app'
    root.mkdir()
    _write_counter(root)
    install = CommandStep(argv=(sys.executable, 'counter.py', 'install.count', 'install.out'),
                          outputs=('install.out',))
    manifest = _manifest(root, install=(install,) if phase == 'install' else ())
    manager = _manager(tmp_path, manifest, isolation_policy=ProcessIsolationPolicy.from_value('enforce'),
                       max_active_executions_per_app=1)
    events = []
    allowed = True
    entered, resume = asyncio.Event(), asyncio.Event()

    class Writer:
        def write(self, data):
            events.append('write')
            raise OSError('unexpected handoff')

        def close(self):
            events.append('closed')

        async def wait_closed(self):
            events.append('joined')

    async def connect(_):
        entered.set()
        await resume.wait()
        return asyncio.StreamReader(), Writer()

    def check():
        if not allowed:
            raise PermissionError('expired')

    monkeypatch.setattr(asyncio, 'open_unix_connection', connect)
    monkeypatch.setattr('app_engine.isolation_client._require_root_peer', lambda _: events.append('verified'))
    task = asyncio.create_task(manager.launch_authorized(_request(), None, check))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        allowed = False
        resume.set()
        with pytest.raises(AuthorizationError, match='authorization'):
            await task
        assert events == ['verified', 'closed', 'joined']
        assert not manager._active and not manager._active_executions
    finally:
        resume.set()
        await asyncio.gather(task, return_exceptions=True)
        await manager.shutdown()
