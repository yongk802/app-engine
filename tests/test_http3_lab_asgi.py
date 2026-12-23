"""The bridge parses trusted metadata without consuming ASGI events."""

from __future__ import annotations

import base64
import json

import pytest

from app_engine.http3_lab_asgi import authenticated_lab_app
from app_engine.transport import EXTENSION, read_context

GENERATION = "a" * 32
REQUEST = "b" * 32
HEADER = b"x-app-engine-lab-context"


def encoded(**overrides):
    envelope = {
        "version": "1.0", "generation": GENERATION, "request_id": REQUEST,
        "scheme": "https", "authority": "app.localhost:9443", "client_ip": "192.0.2.17",
    }
    return base64.urlsafe_b64encode(json.dumps(envelope | overrides).encode()).rstrip(b"=")


def scope_with(additional_headers, **overrides):
    return {
        "type": "http", "scheme": "https", "server": ("127.0.0.1", 32100),
        "client": ("127.0.0.1", 49000), "extensions": {"example": {"value": 3}},
        "headers": [(b"host", b"app.localhost:9443"), *additional_headers],
    } | overrides


async def call(scope):
    calls = []
    events = []

    async def receive():
        return {"type": "http.request", "body": b"chunk", "more_body": True}

    async def send(message):
        events.append(message)

    async def app(adapted, app_receive, app_send):
        calls.append((adapted, app_receive is receive, app_send is send))

    await authenticated_lab_app(app, GENERATION)(scope, receive, send)
    return calls, events


@pytest.mark.asyncio
async def test_authenticated_context_preserves_streaming_and_the_real_listener():
    scope = scope_with([
        (HEADER, encoded()), (b"x-forwarded-for", b"bad"),
        (b"forwarded", b"bad"), (b"x-app-engine-mtls-proxy", b"bad"),
        (b"authorization", b"Bearer example"),
    ])
    calls, events = await call(scope)
    [(adapted, same_receive, same_send)] = calls
    assert not events and same_receive and same_send
    assert adapted["server"] == scope["server"]
    assert adapted["client"] == ("192.0.2.17", 0)
    assert adapted["scheme"] == "https"
    assert adapted["headers"] == [(b"host", b"app.localhost:9443"), (b"authorization", b"Bearer example")]
    assert adapted["extensions"]["example"] is scope["extensions"]["example"]
    assert read_context(adapted).request_id == REQUEST
    assert read_context(adapted).verified_peer is None
    assert EXTENSION not in scope["extensions"] and len(scope["headers"]) == 6


@pytest.mark.asyncio
async def test_authenticated_context_accepts_an_ipv6_authority_and_client():
    authority = "[::1]:9443"
    context = encoded(authority=authority, client_ip="2001:db8::17")
    scope = scope_with([], headers=[(b"host", authority.encode()), (HEADER, context)])
    calls, events = await call(scope)
    assert not events
    [(adapted, _, _)] = calls
    assert adapted["client"] == ("2001:db8::17", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("headers,overrides", [
    ([], {}),
    ([(HEADER, encoded()), (HEADER.upper(), encoded())], {}),
    ([(HEADER, encoded() + b"=")], {}),
    ([(HEADER, b"a" * 4096)], {}),
    ([(HEADER, encoded(generation="c" * 32))], {}),
    ([(HEADER, encoded(client_ip="not-an-ip"))], {}),
    ([(HEADER, encoded(client_ip="fe80::1%eth0"))], {}),
    ([(HEADER, encoded(authority="another.localhost:9443"))], {}),
    ([(HEADER, encoded(authority="app.localhost:9443/path"))], {
        "headers": [(b"host", b"app.localhost:9443/path"),
                    (HEADER, encoded(authority="app.localhost:9443/path"))],
    }),
    ([(HEADER, encoded()), (b"host", b"app.localhost:9443")], {}),
    ([(HEADER, encoded())], {"server": ("192.0.2.8", 32100)}),
    ([(HEADER, encoded())], {"client": ("192.0.2.8", 49000)}),
    ([(HEADER, encoded())], {"scheme": "http"}),
    ([(HEADER, encoded())], {"extensions": {EXTENSION: {}}}),
])
async def test_untrusted_context_cannot_dispatch_an_http_request(headers, overrides):
    calls, events = await call(scope_with(headers, **overrides))
    assert not calls
    assert events[0]["type"] == "http.response.start"
    assert 400 <= events[0]["status"] < 500


@pytest.mark.asyncio
async def test_lifespan_passes_through_and_websocket_has_explicit_refusal():
    lifespan = {"type": "lifespan"}
    calls, events = await call(lifespan)
    assert calls == [(lifespan, True, True)] and not events
    calls, events = await call(scope_with([(HEADER, encoded())], type="websocket"))
    assert not calls
    assert events == [{"type": "websocket.close", "code": 1008}]
