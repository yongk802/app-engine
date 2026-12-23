import asyncio
import importlib
import importlib.util
import socket
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

EXTENSION = "app_engine.transport.context"


@pytest.fixture
def transport():
    assert importlib.util.find_spec("app_engine.transport"), "the reusable ASGI boundary is missing"
    return importlib.import_module("app_engine.transport")


async def unused(*_args):
    pytest.fail("unexpected ASGI event")


@pytest.mark.asyncio
async def test_scope_and_stream_are_passed_without_aliasing_or_coalescing(transport):
    request = {"type": "http.request", "body": b"input", "more_body": False}
    response = {"type": "http.response.start", "status": 200,
                "headers": [(b"set-cookie", b"a=1"), (b"set-cookie", b"b=2")]}
    end = {"type": "http.response.body", "body": b"output", "more_body": False}
    scope = {"type": "http", "path": "/sample", "raw_path": b"/%73ample", "query_string": b"q=1&q=2",
             "headers": [(b"x-request-id", b"client"), (b"x-app-engine-mtls-proxy", b"synthetic")],
             "state": {"test": object()}, "extensions": {"testing.other": {}}}
    ids, received, sent, receipts = [], [], [], []

    async def receive():
        received.append(request)
        return request

    async def send(message):
        sent.append(message)

    async def app(adapted, original_receive, original_send):
        assert adapted is not scope
        assert adapted["state"] is scope["state"]
        assert {key: value for key, value in adapted.items() if key != "extensions"} == {
            key: value for key, value in scope.items() if key != "extensions"
        }
        assert adapted["extensions"]["testing.other"] == {}
        context = transport.read_context(adapted)
        assert context.version == "1.0"
        assert context.connection_id is context.stream_id is context.verified_peer is context.deadline_monotonic_ns is None
        assert context.capabilities == ()
        ids.append(context.request_id)
        assert not received or len(received) == len(ids) - 1
        assert await original_receive() is request
        await original_send(response)
        await original_send(end)

    adapter = transport.wrap_asgi(app, observe=receipts.append)
    await adapter(scope, receive, send)
    await adapter(scope, receive, send)
    assert scope["extensions"] == {"testing.other": {}}
    assert len(set(ids)) == 2 and "client" not in ids
    assert all(actual is expected for actual, expected in zip(sent, [response, end, response, end], strict=True))
    assert [(r.request_id, r.request_body_bytes, r.response_body_bytes, r.outcome, r.active_at_start) for r in receipts] == [
        (request_id, 5, 6, "terminal_send_returned", 1) for request_id in ids
    ]


@pytest.mark.parametrize("override", [
    {"version": "1"}, {"connection_id": "socket"}, {"capabilities": ["stream-id"]},
    {"deadline_monotonic_ns": True, "capabilities": ["exchange-deadline"]},
    {"verified_peer": {"issuer_id": "synthetic-ca", "principal_id": "peer", "provenance": "header"},
     "capabilities": ["verified-peer"]},
])
def test_invalid_context_cannot_be_read_as_authority(transport, override):
    with pytest.raises(transport.InvalidTransportContext):
        transport.read_context({"extensions": {EXTENSION: {"version": "1.0", "request_id": "sample", **override}}})


def test_context_versions_allow_additions_and_refuse_an_unknown_major(transport):
    assert transport.read_context({}) is None
    values = {"version": "1.2", "request_id": "sample", "capabilities": ["future", "connection-id"],
              "future_key": True, "connection_id": "socket"}
    scope = {"extensions": {EXTENSION: values}}
    context = transport.read_context(scope)
    assert context.version == "1.2" and context.connection_id == "socket"
    assert context.capabilities == ("connection-id",)
    values["version"] = "2.0"
    with pytest.raises(transport.UnsupportedContextVersion):
        transport.read_context(scope)


@pytest.mark.asyncio
async def test_context_collision_is_rejected_before_dispatch(transport):
    scope = {"type": "http", "extensions": {EXTENSION: {}}}
    with pytest.raises(transport.InvalidTransportContext):
        await transport.wrap_asgi(unused)(scope, unused, unused)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["websocket", "lifespan"])
async def test_non_http_scopes_pass_through_verbatim(transport, kind):
    scope = {"type": kind, "state": {}}

    async def app(passed, receive, send):
        assert passed is scope and receive is unused and send is unused

    await transport.wrap_asgi(app)(scope, unused, unused)


@pytest.mark.asyncio
async def test_context_only_adapter_leaves_provider_io_callables_in_place(transport):
    async def app(scope, receive, send):
        assert transport.read_context(scope).version == "1.0"
        assert receive is send is unused

    await transport.wrap_asgi(app)({"type": "http"}, unused, unused)


