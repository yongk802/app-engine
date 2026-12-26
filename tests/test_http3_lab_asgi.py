"""The bridge parses trusted metadata without consuming ASGI events."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from app_engine.http3_lab_asgi import authenticated_lab_app
from app_engine.request_limits import MANAGED_PROXY_ADMISSION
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


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["complete", "cancel", "error"])
async def test_admission_releases_after_streaming_dispatch_exits(end):
    started = asyncio.Queue()
    finish = [asyncio.Event() for _ in range(16)]

    async def downstream(scope, receive, send):
        accepted = scope[MANAGED_PROXY_ADMISSION]("verified-subject")
        await send({"type": "http.response.start", "status": 200 if accepted else 429, "headers": []})
        hold = scope.get("test_hold")
        if accepted and hold is not None:
            started.put_nowait(hold)
            await finish[hold].wait()
            if hold == 0 and end == "error":
                raise OSError("test send failed")
        await send({"type": "http.response.body", "body": b""})

    async def unused_receive():
        raise AssertionError("admission must not consume the body")

    async def send(message):
        pass

    wrapped = authenticated_lab_app(downstream, GENERATION)

    async def invoke(**fields):
        await wrapped(scope_with([(HEADER, encoded())], **fields), unused_receive, send)

    async def status():
        messages = []

        async def capture(message):
            messages.append(message)

        await wrapped(scope_with([(HEADER, encoded())]), unused_receive, capture)
        return messages[0]["status"]

    jobs = [asyncio.create_task(invoke(test_hold=index)) for index in range(16)]
    try:
        for _ in jobs:
            await asyncio.wait_for(started.get(), timeout=3)
        assert await status() == 429
        if end == "cancel":
            jobs[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await jobs[0]
        else:
            finish[0].set()
            if end == "error":
                with pytest.raises(OSError, match="test send failed"):
                    await jobs[0]
            else:
                await jobs[0]
        assert await status() == 200
        assert all(not job.done() for job in jobs[1:])
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
