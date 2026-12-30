"""Validate stateless MCP request envelopes and stream bounded March replies."""
from __future__ import annotations

import asyncio
import json

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

MAX_BATCH = 8
BATCH_SECONDS = 60.0
SEND_SECONDS = 10.0
NO_STORE = {'Cache-Control': 'no-store'}


def requests_in(data, version):
    """Validate the whole envelope before any side effect. No server requests."""
    batch = isinstance(data, list)
    if batch and (version != '2025-03-26' or not 1 <= len(data) <= MAX_BATCH):
        raise ValueError
    calls = []
    ids = set()
    for item in data if batch else [data]:
        if (not isinstance(item, dict) or item.get('jsonrpc') != '2.0'
                or not isinstance(item.get('method'), str)
                or not isinstance(item.get('params', {}), dict)
                or 'result' in item or 'error' in item):
            raise ValueError
        method = item['method']
        if batch and method == 'initialize':
            raise ValueError
        if 'id' not in item:
            if not method.startswith('notifications/'):
                raise ValueError
            continue
        identity = item['id']
        if type(identity) not in (str, int) or identity in ids or method.startswith('notifications/'):
            raise ValueError
        ids.add(identity)
        calls.append(item)
    return calls


async def _events(calls, dispatch):
    loop = asyncio.get_running_loop()
    end = loop.time() + BATCH_SECONDS
    for item in calls:
        try:
            remaining = end - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            reply = await asyncio.wait_for(dispatch(item), remaining)
        except HTTPException:
            # Authorization can change after the HTTP headers have been sent.
            reply = _error(item, -32001, 'Authorization required')
        except asyncio.TimeoutError:
            reply = _error(item, -32002, 'Deadline reached. Check side effects before retrying.')
        yield b'data: ' + json.dumps(reply, separators=(',', ':'), allow_nan=False,
                                     ensure_ascii=False).encode() + b'\n\n'


def _error(item, code, message):
    return {'jsonrpc': '2.0', 'id': item['id'], 'error': {'code': code, 'message': message}}


class MarchBatchResponse(StreamingResponse):
    """One shared slot for the whole stream. Never gather or queue later calls."""

    def __init__(self, calls, dispatch, slots):
        self.slots = slots
        super().__init__(_events(calls, dispatch), media_type='text/event-stream',
                         headers={**NO_STORE, 'X-Accel-Buffering': 'no'})

    async def __call__(self, scope, receive, send):
        if self.slots.locked():
            busy = JSONResponse({'detail': 'Too many concurrent MCP requests'}, status_code=429, headers=NO_STORE)
            return await busy(scope, receive, send)

        async def bounded_send(message):
            try:
                await asyncio.wait_for(send(message), SEND_SECONDS)
            except asyncio.TimeoutError as exc:
                raise OSError('MCP stream send deadline reached') from exc

        async with self.slots:
            try:
                await super().__call__(scope, receive, bounded_send)
            finally:
                await self.body_iterator.aclose()
