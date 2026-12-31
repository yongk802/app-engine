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


async def test_blocked_file_leaves_room_for_an_independent_checked_transfer(source, monkeypatch):
    other = source.with_suffix(".other")
    other.write_bytes(b"b" * (2 * CHUNK + 11))
    entered, unblock = threading.Event(), threading.Event()
    hold = workers._checked_pull
    calls = []

    def slow(path, info, offset):
        calls.append((path.name, offset))
        if path == source and offset == 0:
            entered.set()
            assert unblock.wait(5)
        return hold(path, info, offset)

    monkeypatch.setattr(workers, "_checked_pull", slow)
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            task = asyncio.create_task(events(provider.response(source)))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                output = await asyncio.wait_for(events(provider.response(other)), 2)
                assert output == await events(FileResponse(other))
                assert not task.done() and provider.counts()["shared_active"] == 1
                assert 1 <= len(provider._pulls.tasks) <= 2
            finally:
                unblock.set()
            assert await asyncio.wait_for(task, 2) == await events(FileResponse(source))
            assert len(calls) == len(set(calls)) == 6
        await provider.drain()
        assert not provider._pulls.tasks and provider._pulls.jobs.unfinished_tasks == 0
        assert provider._pulls.jobs.empty() and provider.counts()["shared_completed"] == 2


async def test_cancelled_queued_pull_is_not_dispatched_or_retired_early(source, monkeypatch):
    entered = [threading.Event(), threading.Event()]
    unblock = threading.Event()
    hold = workers._checked_pull
    calls = []

    def slow(path, info, offset):
        if offset == 0:
            index = len(calls)
            calls.append(path)
            entered[index].set()
            assert unblock.wait(5)
        return hold(path, info, offset)

    monkeypatch.setattr(workers, "_checked_pull", slow)
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            tasks = []
            try:
                for started in entered:
                    tasks.append(asyncio.create_task(events(provider.response(source))))
                    assert await asyncio.to_thread(started.wait, 2)
                async with provider.acquire(source, source.stat()) as queued:
                    waiting = asyncio.create_task(queued.read(CHUNK))
                    await asyncio.sleep(0)
                    assert provider._pulls.jobs.qsize() == 1 and len(provider._pulls.tasks) == 2
                    waiting.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiting
                assert provider.counts()["shared_active"] == 3 and len(calls) == 2
            finally:
                unblock.set()
            await asyncio.wait_for(asyncio.gather(*tasks), 3)
        await provider.drain()
        assert len(calls) == 2 and provider.counts()["shared_active"] == 0
        assert provider.counts()["shared_failed"] == 1 and provider.counts()["shared_completed"] == 2


async def test_pool_failure_wakes_readers_and_does_not_keep_a_slot(source, monkeypatch):
    async def refuse(*_):
        raise RuntimeError("shared pool refused work")

    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            with monkeypatch.context() as patch:
                patch.setattr(workers.anyio.to_thread, "run_sync", refuse)
                async with provider.acquire(source, source.stat()) as reader:
                    with pytest.raises(OSError, match="unavailable"):
                        await asyncio.wait_for(reader.read(CHUNK), 1)
            assert provider.counts()["shared_failed"] == 1 and provider.counts()["shared_active"] == 0
            assert await events(provider.response(source)) == await events(FileResponse(source))
        await provider.drain()


async def test_queue_preserves_distinct_bodies_and_uses_bounded_bursts(source, monkeypatch):
    paths = []
    for i in range(1, 25):
        path = source.with_suffix("." + str(i))
        path.write_bytes(bytes([i]) * (6 * CHUNK + i))
        paths.append(path)
    calls = []
    original = workers._checked_pull

    def record(path, expected, offset):
        calls.append((path.name, offset))
        return original(path, expected, offset)

    monkeypatch.setattr(workers, "_checked_pull", record)
    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            results = await asyncio.gather(*(events(provider.response(path)) for path in paths))
            for path, result in zip(paths, results, strict=True):
                assert result == await events(FileResponse(path))
            assert len(calls) == len(set(calls)) == 7 * len(paths)
            assert provider.counts()["shared_completed"] == len(paths)
            assert provider._pulls.jobs.maxsize == 56
        await provider.drain()
        assert not provider._pulls.tasks and provider._pulls.jobs.unfinished_tasks == 0
        assert provider._pulls.watch is None


