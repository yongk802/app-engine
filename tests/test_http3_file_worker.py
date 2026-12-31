"""Cancellation, pressure and file identity for the opt-in static worker."""
import asyncio
from contextlib import AsyncExitStack
from importlib.metadata import version
import os
from types import SimpleNamespace
import threading

import pytest
from starlette.responses import FileResponse

from app_engine import http3_file_worker as workers
from app_engine.http3_lab_settings import resolve_http3_lab

CHUNK = 65536
SCOPE = {"type": "http", "method": "GET", "asgi": {"spec_version": "2.3"}, "headers": []}


def test_only_strict_standalone_lab_can_select_reader():
    def resolve(**changes):
        base = dict(APP_ENGINE_TRANSPORT_PROFILE="go-lab", APP_ENGINE_HTTP3_TLS_PROFILE="hybrid-required",
                    APP_ENGINE_HTTP3_EDGE_BINARY="edge", APP_ENGINE_HTTP3_CERT_FILE="cert", APP_ENGINE_HTTP3_KEY_FILE="key")
        return resolve_http3_lab(base | changes, listen_host="127.0.0.1", asgi_mode="0",
                                 public_origin=False, mcp_proxy=False, trust_proxy=False)
    assert "file_worker" not in resolve(APP_ENGINE_HTTP3_STATIC_LAB="1")
    enabled = dict(APP_ENGINE_HTTP3_STATIC_LAB="1", APP_ENGINE_HTTP3_STATIC_WORKER="1")
    assert resolve(**enabled)["file_worker"] is True
    for bad in [dict(APP_ENGINE_HTTP3_STATIC_LAB="0"), dict(APP_ENGINE_HTTP3_STATIC_WORKER="yes"),
                dict(APP_ENGINE_HTTP3_TLS_PROFILE="compatibility"), dict(APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT="9433"),
                dict(APP_ENGINE_TRANSPORT_PROFILE="conventional")]:
        with pytest.raises(SystemExit):
            resolve(**(enabled | bad))


@pytest.fixture
def files():
    if os.name != "posix" or version("starlette") != "1.10.0":
        pytest.skip("registered private file lab platform only")
    with workers.FileWorkers() as provider:
        yield provider
        assert provider.counts()["active"] == 0
    assert not any(t.name.startswith("lab-file_") for t in threading.enumerate())


@pytest.fixture
def path(tmp_path):
    result = tmp_path / "demo.bin"
    result.write_bytes(b"a" * CHUNK + b"b" * CHUNK + b"done")
    return result


async def pending():
    await asyncio.Future()


async def collect(response, scope=SCOPE):
    events = []
    async def send(event):
        events.append(event)
    await response(scope, pending, send)
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, CHUNK - 1, CHUNK, 2 * CHUNK + 4, 16 << 20])
async def test_same_status_headers_chunks_and_cleanup(files, path, size):
    path.write_bytes(b"q" * size)
    events = await collect(files.response(path))
    assert events == await collect(FileResponse(path))
    assert files.counts()["admitted"] == files.counts()["completed"] == int(size >= CHUNK)
    assert files.counts()["active"] == files.counts()["failed"] == 0


@pytest.mark.asyncio
async def test_no_extra_reads_under_client_backpressure_or_disconnect(files, path, monkeypatch):
    original = os.read
    calls = []
    first = asyncio.Event()
    disconnected = asyncio.Event()
    def read(fd, size):
        if size == CHUNK:
            calls.append(threading.get_ident())
        return original(fd, size)

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"read": read})))

    async def send(event):
        if event["type"] == "http.response.body":
            first.set()
            await asyncio.Future()

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    serving = asyncio.create_task(files.response(path)(SCOPE, receive, send))
    try:
        await asyncio.wait_for(first.wait(), 3)
        await asyncio.sleep(.01)
        assert len(calls) == 1 and calls[0] != threading.get_ident()
    finally:
        disconnected.set()
        await asyncio.wait_for(serving, 3)
    assert len(calls) == 1 and files.counts()["failed"] == 1


@pytest.mark.asyncio
async def test_cap_precedes_submission_and_ordinary_response_still_works(files, path):
    async with AsyncExitStack() as stack:
        for _ in range(8):
            owned = await stack.enter_async_context(files.acquire(path, path.stat()))
            assert await owned.read(CHUNK) == b"a" * CHUNK
        assert files.counts()["active"] == files.counts()["peak"] == 8
        assert await collect(files.response(path)) == await collect(FileResponse(path))
        assert files.counts()["fallback"] == 1 and files.counts()["admitted"] == 8
    assert files.counts()["active"] == 0
    await collect(files.response(path))
    assert files.counts()["admitted"] == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["file", "link", "pipe", "shrink", "grow"])
