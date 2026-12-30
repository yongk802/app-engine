"""A browser grant can change while a valid request is awaiting its body."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from test_public_origin import APP, PUBLIC, load_engine, public_client

from app_engine.backend_bindings import binding_fingerprint
from app_engine.public_origin import SESSION_COOKIE


def player_fixture(tmp_path, monkeypatch):
    module = load_engine(tmp_path, monkeypatch, APP_ENGINE_PUBLIC_ORIGIN=PUBLIC,
                         APP_ENGINE_ADMIN_SECRET='test-owner-secret')
    player, invite = module._accounts.create_player('fixture', ['notes'])
    _, token = module._accounts.redeem_invite(invite, 'test-player-password')
    return module, player['id'], token


def paused_request(module, player_id, token, change, action, entered, release):
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(action)
        try:
            assert entered.wait(5)
            if change == 'restrict':
                module._accounts.update_player(player_id, apps=[])
            elif change == 'sign_out':
                module._accounts.revoke_session(token)
        finally:
            release.set()
        return result.result(timeout=5)


@pytest.mark.parametrize('change', ['restrict', 'sign_out', 'allow'])
def test_recheck_public_player_before_dispatch(tmp_path, monkeypatch, change):
    module, player_id, token = player_fixture(tmp_path, monkeypatch)
    root = module.APPS_DIR / 'notes'
    origin = 'http://127.0.0.1:18888'
    (root / 'app.json').write_text(json.dumps({'id': 'notes', 'label': 'Notes', 'icon': 'N',
                                                'entry_point': origin}))
    module._record_code_approval(binding_fingerprint('notes', root, origin)[0])
    headers = {'cookie': f'{SESSION_COOKIE}={token}'}
    entered, release = threading.Event(), threading.Event()
    received = []
    gateway = module._app_runtime.gateway
    original = gateway._require_current

    async def after_chunk(record):
        entered.set()
        assert await asyncio.to_thread(release.wait, 5)
        await original(record)

    async def upstream(request):
        received.append(await request.aread())
        return httpx.Response(204, stream=httpx.ByteStream(b''))

    monkeypatch.setattr(gateway, '_require_current', after_chunk)
    monkeypatch.setattr(gateway._client, '_transport', httpx.MockTransport(upstream))
    with public_client(module) as client:
        opened = client.post('/api/app-engine/apps/notes/open', json={}, headers=headers)
        assert opened.status_code == 200
        path = APP + '/api/app-engine/sessions/' + opened.json()['session_id'] + '/proxy/test'

        def post():
            return client.post(path, content=b'fixture', headers=headers)

        response = paused_request(module, player_id, token, change, post, entered, release)
        assert received == ([b'fixture'] if change == 'allow' else [])
        assert response.status_code == (204 if change == 'allow' else 404)


@pytest.mark.parametrize('change', ['restrict', 'sign_out', 'allow'])
@pytest.mark.parametrize('channel', ['cookie', 'bearer'])
def test_recheck_app_save_after_body(tmp_path, monkeypatch, change, channel):
    module, player_id, token = player_fixture(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original = module.Request.body

    async def receive(request):
        data = await original(request)
        if request.method == 'PUT':
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)
        return data

    monkeypatch.setattr(module.Request, 'body', receive)
    with public_client(module) as client:
        if channel == 'cookie':
            session = module._accounts.resolve(token)
            path = APP + '/api/app-state/notes'
            headers = {'cookie': f'{SESSION_COOKIE}={token}',
                       'x-app-state-token': module._app_capability(session, 'notes')}
        else:
            path = '/api/players/state/notes'
            headers = {'authorization': f'Bearer {token}'}

        def put():
            return client.put(path, headers=headers, json={'note': 'fixture'})
        response = paused_request(module, player_id, token, change, put, entered, release)
        saved = module._app_saves.read('notes', player_id)
        if change == 'allow':
            assert response.status_code == 200 and json.loads(saved) == {'note': 'fixture'}
        else:
            assert saved is None and response.status_code in {401, 404}
