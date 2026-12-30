"""Run the official Python MCP client in a separate, pinned client environment."""
from __future__ import annotations

import asyncio
import json
import sys
from importlib.metadata import version

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from http3_mcp_wire import Wire, require


class CurlTransport(httpx.AsyncBaseTransport):
    """Only the finite HTTP exchanges use curl. All MCP logic stays in the SDK."""

    def __init__(self, wire):
        self.wire = wire
        self.observations = []

    async def handle_async_request(self, request):
        require(str(request.url) == self.wire.url, 'unexpected SDK destination')
        body = await request.aread()
        status, media, data = await asyncio.to_thread(
            self.wire.exchange, request.method, dict(request.headers), body)
        self.observations.append({'method': request.method, 'status': status, 'protocol': self.wire.protocol})
        return httpx.Response(status, headers={'content-type': media}, content=data, request=request)


async def run(params):
    sdk = version('mcp')
    require(sdk == '1.30.0', 'unpinned SDK')
    wire = Wire(**params['wire'])
    observed = []
    transport = None
    if wire.protocol != '1.1' or wire.ca:
        transport = CurlTransport(wire)
        observed = transport.observations

    async def observe(response):
        if transport is None:
            require(response.http_version == 'HTTP/1.1', 'unexpected SDK transport')
            observed.append({'method': response.request.method, 'status': response.status_code, 'protocol': '1.1'})

    headers = {'Authorization': 'Bearer ' + params['token']}
    async with httpx.AsyncClient(headers=headers, transport=transport, timeout=10, trust_env=False,
                                 event_hooks={'response': [observe]}) as client:
        async with streamable_http_client(wire.url, http_client=client) as (reader, writer, get_session_id):
            async with ClientSession(reader, writer) as session:
                result = await session.initialize()
                require(result.protocolVersion == '2025-11-25' and result.capabilities.tools is not None
                        and get_session_id() is None, 'unexpected initialization')
                listed = await session.list_tools()
                require(sorted(t.name for t in listed.tools) == ['apps_read_state', 'apps_write_state'],
                        'incorrect SDK tool exposure')
                ok = await session.call_tool('apps_read_state', {'app_id': 'notes'})
                require(ok.isError is False and ok.structuredContent['state'] == {}, 'authorized SDK read failed')
                denied = await session.call_tool('apps_write_state', {
                    'app_id': 'notes', 'revision': ok.structuredContent['revision'], 'state': {'fixture': True},
                })
                require(denied.isError is True and 'outside' in denied.content[0].text,
                        'SDK write permission refusal missing')
    require([row['status'] for row in observed if row['method'] == 'POST'] == [200, 202, 200, 200, 200],
            'unexpected SDK operations')
    return {'client': 'mcp', 'version': sdk, 'httpx': httpx.__version__,
            'http': 'curl' if transport else 'httpx', 'session': 'stateless', 'protocol': result.protocolVersion,
            'exchanges': observed, 'read': 'allowed', 'write': 'denied'}


if __name__ == '__main__':
    try:
        print(json.dumps(asyncio.run(asyncio.wait_for(run(json.load(sys.stdin)), timeout=30)), sort_keys=True))
    except Exception:
        # Neither provider tracebacks nor exception strings belong in a transcript.
        raise SystemExit('fixture SDK verification failed') from None
