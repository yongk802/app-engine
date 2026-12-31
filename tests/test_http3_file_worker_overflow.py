"""The private static lab must keep its file checks when dedicated slots fill."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.metadata import version
import os
import threading
from types import SimpleNamespace

import pytest
from starlette.responses import FileResponse

from app_engine import http3_file_worker as workers

CHUNK = workers.CHUNK
SCOPE = {"type": "http", "method": "GET", "asgi": {"spec_version": "2.3"}, "headers": []}
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(
    os.name != "posix" or version("starlette") != "1.10.0", reason="private delivery lab only")]


async def pending():
    await asyncio.Future()


async def events(response):
    output = []
    async def send(event):
        output.append(event)
    await response(SCOPE, pending, send)
    return output


@asynccontextmanager
async def saturated(provider, path):
    async with AsyncExitStack() as stack:
        for _ in range(8):
            reader = await stack.enter_async_context(provider.acquire(path, path.stat()))
            assert len(await reader.read(CHUNK)) == CHUNK
        assert provider.counts()["active"] == provider.counts()["peak"] == 8
        yield


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "checked.bin"
    path.write_bytes(b"q" * CHUNK + b"w" * CHUNK + b"tail")
    return path


@pytest.mark.parametrize("size", [CHUNK, CHUNK + 3, 3 * CHUNK, 16 << 20])
async def test_bytes_headers_and_accounting(source, size):
    source.write_bytes(bytes(range(251)) * (size // 251) + bytes(range(size % 251)))
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            assert await events(provider.response(source)) == await events(FileResponse(source))
            state = provider.counts()
            assert state["shared_active"] == state["shared_failed"] == state["shared_refused"] == 0
            assert state["shared_peak"] == state["shared_completed"] == state["fallback"] == 1
            assert state["admitted"] == state["active"] == 8
        await provider.drain()


@pytest.mark.parametrize("after", [0, 1, 2])
@pytest.mark.parametrize("change", ["replace", "link", "truncate", "append", "pipe", "remove"])
async def test_file_must_still_match_at_every_pull(source, after, change):
    bodies = []

    async def send(event):
        if event["type"] == "http.response.body":
            bodies.append(event["body"])
        if len(bodies) != after:
            return
        if change in ("append", "truncate"):
            with source.open("ab") as output:
                if change == "append":
                    output.write(b"more")
                else:
                    output.truncate(11)
            return
        original = source.rename(source.with_suffix(".original"))
        if change == "link":
            source.symlink_to(original)
        elif change == "pipe":
            os.mkfifo(source)
        elif change == "replace":
            source.write_bytes(b"z" * original.stat().st_size)

    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            with pytest.raises(OSError):
                await asyncio.wait_for(provider.response(source)(SCOPE, pending, send), 3)
            assert bodies == [b"q" * CHUNK, b"w" * CHUNK][:after]
            state = provider.counts()
            assert state["shared_active"] == state["shared_completed"] == 0
            assert state["fallback"] == state["shared_failed"] == 1
        await provider.drain()


async def test_check_also_runs_after_read(source, monkeypatch):
    def changed(fd, count, offset):
        data = os.pread(fd, count, offset)
        with source.open("ab") as output:
            output.write(b"late")
        return data

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": changed})))
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            async with provider.acquire(source, source.stat()) as reader:
                with pytest.raises(OSError, match="during overflow"):
                    await reader.read(CHUNK)
            assert provider.counts()["shared_failed"] == 1
        await provider.drain()


async def test_no_read_ahead_or_false_completion_on_send_error(source, monkeypatch):
    source.write_bytes(b"a" * (2 * CHUNK))
    seen = []

    def record(fd, count, offset):
        seen.append((count, offset))
        return os.pread(fd, count, offset)

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": record})))

    async def send(event):
        if event["type"] == "http.response.body":
            if len(seen) == 1:
                await asyncio.sleep(0.02)
                assert seen == [(CHUNK, 0)]
            else:
                raise ConnectionError("disconnected")

    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            with pytest.raises(ConnectionError):
                await provider.response(source)(SCOPE, pending, send)
            assert seen == [(CHUNK, 0), (CHUNK, CHUNK)]
            assert provider.counts()["shared_failed"] == 1
            assert provider.counts()["shared_completed"] == 0
        await provider.drain()


async def test_detached_read_is_owned_and_joined_even_after_cancellation(source, monkeypatch):
    entered, unblock, done = threading.Event(), threading.Event(), threading.Event()

    def held(fd, count, offset):
        entered.set()
        assert unblock.wait(4)
        try:
            return os.pread(fd, count, offset)
        finally:
            done.set()

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": held})))
    with workers.FileWorkers() as provider:
        try:
            async with saturated(provider, source):
                task = asyncio.create_task(events(provider.response(source)))
                assert await asyncio.to_thread(entered.wait, 2)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert provider.counts()["shared_active"] == 1
            drain = asyncio.create_task(provider.drain())
            await asyncio.sleep(0)
            assert not done.is_set() and not drain.done()
        finally:
            unblock.set()
        await asyncio.wait_for(drain, 3)
        assert done.is_set() and provider.counts()["shared_active"] == 0
        assert provider.counts()["shared_failed"] == 1
        await provider.drain()


async def test_total_file_work_stays_bounded_and_reclaims_slots(source):
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            async with AsyncExitStack() as stack:
                for _ in range(56):
                    await stack.enter_async_context(provider.acquire(source, source.stat()))
                with pytest.raises(RuntimeError, match="capacity"):
                    await stack.enter_async_context(provider.acquire(source, source.stat()))
                state = provider.counts()
                assert state["active"] + state["shared_active"] == 64 and state["shared_refused"] == 1
            assert provider.counts()["shared_active"] == 0
            assert await events(provider.response(source)) == await events(FileResponse(source))
            assert provider.counts()["shared_completed"] == 1
        await provider.drain()

async def test_no_second_pull_or_shutdown_claim_during_live_transfer(source, monkeypatch):
    entered, unblock = threading.Event(), threading.Event()

    def hold(fd, size, offset):
        entered.set()
        assert unblock.wait(4)
        return os.pread(fd, size, offset)

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": hold})))
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            async with provider.acquire(source, source.stat()) as reader:
                with pytest.raises(RuntimeError, match="invalid"):
                    await reader.read(CHUNK + 1)
                read = asyncio.create_task(reader.read(CHUNK))
                try:
                    assert await asyncio.to_thread(entered.wait, 2)
                    with pytest.raises(RuntimeError, match="invalid"):
                        await reader.read(CHUNK)
                    assert provider.counts()["shared_active"] == 1
                finally:
                    unblock.set()
                assert await asyncio.wait_for(read, 2) == b"q" * CHUNK
                with pytest.raises(RuntimeError, match="still owned"):
                    await provider.drain()
                with pytest.raises(RuntimeError, match="invalid"):
                    await reader.read(CHUNK)
        await provider.drain()
        assert provider.counts()["shared_failed"] == 1 and provider.counts()["shared_active"] == 0


@pytest.mark.parametrize("after", [0, CHUNK, 2 * CHUNK])
async def test_each_short_read_aborts_in_place(source, after, monkeypatch):
    def short(fd, size, offset):
        data = os.pread(fd, size, offset)
        return data[:-1] if offset == after else data

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": short})))
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            with pytest.raises(OSError, match="during overflow"):
                await events(provider.response(source))
            assert provider.counts()["shared_failed"] == 1
            assert provider.counts()["shared_active"] == 0
        await provider.drain()
