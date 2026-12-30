"""Deterministic stream disposal and application-side effect boundaries."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import ClientDisconnect

from app_engine.app_tools import AppTools
from app_engine.contracts import HostSubject, ProxyRequest
from app_engine.gateway import DefaultAppGateway
from app_engine.routes import _streaming_proxy_response
from app_engine.runtime import DefaultAppEngineRuntime
from test_gateway_service import _body, _Catalog, _Lifecycle, _manifest, _open_request


def gateway_for(tmp_path, upstream, lifecycle):
    catalog = _Catalog(_manifest(tmp_path, managed=True))
    return DefaultAppGateway(catalog=catalog, catalog_key=catalog.key, lifecycle=lifecycle,
                             transport=httpx.MockTransport(upstream))


def request(path="/stream"):
    return ProxyRequest("GET", path, (), (), _body())


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["headers", "chunk", "waiting", "explicit"])
async def test_failed_send_or_cancel_always_disposes_the_owned_upstream(tmp_path, when):
    events = []
    blocked = asyncio.Event()

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            events.append("started")
            yield b"first"
            blocked.set()
            await asyncio.Event().wait()

        async def aclose(self):
            await asyncio.sleep(0)
            events.append("closed")

    async def upstream(_request):
        return httpx.Response(200, stream=Source())

    async def receive():
        await blocked.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if ((when == "headers" and message["type"] == "http.response.start") or
                (when == "chunk" and message.get("body"))):
            raise OSError("lost socket")

    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, upstream, lifecycle)
    session = await gateway.open(_open_request())
    try:
        result = await gateway.proxy(session, request())
        if when == "explicit":
            await result.body.aclose()
        else:
            response = _streaming_proxy_response(result)
            scope = {"type": "http", "asgi": {"spec_version": "2.3" if when == "waiting" else "2.4"}}
            if when == "waiting":
                await asyncio.wait_for(response(scope, receive, send), 2)
            else:
                with pytest.raises(ClientDisconnect):
                    await asyncio.wait_for(response(scope, receive, send), 2)
        assert events == (["closed"] if when in ("headers", "explicit") else ["started", "closed"])
        await result.body.aclose()
        assert events.count("closed") == 1
        assert lifecycle.release_calls == []
    finally:
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_cancel_one_while_sibling_finishes_on_the_same_lease(tmp_path):
    events = []
    sibling_started, cancelled = asyncio.Event(), asyncio.Event()
    first_waiting = asyncio.Event()

    class Stream(httpx.AsyncByteStream):
        def __init__(self, path):
            self.path = path

        async def __aiter__(self):
            yield b"first"
            if self.path == "/cancel":
                try:
                    first_waiting.set()
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    events.append("upstream_cancelled")
                    cancelled.set()
                    raise
            sibling_started.set()
            await cancelled.wait()
            yield b"last"

        async def aclose(self):
            await asyncio.sleep(0)
            events.append(self.path + "_closed")

    async def upstream(req):
        return httpx.Response(200, stream=Stream(req.url.path))

    async def receive():
        await first_waiting.wait()
        await sibling_started.wait()
        return {"type": "http.disconnect"}

    async def send(_message):
        pass

    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, upstream, lifecycle)
    session = await gateway.open(_open_request())
    try:
        first = await gateway.proxy(session, request("/cancel"))
        second = await gateway.proxy(session, request("/sibling"))

        async def sibling():
            return [chunk async for chunk in second.body]

        response = _streaming_proxy_response(first)
        scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
        _, chunks = await asyncio.wait_for(asyncio.gather(response(scope, receive, send), sibling()), 2)
        assert chunks == [b"first", b"last"]
        assert events[0] == "upstream_cancelled"
        assert sorted(events[1:]) == ["/cancel_closed", "/sibling_closed"]
        assert not lifecycle.release_calls and not lifecycle.stop_calls
        await gateway.close(session.session_id)
        assert lifecycle.release_calls == [session.launch_id]
    finally:
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_cancellation_during_lease_release_does_not_orphan_the_child(tmp_path):
    entered, finish = asyncio.Event(), asyncio.Event()

    class Paused(_Lifecycle):
        async def release(self, launch_id):
            entered.set()
            await finish.wait()
            await super().release(launch_id)

    lifecycle = Paused()
    gateway = gateway_for(tmp_path, lambda req: pytest.fail("unexpected request"), lifecycle)
    session = await gateway.open(_open_request())
    try:
        pending = asyncio.create_task(gateway.close(session.session_id))
        await asyncio.wait_for(entered.wait(), 2)
        pending.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 2)
        await gateway.close(session.session_id)
        assert lifecycle.leases[session.launch_id] == 0
        assert lifecycle.release_calls == [session.launch_id]
    finally:
        finish.set()
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_interrupted_managed_write_with_valid_json_prefix_is_uncertain(tmp_path):
    events = []

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"result":"looks complete"}'
            raise httpx.ReadError("backend dropped the response")

        async def aclose(self):
            events.append("closed")

    async def upstream(req):
        events.append(req.method)
        return httpx.Response(200, stream=Interrupted())

    async def preview(_request):
        return SimpleNamespace(approval_required=False)

    lifecycle = _Lifecycle()
    lifecycle.preview = preview
    gateway = gateway_for(tmp_path, upstream, lifecycle)
    runtime = SimpleNamespace(gateway=gateway, lifecycle=lifecycle, subject=HostSubject("local", "admin"))
    tools = AppTools(runtime, tmp_path, lambda _: False)
    try:
        with pytest.raises(ValueError, match="unknown"):
            await tools._invoke(_manifest(tmp_path, managed=True), {"path": "/write"}, {})
        assert events == ["POST", "closed"]
        assert lifecycle.release_calls == [lifecycle.launch_id]
    finally:
        await gateway.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["headers", "abandoned", "reading"])
@pytest.mark.parametrize("action", ["shutdown", "session_close"])
async def test_explicit_teardown_cancels_owned_work_before_releasing_lease(tmp_path, stage, action):
    events = []
    waiting = asyncio.Event()

    class Lifecycle(_Lifecycle):
        async def release(self, launch_id):
            events.append("release")
            await super().release(launch_id)

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            waiting.set()
            await asyncio.Event().wait()
            yield b"unreachable"

        async def aclose(self):
            await asyncio.sleep(0)
            events.append("closed")

    async def upstream(_request):
        if stage == "headers":
            waiting.set()
            try:
                await asyncio.Event().wait()
            finally:
                events.append("closed")
        return httpx.Response(200, stream=Stalled())

    lifecycle = Lifecycle()
    gateway = gateway_for(tmp_path, upstream, lifecycle)
    session = await gateway.open(_open_request())
    pending = None
    try:
        if stage == "headers":
            pending = asyncio.create_task(gateway.proxy(session, request()))
        else:
            result = await gateway.proxy(session, request())
            if stage == "reading":
                pending = asyncio.create_task(anext(result.body))
        if pending is not None:
            await asyncio.wait_for(waiting.wait(), 2)
        if action == "shutdown":
            await asyncio.wait_for(gateway.shutdown(grace_seconds=0.01), 2)
        else:
            await asyncio.wait_for(gateway.close(session.session_id), 2)
        assert events == ["closed", "release"]
        if pending is not None:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(pending, 2)
        else:
            assert result.body.interrupted
            assert [item async for item in result.body] == []
        assert lifecycle.leases[session.launch_id] == 0
        assert not gateway._sessions
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_runtime_grace_allows_a_finite_stream_to_drain_before_child_exit(tmp_path):
    reading, finish = asyncio.Event(), asyncio.Event()
    events = []

    class Lifecycle(_Lifecycle):
        async def release(self, launch_id):
            events.append("release")
            await super().release(launch_id)

        async def stop(self, launch_id, reason):
            events.append("stop")
            return await super().stop(launch_id, reason)

        async def shutdown(self):
            return ()

        def active_launch_ids(self):
            return ()

    class Finite(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"first"
            reading.set()
            await finish.wait()
            yield b"last"

        async def aclose(self):
            events.append("closed")

    async def collect(stream):
        async for chunk in stream:
            events.append(chunk)

    lifecycle = Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Finite()), lifecycle)
    session = await gateway.open(_open_request())
    result = await gateway.proxy(session, request())
    runtime = SimpleNamespace(gateway=gateway, lifecycle=lifecycle, _closed=False)
    reader = asyncio.create_task(collect(result.body))
    await asyncio.wait_for(reading.wait(), 2)
    closing = asyncio.create_task(DefaultAppEngineRuntime.close(runtime, grace_seconds=1.0))
    try:
        await asyncio.sleep(0)
        assert gateway._shutdown
        assert events == [b"first"]
    finally:
        finish.set()
        _, report = await asyncio.wait_for(asyncio.gather(reader, closing), 2)
    assert events == [b"first", b"last", "closed", "release", "stop"]
    assert report.stopped_launch_ids == (session.launch_id,)
    assert report.incomplete_launch_ids == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["drain", "cleanup"])
async def test_cancelled_shutdown_finishes_owned_cleanup_before_propagating(tmp_path, stage):
    entered, finish = asyncio.Event(), asyncio.Event()
    events = []

    class Open(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            entered.set()
            await finish.wait()
            events.append("closed")

    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Open()), lifecycle)
    session = await gateway.open(_open_request())
    await gateway.proxy(session, request())
    closing = asyncio.create_task(gateway.shutdown(grace_seconds=2 if stage == "drain" else 0))
    if stage == "cleanup":
        await asyncio.wait_for(entered.wait(), 2)
    else:
        await asyncio.sleep(0)
        assert gateway._shutdown
    closing.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 2)
    assert events == ["closed"]
    assert lifecycle.release_calls == [session.launch_id]
    assert len(lifecycle.stop_calls) == 1
    assert not gateway._sessions and gateway._client.is_closed


@pytest.mark.asyncio
async def test_close_failure_is_reported_after_remaining_work_is_reclaimed(tmp_path):
    events = []

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            events.append("attempted")
            if len(events) == 1:
                raise httpx.ReadError("lost backend")

    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Broken()), lifecycle)
    for _ in range(2):
        session = await gateway.open(_open_request())
        await gateway.proxy(session, request())
    with pytest.raises(httpx.ReadError):
        await gateway.shutdown()
    assert len(events) == 2
    assert lifecycle.release_calls == [session.launch_id] * 2
    assert len(lifecycle.stop_calls) == 1
    assert not gateway._sessions and gateway._client.is_closed


@pytest.mark.asyncio
async def test_cancellation_during_automatic_end_of_body_close_waits_for_provider(tmp_path):
    closing, finish = asyncio.Event(), asyncio.Event()
    events = []

    class Finite(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"complete"

        async def aclose(self):
            closing.set()
            await finish.wait()
            events.append("closed")

    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Finite()), lifecycle)
    session = await gateway.open(_open_request())
    try:
        result = await gateway.proxy(session, request())
        assert await anext(result.body) == b"complete"
        pending = asyncio.create_task(anext(result.body))
        await asyncio.wait_for(closing.wait(), 2)
        pending.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 2)
        assert events == ["closed"]
        assert result.body.interrupted
        assert not lifecycle.release_calls
    finally:
        finish.set()
        await gateway.shutdown()


@pytest.mark.asyncio
async def test_stalled_close_reports_timeout_and_still_releases_lease(tmp_path, monkeypatch):
    from app_engine import gateway as implementation

    stopped = asyncio.Event()

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"pending"

        async def aclose(self):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    monkeypatch.setattr(implementation, "PROXY_CLOSE_TIMEOUT", 0.01)
    lifecycle = _Lifecycle()
    gateway = gateway_for(tmp_path, lambda req: httpx.Response(200, stream=Stalled()), lifecycle)
    session = await gateway.open(_open_request())
    await gateway.proxy(session, request())
    with pytest.raises(asyncio.TimeoutError):
        await gateway.shutdown()
    assert stopped.is_set()
    assert lifecycle.release_calls == [session.launch_id]
    assert not gateway._sessions and gateway._client.is_closed
