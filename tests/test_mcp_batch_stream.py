"""Exercise backpressure and cancellation at the ASGI send boundary."""
import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from app_engine import mcp_messages as messages

SCOPE = {'type': 'http', 'asgi': {'spec_version': '2.4'}}
CALLS = [{'id': n} for n in (1, 2)]


async def no_receive():
    await asyncio.Future()


async def collect(dispatch, slots):
    sent = []

    async def send(message):
        sent.append(message)
    await messages.MarchBatchResponse(CALLS, dispatch, slots)(SCOPE, no_receive, send)
    return sent[0]['status'], [json.loads(m['body'][6:]) for m in sent[1:] if m.get('body', b'').startswith(b'data: ')]


@pytest.mark.asyncio
async def test_busy_batch_does_not_wait_or_dispatch():
    slots = asyncio.Semaphore(1)

    async def forbidden(*_):
        pytest.fail('unauthorized dispatch')
    async with slots:
        assert await asyncio.wait_for(collect(forbidden, slots), 1) == (429, [])
    assert not slots.locked()


@pytest.mark.asyncio
async def test_batch_stops_at_the_first_unconsumed_item():
    slots = asyncio.Semaphore(1)
    calls = []
    holding = asyncio.Event()

    async def dispatch(item):
        calls.append(item['id'])
        return item

    async def send(message):
        if message['type'] == 'http.response.body':
            holding.set()
            await asyncio.Future()
    response = messages.MarchBatchResponse(CALLS, dispatch, slots)
    task = asyncio.create_task(response(SCOPE, no_receive, send))
    try:
        await asyncio.wait_for(holding.wait(), 1)
        assert slots.locked() and calls == [1]
        assert await collect(dispatch, slots) == (429, [])
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not slots.locked() and calls == [1]


@pytest.mark.asyncio
async def test_correlated_reauthorization_error_after_headers():
    slots = asyncio.Semaphore(1)

    async def dispatch(item):
        if item['id'] == 2:
            raise HTTPException(401, 'UNPUBLISHED_FIXTURE')
        return item
    status, events = await collect(dispatch, slots)
    assert status == 200 and events[0] == CALLS[0]
    assert events[1]['id'] == 2 and events[1]['error']['code'] == -32001
    assert 'UNPUBLISHED_FIXTURE' not in repr(events)
    assert not slots.locked()


@pytest.mark.asyncio
async def test_batch_deadline_does_not_start_later_calls(monkeypatch):
    monkeypatch.setattr(messages, 'BATCH_SECONDS', 0.05)
    slots = asyncio.Semaphore(1)
    started = []
    finished = []

    async def dispatch(item):
        started.append(item['id'])
        try:
            await asyncio.Future()
        finally:
            finished.append(item['id'])
    status, events = await asyncio.wait_for(collect(dispatch, slots), 2)
    assert status == 200 and started == finished == [1]
    assert [event['error']['code'] for event in events] == [-32002, -32002]
    assert not slots.locked()


@pytest.mark.asyncio
async def test_nonreading_client_does_not_pin_an_execution_slot(monkeypatch):
    monkeypatch.setattr(messages, 'SEND_SECONDS', 0.05)
    slots = asyncio.Semaphore(1)
    started = []

    async def dispatch(item):
        started.append(item['id'])
        return item

    async def send(message):
        if message['type'] == 'http.response.body':
            await asyncio.Future()
    response = messages.MarchBatchResponse(CALLS, dispatch, slots)
    with pytest.raises(ClientDisconnect):
        await asyncio.wait_for(response(SCOPE, no_receive, send), 1)
    assert started == [1]
    assert not slots.locked()


@pytest.mark.asyncio
async def test_many_slow_writes_share_one_absolute_deadline(monkeypatch):
    monkeypatch.setattr(messages, 'BATCH_SECONDS', 0.08)
    monkeypatch.setattr(messages, 'SEND_SECONDS', 0.15)
    slots = asyncio.Semaphore(1)
    started = []

    async def dispatch(item):
        started.append(item['id'])
        return {'id': item['id'], 'result': 'x' * 240000}

    async def send(message):
        if message.get('body'):
            await asyncio.sleep(0.03)

    response = messages.MarchBatchResponse(CALLS, dispatch, slots)
    with pytest.raises(ClientDisconnect):
        await asyncio.wait_for(response(SCOPE, no_receive, send), 2)
    assert started == [1]
    assert not slots.locked()


@pytest.mark.asyncio
async def test_large_sse_event_respects_flow_control_and_multibyte_boundaries():
    slots = asyncio.Semaphore(1)
    content = '☁' * 65000
    calls = []
    sent = []
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def dispatch(item):
        calls.append(item['id'])
        return {'id': item['id'], 'result': {'content': content, 'structuredContent': content}}

    async def send(message):
        if 'body' in message and message['body']:
            sent.append(message['body'])
            if len(sent) == 1:
                waiting.set()
                await resume.wait()

    response = messages.MarchBatchResponse(CALLS, dispatch, slots)
    task = asyncio.create_task(response(SCOPE, no_receive, send))
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        assert calls == [1] and len(sent) == 1 and slots.locked()
    finally:
        resume.set()
        await asyncio.wait_for(task, 2)
    assert max(map(len, sent)) <= 16384
    events = [json.loads(line[6:]) for line in b''.join(sent).splitlines() if line]
    assert [e['id'] for e in events] == [1, 2]
    assert all(e['result']['content'] == e['result']['structuredContent'] == content for e in events)
