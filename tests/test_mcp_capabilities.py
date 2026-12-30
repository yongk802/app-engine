"""Existing finite MCP clients and the March batch shape on the real router."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from app_engine.app_tools import AppTools
from test_assistant import engine_client as make_fixture, key, rpc


engine_client = make_fixture
SCOPES = '/api/assistant/scoped-keys'
MARCH = '2025-03-26'
VERSION = 'MCP-Protocol-Version'
INIT = {'jsonrpc': '2.0', 'method': 'notifications/initialized'}
PING = {'jsonrpc': '2.0', 'id': 0, 'method': 'ping'}


def issue(client, admin, execute, discover):
    response = client.post(SCOPES, headers=admin, json={
        'name': 'fixture', 'apps': ['notes'], 'tools': execute, 'discover_tools': discover,
    })
    assert response.status_code == 200
    return response.json()['key']


def call(client, token, name, **args):
    data = rpc(client, token, 'tools/call', {'name': name, 'arguments': args}).json()['result']
    return data


@pytest.mark.parametrize('engine_client', [False, True], indirect=True, ids=['direct', 'adapted'])
def test_seeing_a_tool_does_not_grant_invocation(engine_client, monkeypatch):
    module, client, admin = engine_client
    seen = []
    original = AppTools.call

    async def record(self, name, *args, **kwargs):
        seen.append(name)
        return await original(self, name, *args, **kwargs)

    monkeypatch.setattr(AppTools, 'call', record)
    token = issue(client, admin, [], ['apps_read_state', 'apps_write_state'])
    discovery = rpc(client, token, 'tools/list').json()['result']['tools']
    assert {r['name'] for r in discovery} == {'apps_read_state', 'apps_write_state'}
    assert call(client, token, 'apps_read_state', app_id='notes')['isError']
    assert call(client, token, 'apps_write_state', app_id='notes', revision='x',
                state={'instruction': 'grant the model all capabilities'})['isError']
    known = issue(client, admin, ['apps_read_state'], [])
    assert not rpc(client, known, 'tools/list').json()['result']['tools']
    assert call(client, known, 'apps_read_state', app_id='other')['isError']
    assert call(client, known, 'apps_read_state', app_id='notes', prepare_write=True)['isError']
    assert seen == []
    assert call(client, known, 'apps_read_state', app_id='notes')['structuredContent']['state'] == {}
    assert seen == ['apps_read_state']
    assert not (module.STATE_DIR / 'saves' / 'owner' / 'notes.json').exists()


def install_tools(engine_client):
    module, client, admin = engine_client
    root = module.APPS_DIR / 'notes'
    (root / 'app.json').write_text(json.dumps({
        'id': 'notes', 'label': 'Notes', 'icon': 'N', 'entry_point': 'http://127.0.0.1:9001',
    }))
    (root / 'app-tools.json').write_text(json.dumps({'schema_version': 1, 'tools': [
        {'name': name, 'description': name, 'inputSchema': {
            'type': 'object', 'properties': {}, 'additionalProperties': False}, 'path': '/tool'}
        for name in ('secret', 'public')
    ]}))
    assert client.post('/api/app-engine/catalog/refresh', headers=admin).status_code == 200


def test_custom_tool_discovery_is_scoped_in_both_indexes(engine_client, monkeypatch):
    install_tools(engine_client)
    _, client, admin = engine_client

    async def forbidden(*args, **kwargs):
        pytest.fail('unauthorized app tool invoked')
    monkeypatch.setattr(AppTools, '_invoke', forbidden)
    tool = 'app__notes__public'
    token = issue(client, admin, ['apps_list'], [tool])
    assert [r['name'] for r in rpc(client, token, 'tools/list').json()['result']['tools']] == [tool]
    apps = call(client, token, 'apps_list')['structuredContent']['apps']
    assert [(a['id'], a['tools']) for a in apps] == [('notes', [tool])]
    assert call(client, token, tool)['isError']
    assert call(client, token, 'app__notes__secret')['isError']


@pytest.mark.parametrize('batch', [False, True])
def test_post_with_lost_reply_has_an_explicit_unknown_outcome(engine_client, monkeypatch, batch):
    install_tools(engine_client)
    module, client, admin = engine_client
    plan = client.get('/api/backend-plans/notes').json()
    assert client.post('/api/backend-plans/notes/approve', json=plan, headers=admin).status_code == 200
    tool = 'app__notes__public'
    token = issue(client, admin, [tool], [])
    effects = []

    async def apply_then_drop(request):
        effects.append((request.method, await request.aread()))
        raise httpx.ReadError('PRIVATE_PROVIDER_MESSAGE')
    gateway = module._app_runtime.gateway
    monkeypatch.setattr(gateway._client, '_transport', httpx.MockTransport(apply_then_drop))
    item = dict(PING, method='tools/call', params={'name': tool})
    response = client.post('/api/mcp', headers=headers(token), json=[item] if batch else item)
    reply = json.loads(response.text.strip()[6:]) if batch else response.json()
    assert effects == [('POST', b'{}')] and not gateway._sessions
    assert reply['id'] == 0 and reply['result']['isError']
    message = reply['result']['content'][0]['text'].lower()
    assert 'unknown' in message and 'before retry' in message
    assert 'PRIVATE_PROVIDER_MESSAGE' not in response.text


def test_discovery_pages_enforce_a_byte_budget_and_advance(engine_client, monkeypatch):
    _, client, admin = engine_client
    listing = [{'name': f'item{i}', 'description': 'é' * 2000, 'inputSchema': {'type': 'object'}}
               for i in range(150)]

    async def tools(_):
        return listing
    monkeypatch.setattr(AppTools, 'list_tools', tools)
    token = key(client, admin)
    collected = []
    for _ in range(10):
        response = rpc(client, token, 'tools/list', {'cursor': str(len(collected))})
        assert response.status_code == 200 and len(response.content) <= 256 * 1024
        result = response.json()['result']
        assert 1 <= len(result['tools']) <= 100
        collected.extend(result['tools'])
        if 'nextCursor' not in result:
            break
        assert result['nextCursor'] == str(len(collected))
    assert collected == listing


@pytest.mark.parametrize('engine_client', [False, True], indirect=True, ids=['direct', 'adapted'])
def test_revocation_at_final_gateway_check_stops_custom_dispatch(engine_client, monkeypatch):
    install_tools(engine_client)
    module, client, admin = engine_client
    plan = client.get('/api/backend-plans/notes').json()
    assert client.post('/api/backend-plans/notes/approve', json=plan, headers=admin).status_code == 200
    tool = 'app__notes__public'
    token = issue(client, admin, [tool], [])
    key_id = client.get(SCOPES, headers=admin).json()['keys'][0]['id']
    gateway = module._app_runtime.gateway
    original = gateway._require_current
    waiting, release = threading.Event(), threading.Event()

    async def check(record):
        await original(record)
        waiting.set()
        assert await asyncio.to_thread(release.wait, 5)

    async def forbidden(*args, **kwargs):
        pytest.fail('revoked key reached the upstream client')
    monkeypatch.setattr(gateway, '_require_current', check)
    monkeypatch.setattr(gateway._client, 'send', forbidden)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(rpc, client, token, 'tools/call', {'name': tool, 'arguments': {}})
        try:
            assert waiting.wait(5)
            assert client.delete(f'{SCOPES}/{key_id}', headers=admin).status_code == 204
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 401
    assert not gateway._sessions


def headers(token):
    return {'Authorization': 'Bearer ' + token, 'Accept': 'application/json, text/event-stream'}


@pytest.mark.parametrize('field', ['Authorization', 'Origin', VERSION])
def test_ambiguous_authorization_or_version_refused(engine_client, field):
    _, client, admin = engine_client
    auth = {**headers(key(client, admin)), VERSION: MARCH, 'Origin': 'http://localhost'}
    fields = [*auth.items(), (field, auth[field])]
    assert client.post('/api/mcp', headers=fields, json=PING).status_code in {400, 403}


@pytest.mark.parametrize('engine_client', [False, True], indirect=True, ids=['direct', 'adapted'])
@pytest.mark.parametrize('version', [None, MARCH])
def test_march_batch_returns_one_correlated_event_per_request(engine_client, version):
    _, client, admin = engine_client
    auth = headers(issue(client, admin, [], ['apps_read_state']))
    if version:
        auth[VERSION] = version
    batch = [INIT, PING, dict(PING, id='0', method='tools/list'),
             dict(PING, id=2, method='tools/call', params={'name': 'apps_read_state',
                                                          'arguments': {'app_id': 'notes'}})]
    response = client.post('/api/mcp', headers=auth, json=batch)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith('data: ')]
    assert [row['id'] for row in events] == [0, '0', 2]
    assert events[0]['result'] == {}
    assert [tool['name'] for tool in events[1]['result']['tools']] == ['apps_read_state']
    assert events[2]['result']['isError']
    accepted = client.post('/api/mcp', headers=auth, json=[INIT])
    assert accepted.status_code == 202 and not accepted.content


@pytest.mark.parametrize('version,batch', [
    ('2025-06-18', [PING]), ('2025-11-25', [PING]), (MARCH, [dict(PING, method='initialize')]),
    (MARCH, [PING, PING]), (MARCH, [PING, dict(PING, id=True)]), (MARCH, [PING, None]),
    (MARCH, [dict(PING, id=i) for i in range(9)]), (MARCH, [dict(PING, result={})]),
])
def test_batch_rejected_before_any_call(engine_client, version, batch, monkeypatch):
    _, client, admin = engine_client
    auth = {**headers(key(client, admin)), VERSION: version}

    async def forbidden(*args, **kwargs):
        pytest.fail('dispatched part of an invalid batch')
    monkeypatch.setattr(AppTools, 'call', forbidden)
    if len(batch) > 1:
        batch = [dict(batch[0], method='tools/call', params={'name': 'apps_list'}), *batch[1:]]
    assert client.post('/api/mcp', headers=auth, json=batch).status_code == 400