async def test_replaced_or_resized_file_never_sends_payload(files, path, change):
    events = []
    async def send(event):
        events.append(event)
        if event["type"] == "http.response.start":
            if change in ("shrink", "grow"):
                path.write_bytes(b"z" * (20 if change == "shrink" else 3 * CHUNK))
                return
            renamed = path.rename(path.with_suffix(".held"))
            if change == "file":
                path.write_bytes(b"n" * renamed.stat().st_size)
            elif change == "link":
                path.symlink_to(renamed)
            else:
                os.mkfifo(path)

    with pytest.raises(OSError):
        await asyncio.wait_for(files.response(path)(SCOPE, pending, send), 3)
    assert len(events) == 1 and files.counts()["failed"] == 1


@pytest.mark.asyncio
async def test_cancel_mid_read_keeps_lease_until_worker_returns(files, path, monkeypatch):
    original = os.read
    entered, release = threading.Event(), threading.Event()
    def held(fd, n):
        entered.set()
        assert release.wait(5)
        return original(fd, n)

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"read": held})))

    async def work():
        async with files.acquire(path, path.stat()) as reader:
            return await reader.read(CHUNK)

    task = asyncio.create_task(work())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(.01)
        assert not task.done() and files.counts()["active"] == 1
        task.cancel()
        await asyncio.sleep(.01)
        assert files.counts()["active"] == 1
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if not files.counts()["active"]:
            break
        await asyncio.sleep(.002)
    assert files.counts()["failed"] == 1 and files.counts()["active"] == 0


@pytest.mark.asyncio
async def test_exact_length_needs_no_worker_after_declared_bytes(files, path, monkeypatch):
    path.write_bytes(b"a" * (2 * CHUNK))
    reads = []
    original = os.read

    def checked(fd, n):
        reads.append(n)
        return original(fd, n)

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"read": checked})))
    events = await collect(files.response(path))
    assert [len(e["body"]) for e in events[1:]] == [CHUNK, CHUNK, 0]
    assert not events[-1].get("more_body")
    assert reads == [CHUNK, CHUNK]
    assert files.counts()["completed"] == 1


@pytest.mark.asyncio
async def test_changed_descriptor_cannot_finish_with_the_expected_length(files, path):
    path.write_bytes(b"q" * (2 * CHUNK))
    bodies = []

    async def send(event):
        if event["type"] != "http.response.body":
            return
        bodies.append(event["body"])
        if len(bodies) == 1:
            with path.open("ab") as output:
                output.write(b"extra")

    with pytest.raises(OSError):
        await files.response(path)(SCOPE, pending, send)
    assert bodies == [b"q" * CHUNK]
    assert files.counts()["completed"] == 0 and files.counts()["failed"] == 1


@pytest.mark.asyncio
async def test_aborted_final_write_is_not_a_complete_transfer(files, path):
    path.write_bytes(b"x" * CHUNK)
    async def reject(event):
        if event["type"] == "http.response.body":
            raise ConnectionError("disconnected at client")

    with pytest.raises(ConnectionError):
        await files.response(path)(SCOPE, pending, reject)
    counts = files.counts()
    assert counts["failed"] == counts["failed_before_eof"] == 1
    assert counts["completed"] == counts["active"] == 0


@pytest.mark.asyncio
async def test_shutdown_drains_twice_cancelled_read_before_loop_close(files, path, monkeypatch):
    entered, unblock = threading.Event(), threading.Event()
    def held(fd, n):
        entered.set()
        assert unblock.wait(4)
        return os.read(fd, n)
    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"read": held})))

    async def serve():
        async with files.acquire(path, path.stat()) as reader:
            await reader.read(CHUNK)

    task = asyncio.create_task(serve())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert files.counts()["active"] == 1
        draining = asyncio.create_task(files.drain())
        await asyncio.sleep(0)
        assert not draining.done()
        with pytest.raises(RuntimeError, match="stopped"):
            async with files.acquire(path, path.stat()):
                pytest.fail("new admission during shutdown")
    finally:
        unblock.set()
    await asyncio.wait_for(draining, 2)
    assert files.counts()["active"] == 0 and files.counts()["failed"] == 1
    await files.drain()


@pytest.mark.asyncio
async def test_drain_cannot_claim_clean_shutdown_while_response_is_still_owned(files, path):
    async with files.acquire(path, path.stat()) as reader:
        assert await reader.read(CHUNK)
        with pytest.raises(RuntimeError, match="still owned"):
            await files.drain()
    assert files.counts()["failed"] == 1
    await files.drain()