async def test_ticket_can_cancel_without_releasing_a_running_descriptor(source, monkeypatch):
    entered, resume = threading.Event(), threading.Event()

    def held(fd, count, offset):
        entered.set()
        assert resume.wait(4)
        raise OSError("failed after consumer left")

    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": held})))
    with workers.FileWorkers() as provider:
        try:
            async with saturated(provider, source):
                async with provider.acquire(source, source.stat()) as reader:
                    call = asyncio.create_task(reader.read(CHUNK))
                    assert await asyncio.to_thread(entered.wait, 2)
                    settled = reader.pending
                    call.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await call
                    assert not settled.done() and not settled.cancelled()
                assert provider.counts()["shared_active"] == 1
        finally:
            resume.set()
        await asyncio.wait_for(provider.drain(), 2)
        assert settled.done() and settled.result() is None
        assert provider.counts()["shared_active"] == 0 and provider.counts()["shared_failed"] == 1
        assert provider._pulls.jobs.unfinished_tasks == 0


async def test_shared_handle_pinned_once_and_closed_before_final_body(source, monkeypatch):
    opened, closed = [], []
    original = workers._open_checked
    from contextlib import contextmanager

    @contextmanager
    def tracked(path, expected):
        with original(path, expected) as fd:
            opened.append(fd)
            yield fd
        closed.append(fd)

    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            monkeypatch.setattr(workers, "_open_checked", tracked)
            async with provider.acquire(source, source.stat()) as reader:
                assert await reader.read(CHUNK) == b"q" * CHUNK
                assert opened == [reader.selected.fd] and not closed
                assert await reader.read(CHUNK) == b"w" * CHUNK
                assert opened == [reader.selected.fd] and not closed
                assert await reader.read(CHUNK) == b"tail"
                assert reader.selected.fd is None and opened == closed and len(opened) == 1
        await provider.drain()


async def test_no_parent_link_even_to_same_open_file_on_later_read(tmp_path):
    folder = tmp_path / "files"
    folder.mkdir()
    path = folder / "test.bin"
    path.write_bytes(b"x" * (2 * CHUNK))
    with workers.FileWorkers() as provider:
        async with saturated(provider, path):
            async with provider.acquire(path, path.stat()) as reader:
                assert await reader.read(CHUNK) == b"x" * CHUNK
                original = folder.rename(tmp_path / "old")
                folder.symlink_to(original, target_is_directory=True)
                with pytest.raises(OSError, match="directory changed"):
                    await reader.read(CHUNK)
                assert reader.selected.fd is None
        await provider.drain()
        assert provider.counts()["shared_failed"] == 1


async def test_cancelled_second_pull_owns_handle_until_close(source, monkeypatch):
    started, allow, closed = threading.Event(), threading.Event(), threading.Event()
    original = workers._SelectedFile.close

    def observe(self):
        original(self)
        closed.set()

    def blocked(fd, n, offset):
        if offset:
            started.set()
            assert allow.wait(4)
        return os.pread(fd, n, offset)

    monkeypatch.setattr(workers._SelectedFile, "close", observe)
    monkeypatch.setattr(workers, "os", SimpleNamespace(**(vars(os) | {"pread": blocked})))
    with workers.FileWorkers() as provider:
        try:
            async with saturated(provider, source):
                async with provider.acquire(source, source.stat()) as reader:
                    assert len(await reader.read(CHUNK)) == CHUNK
                    task = asyncio.create_task(reader.read(CHUNK))
                    assert await asyncio.to_thread(started.wait, 2)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                assert not closed.is_set() and reader.selected.fd is not None
            drain = asyncio.create_task(provider.drain())
            await asyncio.sleep(0)
            assert not drain.done() and provider.counts()["shared_active"] == 1
        finally:
            allow.set()
        await asyncio.wait_for(drain, 2)
        assert closed.is_set() and reader.selected.fd is None
        assert provider.counts()["shared_failed"] == 1 and provider.counts()["shared_active"] == 0


async def test_cancel_between_chunks_keeps_ownership_through_async_close(source, monkeypatch):
    closing, allow = threading.Event(), threading.Event()
    original = workers._SelectedFile.close

    def blocked(self):
        closing.set()
        assert allow.wait(4)
        original(self)

    monkeypatch.setattr(workers._SelectedFile, "close", blocked)
    with workers.FileWorkers() as provider:
        try:
            async with saturated(provider, source):
                async def abandon():
                    async with provider.acquire(source, source.stat()) as reader:
                        await reader.read(CHUNK)
                task = asyncio.create_task(abandon())
                assert await asyncio.to_thread(closing.wait, 2)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert provider.counts()["shared_active"] == 1
        finally:
            allow.set()
        await asyncio.wait_for(provider.drain(), 2)
        assert provider.counts()["shared_active"] == 0 and provider.counts()["shared_failed"] == 1


