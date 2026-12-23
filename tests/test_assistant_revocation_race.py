"""Revocation must cover requests that have not dispatched their tool yet."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app_engine.assistant import create_assistant_router
from app_engine.contracts import HostSubject
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
from app_engine.transport import wrap_asgi


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['revoke', 'rotate', 'keep'])
@pytest.mark.parametrize('adapted', [False, True])
async def test_key_change_during_streamed_body_prevents_late_state_write(tmp_path, change, adapted):
    apps = tmp_path / 'apps'
    root = apps / 'notes'
    root.mkdir(parents=True)
    (root / 'app.json').write_text(json.dumps({'id': 'notes', 'label': 'Notes', 'icon': 'N'}))
    (root / 'index.html').write_text('Notes')
    state = tmp_path / 'state'
    subject = HostSubject('local', 'admin')
    host = LocalHostAdapter(apps_roots=(apps,), state_root=state, subject=subject)
    runtime = DefaultAppEngineRuntime(host=host, subject=subject, runtime_root=tmp_path / 'runtime')

    def owner(request):
        if request.headers.get('x-test-owner') != 'yes':
            raise HTTPException(403)

    app = FastAPI()
    app.include_router(create_assistant_router(
        runtime, state, require_owner_action=owner,
        is_launcher_host=lambda request: request.url.hostname == 'localhost',
        available=True, approved=lambda app_id: False,
    ))
    await runtime.start()
    try:
        serving_app = wrap_asgi(app) if adapted else app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=serving_app), base_url='http://localhost') as client:
            admin = {'x-test-owner': 'yes'}
            issued = await client.post('/api/assistant/key', headers=admin)
            assert issued.status_code == 200
            headers = {'Authorization': 'Bearer ' + issued.json()['key']}
            read = await client.post('/api/mcp', headers=headers, json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'apps_read_state', 'arguments': {'app_id': 'notes'}},
            })
            revision = read.json()['result']['structuredContent']['revision']
            entered, release = asyncio.Event(), asyncio.Event()

            async def body():
                entered.set()
                await release.wait()
                yield json.dumps({
                    'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                    'params': {'name': 'apps_write_state', 'arguments': {
                        'app_id': 'notes', 'revision': revision, 'state': {'late_write': True},
                    }},
                }).encode()

            pending = asyncio.create_task(client.post('/api/mcp', headers=headers, content=body()))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                if change == 'revoke':
                    assert (await client.delete('/api/assistant/key', headers=admin)).status_code == 204
                elif change == 'rotate':
                    assert (await client.post('/api/assistant/key', headers=admin)).status_code == 200
            finally:
                release.set()
                result = await asyncio.wait_for(pending, 5)

            saved = state / 'saves' / 'owner' / 'notes.json'
            if change == 'keep':
                assert result.status_code == 200
                assert json.loads(saved.read_text()) == {'late_write': True}
            else:
                assert not saved.exists(), 'A revoked credential still dispatched a persistent state mutation'
                assert result.status_code == 401
    finally:
        await runtime.close(1.0)
