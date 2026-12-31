"""Opt-in private lab file scheduling. The normal file route owns authorization."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager
from importlib.metadata import version
import json
import os
from pathlib import Path
import queue
import stat
import threading

import anyio
from starlette.responses import FileResponse

CHUNK = 64 << 10
LIMIT = 8


def _identity(info: os.stat_result):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _open_checked(path: Path, expected: os.stat_result):
    # The app route already restricted this to a direct file. Refuse a
    # changed directory, symlink, special file or changed file at open.
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    parent = os.open(path.parent, flags | os.O_DIRECTORY)
    try:
        fd = os.open(path.name, flags, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        actual = os.fstat(fd)
        if not stat.S_ISREG(actual.st_mode) or _identity(actual) != _identity(expected):
            raise OSError("static file changed before delivery")
        yield fd
    finally:
        os.close(fd)


class _Reader:
    """One acknowledged pull at a time. Only this worker owns the descriptor."""

    def __init__(self, pool, path, expected):
        self.loop = asyncio.get_running_loop()
        self.expected = expected
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.pending: asyncio.Future | None = None
        self.finished = False
        self.returned = 0
        self.worker = self.loop.run_in_executor(pool, self._serve, path)
        self.worker.add_done_callback(self._finished)

    def _finished(self, worker):
        # A failure opening or reading the file must also wake an outstanding read.
        if self.pending is not None and not self.pending.done():
            if worker.cancelled():
                self.pending.cancel()
            else:
                self.pending.set_exception(worker.exception() or OSError("file reader stopped"))

    @staticmethod
    def _deliver(ticket, data):
        if not ticket.done():
            ticket.set_result(data)

    def _serve(self, path):
        with _open_checked(path, self.expected) as fd:
            remaining = self.expected.st_size
            while True:
                self.wake.wait()
                self.wake.clear()
                with self.lock:
                    if self.stopped.is_set():
                        return
                    ticket = self.pending
                if ticket is None:
                    continue
                data = os.read(fd, CHUNK)
                if len(data) != min(CHUNK, remaining):
                    raise OSError("static file length changed during delivery")
                remaining -= len(data)
                if remaining == 0 and _identity(os.fstat(fd)) != _identity(self.expected):
                    raise OSError("static file changed during delivery")
                self.loop.call_soon_threadsafe(self._deliver, ticket, data)
                del ticket, data

    async def read(self, size):
        if self.worker.done():
            await asyncio.shield(self.worker)
            raise OSError("file reader already stopped")
        with self.lock:
            if size != CHUNK or self.pending is not None or self.stopped.is_set() or self.finished:
                raise RuntimeError("invalid static file read")
            # FileResponse pulls again after a full-sized final write. The
            # descriptor was checked at the size boundary before that write.
            # Keep the ASGI terminator but avoid a post-delivery thread wait.
            if self.returned == self.expected.st_size:
                self.finished = True
                return b""
            ticket = self.loop.create_future()
            self.pending = ticket
        self.wake.set()
        try:
            data = await ticket
            self.returned += len(data)
            self.finished = len(data) < CHUNK
            return data
        finally:
            with self.lock:
                self.pending = None

    def stop(self):
        self.stopped.set()
        self.wake.set()


# Reserve the remaining exchange slots for ordinary thread-pool reads.
# A detached operation continues to count until its file is closed.
OVERFLOW_LIMIT = 64 - LIMIT


class _SelectedFile:
    """One read-only descriptor, pinned to a single active response."""

    def __init__(self, expected):
        self.expected = expected
        self.fd = None
        self._files = ExitStack()

    def descriptor(self, path):
        if self.fd is None:
            self.fd = self._files.enter_context(_open_checked(path, self.expected))
        else:
            # Recheck the directory and path without following either final
            # link. No later name lookup ever supplies a different descriptor.
            if not stat.S_ISDIR(os.lstat(path.parent).st_mode):
                raise OSError("static file directory changed")
            current = os.lstat(path)
            if not stat.S_ISREG(current.st_mode) or _identity(current) != _identity(self.expected):
                raise OSError("static file changed before overflow read")
        return self.fd

    def close(self):
        self.fd = None
        self._files.close()


def _checked_pull(path, selected, offset):
    expected = selected.expected
    try:
        fd = selected.descriptor(path)
        data = os.pread(fd, CHUNK, offset)
        if (len(data) != min(CHUNK, expected.st_size - offset)
                or _identity(os.fstat(fd)) != _identity(expected)):
            raise OSError("static file changed during overflow delivery")
    except BaseException:
        selected.close()
        raise
    if offset + len(data) == expected.st_size:
        selected.close()
    return data


class _SharedPulls:
    """Run a bounded burst of already requested reads in the ordinary AnyIO pool."""

    def __init__(self):
        self.jobs = queue.Queue(maxsize=OVERFLOW_LIMIT)
        self.tasks: set[asyncio.Task] = set()
        self.last_progress = 0.0
        self.watch: asyncio.TimerHandle | None = None

    def stalled(self):
        return len(self.tasks) == 2 and asyncio.get_running_loop().time() - self.last_progress >= 0.005

    def submit(self, reader, *, close=False):
        loop = asyncio.get_running_loop()
        # Only this ticket is awaited by (and cancellable by) the HTTP task.
        # A separate completion future is owned by the file operation.
        ticket, settled = loop.create_future(), loop.create_future()
        self.jobs.put_nowait((reader, None if close else reader.returned, ticket, settled))
        if not self.tasks:
            self.last_progress = loop.time()
            self._start(loop)
        if self.watch is None:
            self.watch = loop.call_later(0.005, self._check_progress, loop)
        return ticket, settled

    def _check_progress(self, loop):
        self.watch = None
        # Avoid competing pool workers on a healthy FIFO. With stalled
        # storage start another worker on independent tickets only.
        if self.tasks and not self.jobs.empty():
            if len(self.tasks) == 1 and loop.time() - self.last_progress >= 0.005:
                self._start(loop)
            self.watch = loop.call_later(0.005, self._check_progress, loop)

    def _start(self, loop):
        task = loop.create_task(anyio.to_thread.run_sync(self._run, loop))
        self.tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task):
        self.tasks.remove(task)
        if task.cancelled() or task.exception() is not None:
            # If the pool refuses work, fail queued demands and wake their owners.
            while True:
                try:
                    reader, offset, ticket, settled = self.jobs.get_nowait()
                except queue.Empty:
                    break
                error = OSError("overflow file queue unavailable")
                if offset is None:
                    # Pool startup failed. No I/O is in flight on this handle.
                    # Close it here before reporting the failed cleanup.
                    try:
                        reader.selected.close()
                    except OSError as failure:
                        error = failure
                self._deliver(ticket, settled, None, error)
        if not self.tasks:
            if not self.jobs.empty():
                self._start(task.get_loop())
            elif self.watch is not None:
                self.watch.cancel()
                self.watch = None

    def _run(self, loop):
        # Yield the pool token after at most one full queue of work. Never
        # wait in a thread for a client or prefetch the next chunk.
        for _ in range(OVERFLOW_LIMIT):
            try:
                reader, offset, ticket, settled = self.jobs.get_nowait()
            except queue.Empty:
                return
            try:
                if offset is None:
                    reader.selected.close()
                    data = None
                elif reader.stopped:
                    reader.selected.close()
                    raise OSError("overflow reader stopped")
                else:
                    data = _checked_pull(reader.path, reader.selected, offset)
            except Exception as error:  # static-gate: allow-silent-fallback re-raised on the owning read future
                loop.call_soon_threadsafe(self._deliver, ticket, settled, None, error.with_traceback(None))
            else:
                loop.call_soon_threadsafe(self._deliver, ticket, settled, data, None)
                del data

    def _deliver(self, ticket, settled, data, error):
        self.jobs.task_done()
        settled.set_result(None)
        self.last_progress = ticket.get_loop().time()
        if not ticket.done():
            if error is not None:
                ticket.set_exception(error)
            else:
                ticket.set_result(data)

    async def drain(self):
        while self.tasks:
            await asyncio.gather(*(asyncio.shield(job) for job in self.tasks), return_exceptions=True)
            await asyncio.sleep(0)
        if not self.jobs.empty() or self.watch is not None:
            raise RuntimeError("private overflow queue still active")


class _OverflowReader:
    """Use the ordinary AnyIO worker pool and verify each requested chunk."""

    def __init__(self, path, expected, pulls):
        self.path, self.expected = path, expected
        self.selected = _SelectedFile(expected)
        self.pulls = pulls
        self.returned = 0
        self.finished = self.stopped = False
        self.pending: asyncio.Future | None = None

    async def read(self, size):
        if size != CHUNK or self.pending is not None or self.stopped or self.finished:
            raise RuntimeError("invalid overflow read")
        if self.returned == self.expected.st_size:
            self.finished = True
            return b""
        ticket, self.pending = self.pulls.submit(self)
        # A cancelled consumer never cancels the read or returns its slot.
        data = await ticket
        self.pending = None
        if self.stopped:
            raise RuntimeError("overflow reader stopped")
        self.returned += len(data)
        self.finished = len(data) < CHUNK
        return data


class _FileResponse(FileResponse):
    """Keep Starlette stat checks, headers, copy loop and disconnect handling."""

    def __init__(self, files, *args, **kwargs):
        self.files = files
        self.expected = None
        super().__init__(*args, **kwargs)

    def set_stat_headers(self, stat_result):
        self.expected = stat_result
        super().set_stat_headers(stat_result)

    @asynccontextmanager
    async def _open_file(self):
        async with self.files.acquire(Path(self.path), self.expected) as reader:
            if reader is not None:
                yield reader
            else:
                async with super()._open_file() as ordinary:
                    yield ordinary


class FileWorkers:
    """Owned by one lab on one event loop. No submissions beyond live slots."""

    def __init__(self):
        if (os.name != "posix" or os.open not in os.supports_dir_fd or version("starlette") != "1.10.0"
                or FileResponse.chunk_size != CHUNK or not hasattr(FileResponse, "_open_file")
                or any(not hasattr(os, key) for key in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC", "O_NONBLOCK", "pread"))):
            raise RuntimeError("unsupported private file worker environment")
        self._pool = ThreadPoolExecutor(max_workers=LIMIT, thread_name_prefix="lab-file")
        self._active: set[_Reader] = set()
        self._overflow: set[_OverflowReader] = set()
        self._pulls = _SharedPulls()
        self._shared_completed = self._shared_failed = self._shared_peak = self._refused = 0
        self._closed = False
        self._admitted = self._completed = self._failed = self._peak = self._fallback = 0
        self._before_eof = self._terminal = 0

    def response(self, path, **kwargs):
        return _FileResponse(self, path, **kwargs)

    def counts(self):
        result = {"limit": LIMIT, "active": len(self._active), "peak": self._peak,
                  "admitted": self._admitted, "completed": self._completed, "failed": self._failed,
                  "fallback": self._fallback, "chunk": CHUNK,
                  "failed_before_eof": self._before_eof, "failed_at_terminal": self._terminal}
        if self._fallback or self._refused:
            result.update(shared_active=len(self._overflow), shared_peak=self._shared_peak,
                          shared_completed=self._shared_completed, shared_failed=self._shared_failed,
                          shared_refused=self._refused)
        return result

    @asynccontextmanager
    async def acquire(self, path, expected):
        if self._closed:
            raise RuntimeError("private file workers stopped")
        if expected is None or not CHUNK <= expected.st_size <= 16 << 20:
            yield None
            return
        # With sustained demand, let new arrivals share the FIFO instead of
        # repeatedly taking a fast slot ahead of older transfers. Retain the
        # dedicated reserve when the shared queue is full or has stalled.
        active, shared = len(self._active), len(self._overflow)
        if active >= LIMIT or (active + shared >= LIMIT and shared < OVERFLOW_LIMIT and not self._pulls.stalled()):
            async with self._shared(path, expected) as reader:
                yield reader
            return
        # No await between slot check and registration on this loop.
        reader = _Reader(self._pool, path, expected)
        self._active.add(reader)
        self._admitted += 1
        self._peak = max(self._peak, len(self._active))
        complete = False
        try:
            yield reader
            complete = reader.finished
        finally:
            reader.stop()
            try:
                with anyio.CancelScope(shield=True):
                    await asyncio.shield(reader.worker)
            finally:
                if reader.worker.done():
                    self._release(reader, complete)
                else:
                    # Even repeated task cancellation must never return a slot
                    # while its thread may still be reading the descriptor.
                    reader.worker.add_done_callback(lambda _: self._release(reader, False))

    @asynccontextmanager
    async def _shared(self, path, expected):
        if len(self._overflow) >= OVERFLOW_LIMIT:
            self._refused += 1
            raise RuntimeError("private overflow reader capacity reached")
        reader = _OverflowReader(path, expected, self._pulls)
        self._overflow.add(reader)
        self._fallback += 1
        self._shared_peak = max(self._shared_peak, len(self._overflow))
        complete = False
        try:
            yield reader
            complete = reader.finished
        finally:
            reader.stopped = True
            if reader.pending is not None and not reader.pending.done():
                reader.pending.add_done_callback(lambda _: self._retire_shared(reader, False))
            else:
                closing = self._retire_shared(reader, complete)
                if closing is not None:
                    with anyio.CancelScope(shield=True):
                        await asyncio.shield(closing)

    def _retire_shared(self, reader, complete):
        # Called only after the last submitted operation has actually returned.
        # A disconnect between pulls also needs a close on the shared pool.
        if reader.selected.fd is not None:
            ticket, reader.pending = self._pulls.submit(reader, close=True)
            ticket.add_done_callback(lambda done: self._closed_shared(reader, done))
            return ticket
        self._remove_shared(reader, complete and reader.pending is None)
        return None

    def _closed_shared(self, reader, ticket):
        if not ticket.cancelled():
            ticket.exception()  # A detached consumer cannot collect the failure.
        if reader.selected.fd is None:
            self._remove_shared(reader, False)

    def _remove_shared(self, reader, complete):
        self._overflow.remove(reader)
        if complete:
            self._shared_completed += 1
        else:
            self._shared_failed += 1

    def _release(self, reader, complete):
        self._active.remove(reader)
        success = not reader.worker.cancelled() and reader.worker.exception() is None
        if complete and success:
            self._completed += 1
        else:
            self._failed += 1
            if reader.returned == reader.expected.st_size:
                if reader.finished:
                    self._terminal += 1
                else:
                    self._before_eof += 1

    async def drain(self):
        """Join detached reads and account for them while the loop is alive."""
        self._closed = True
        readers = tuple(self._active)
        for reader in readers:
            reader.stop()
        jobs = [r.worker for r in readers]
        for reader in self._overflow:
            reader.stopped = True
            if reader.pending is not None:
                jobs.append(reader.pending)
        if jobs:
            # A twice-cancelled waiter can leave a pending release callback.
            # Errors count as failed reads, never as completions.
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*(asyncio.shield(job) for job in jobs), return_exceptions=True)
                await asyncio.sleep(0)
        with anyio.CancelScope(shield=True):
            await self._pulls.drain()
        if self._active or self._overflow:
            raise RuntimeError("private file transfers still owned at shutdown")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._closed = True
        for reader in self._active:
            reader.stop()
        for reader in self._overflow:
            reader.stopped = True
        self._pool.shutdown(wait=True)
        print("app-engine file resources " + json.dumps(self.counts(), sort_keys=True), flush=True)