async def test_refused_cleanup_still_closes_handle(source, monkeypatch):
    async def refuse(*_):
        raise RuntimeError("pool unavailable")

    with workers.FileWorkers() as provider:
        async with saturated(provider, source):
            with monkeypatch.context() as patch, pytest.raises(OSError, match="unavailable"):
                async with provider.acquire(source, source.stat()) as reader:
                    assert len(await reader.read(CHUNK)) == CHUNK
                    await provider._pulls.drain()
                    patch.setattr(workers.anyio.to_thread, "run_sync", refuse)
            assert reader.selected.fd is None and provider.counts()["shared_failed"] == 1
        await provider.drain()


async def test_healthy_queue_dispatches_one_burst_and_cancels_timer(source):
    pulls = workers._SharedPulls()
    readers = [workers._OverflowReader(source, source.stat(), pulls) for _ in range(4)]
    tickets = []
    for reader in readers:
        tickets.extend(pulls.submit(reader))
        assert len(pulls.tasks) == 1 and pulls.watch is not None
    await asyncio.gather(*tickets)
    for reader in readers:
        assert reader.selected.fd is not None
        tickets.extend(pulls.submit(reader, close=True))
        assert len(pulls.tasks) <= 2
    await asyncio.gather(*tickets)
    await pulls.drain()
    assert all(r.selected.fd is None for r in readers) and pulls.jobs.unfinished_tasks == 0
    assert not pulls.tasks and pulls.watch is None


async def test_no_bypass_until_pressure_recedes_and_original_capacity_is_available(source):
    with workers.FileWorkers() as provider:
        async with AsyncExitStack() as other:
            async with saturated(provider, source):
                for _ in range(8):
                    await other.enter_async_context(provider.acquire(source, source.stat()))
            assert not provider._active and len(provider._overflow) == 8
            async with provider.acquire(source, source.stat()) as reader:
                assert isinstance(reader, workers._OverflowReader)
                assert await reader.read(CHUNK) == b"q" * CHUNK
            for _ in range(48):
                await other.enter_async_context(provider.acquire(source, source.stat()))
            assert not provider._active and len(provider._overflow) == 56
            for _ in range(8):
                reserve = await other.enter_async_context(provider.acquire(source, source.stat()))
                assert isinstance(reserve, workers._Reader)
            with pytest.raises(RuntimeError, match="capacity"):
                await other.enter_async_context(provider.acquire(source, source.stat()))
            assert len(provider._active) + len(provider._overflow) == 64
        async with provider.acquire(source, source.stat()) as reader:
            assert isinstance(reader, workers._Reader)
        await provider.drain()


async def test_both_pool_slots_stalled_use_dedicated_reserve(source, monkeypatch):
    hold = workers._checked_pull
    entered = [threading.Event(), threading.Event()]
    unblock = threading.Event()
    calls = []

    def stopped(path, selected, offset):
        calls.append(offset)
        entered[len(calls) - 1].set()
        assert unblock.wait(5)
        return hold(path, selected, offset)

    monkeypatch.setattr(workers, "_checked_pull", stopped)
    with workers.FileWorkers() as provider:
        async with AsyncExitStack() as other:
            async with saturated(provider, source):
                queued = [await other.enter_async_context(provider.acquire(source, source.stat())) for _ in range(8)]
            tasks = []
            try:
                for i in range(2):
                    tasks.append(asyncio.create_task(queued[i].read(CHUNK)))
                    assert await asyncio.to_thread(entered[i].wait, 2)
                await asyncio.sleep(0.02)
                assert provider._pulls.stalled()
                async with provider.acquire(source, source.stat()) as reader:
                    assert isinstance(reader, workers._Reader)
                    assert await asyncio.wait_for(reader.read(CHUNK), 1) == b"q" * CHUNK
            finally:
                unblock.set()
            assert await asyncio.gather(*tasks) == [b"q" * CHUNK] * 2
        await provider.drain()
        assert not provider._pulls.stalled()
        assert provider.counts()["shared_active"] == 0