@pytest.mark.asyncio
async def test_blocked_send_does_not_pull_another_request_chunk(transport):
    entered, release = asyncio.Event(), asyncio.Event()
    bodies = iter((b"first", b"second"))
    pulls = []

    async def receive():
        body = next(bodies)
        pulls.append(body)
        return {"type": "http.request", "body": body, "more_body": len(pulls) == 1}

    async def send(message):
        if message.get("body") == b"first":
            entered.set()
            await release.wait()

    async def app(_scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while True:
            chunk = await receive()
            await send({"type": "http.response.body", "body": chunk["body"], "more_body": chunk["more_body"]})
            if not chunk["more_body"]:
                return

    task = asyncio.create_task(transport.wrap_asgi(app, observe=lambda _receipt: None)({"type": "http"}, receive, send))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert pulls == [b"first"]
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=1)
    assert pulls == [b"first", b"second"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("disconnect_when", "outcome"), [
    ("before", "peer_lost"), ("during", "unknown"), ("after", "terminal_send_returned"),
])
async def test_terminal_send_preserves_backpressure_and_disconnect_order(transport, disconnect_when, outcome):
    receipts = []
    blocked, release = asyncio.Event(), asyncio.Event()
    advanced = asyncio.Event()

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            blocked.set()
            await release.wait()

    async def app(_scope, adapted_receive, adapted_send):
        await adapted_send({"type": "http.response.start", "status": 200, "headers": []})
        if disconnect_when == "before":
            await adapted_receive()
        terminal = asyncio.create_task(adapted_send({"type": "http.response.body", "body": b"event"}))
        await blocked.wait()
        if disconnect_when == "during":
            await adapted_send({"type": "http.response.early_hint", "links": []})
            await adapted_receive()
        assert not terminal.done() and not advanced.is_set()
        release.set()
        await terminal
        advanced.set()
        if disconnect_when == "after":
            await adapted_receive()

    await transport.wrap_asgi(app, observe=receipts.append)({"type": "http"}, receive, send)
    assert len(receipts) == 1 and receipts[0].outcome == outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["trailers", "pathsend", "zerocopysend"])
@pytest.mark.parametrize("advertised", [False, True])
async def test_extension_events_keep_provider_semantics(transport, extension, advertised):
    sent, receipts = [], []
    start = {"type": "http.response.start", "status": 200, "headers": []}
    body = {"type": "http.response.body", "body": b"first"}
    end = {"type": f"http.response.{extension}"}
    events = [start, end]
    if extension == "trailers":
        start["trailers"] = True
        events.insert(1, body)

    async def send(event):
        sent.append(event)

    async def app(_scope, _receive, send_event):
        for event in events:
            await send_event(event)

    scope = {"type": "http", "extensions": {end["type"]: {}} if advertised else {}}
    await transport.wrap_asgi(app, observe=receipts.append)(scope, unused, send)
    assert sent == events
    assert [r.outcome for r in receipts] == ["terminal_send_returned" if advertised else "unknown"]
    assert receipts[0].response_body_bytes == (5 if extension == "trailers" else None if advertised else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
@pytest.mark.parametrize("abort", [OSError, asyncio.CancelledError, ValueError])
async def test_failure_is_forwarded_with_single_accounting_release(transport, abort, spec_version):
    receipts = []

    async def send(event):
        if event["type"] == "http.response.body":
            raise abort()

    async def app(_scope, _receive, send_event):
        await send_event({"type": "http.response.start", "status": 200, "headers": []})
        await send_event({"type": "http.response.body", "body": b"last"})

    adapter = transport.wrap_asgi(app, observe=receipts.append)
    for _ in range(2):
        with pytest.raises(abort):
            await adapter({"type": "http", "asgi": {"spec_version": spec_version}}, unused, send)
    expected = "application_error"
    if abort is asyncio.CancelledError:
        expected = "cancelled"
    if abort is OSError:
        expected = "peer_lost" if spec_version == "2.4" else "unknown"
    assert [(r.active_at_start, r.outcome) for r in receipts] == [(1, expected), (1, expected)]


@pytest.mark.asyncio
async def test_independent_fastapi_consumer_roundtrip_and_live_cancellation(transport):
    started, cancelled, closed = (asyncio.Event() for _ in range(3))
    receipts = []

    @asynccontextmanager
    async def lifespan(_app):
        started.set()
        yield
        closed.set()

    consumer = FastAPI(lifespan=lifespan)

    @consumer.get("/stream")
    async def stream(request: Request):
        if request.headers.get("authorization") != "Bearer fixture":
            raise HTTPException(403)

        async def body():
            try:
                yield b"data: first\n\n"
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        return StreamingResponse(body(), media_type="text/event-stream")

    @consumer.get("/roundtrip")
    async def roundtrip(request: Request):
        if request.headers.get("authorization") != "Bearer fixture":
            raise HTTPException(403)
        context = transport.read_context(request.scope)
        return {"id": context.request_id, "peer": context.verified_peer, "version": context.version}

    server = uvicorn.Server(uvicorn.Config(transport.wrap_asgi(consumer, observe=receipts.append),
                                          log_level="warning", timeout_graceful_shutdown=2))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address, port = listener.getsockname()
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            async with httpx.AsyncClient(base_url=f"http://{address}:{port}", trust_env=False, timeout=3) as client:
                authorization = {"Authorization": "Bearer fixture"}
                initial = (await client.get("/roundtrip", headers=authorization)).json()
                assert initial["peer"] is None and initial["version"] == "1.0"
                assert (await client.get("/stream")).status_code == 403
                async with client.stream("GET", "/stream", headers=authorization) as events:
                    assert (await anext(events.aiter_lines())) == "data: first"
                    sibling = (await client.get("/roundtrip", headers=authorization)).json()
                    assert sibling["id"] != initial["id"] and not cancelled.is_set()
                await asyncio.wait_for(cancelled.wait(), timeout=5)
                followup = (await client.get("/roundtrip", headers=authorization)).json()
                assert initial["id"] != followup["id"]
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=5)
    assert closed.is_set()
    assert [r.outcome for r in receipts] == [
        "terminal_send_returned", "terminal_send_returned", "terminal_send_returned", "peer_lost", "terminal_send_returned"
    ]
    assert receipts[2].request_id == sibling["id"] and receipts[2].active_at_start == 2
    assert receipts[0].request_id == initial["id"] and receipts[-1].request_id == followup["id"]
