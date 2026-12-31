"""Opt-in private lab file scheduling. The normal file route owns authorization."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from importlib.metadata import version
import json
import os
from pathlib import Path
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
                or any(not hasattr(os, key) for key in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC", "O_NONBLOCK"))):
            raise RuntimeError("unsupported private file worker environment")
        self._pool = ThreadPoolExecutor(max_workers=LIMIT, thread_name_prefix="lab-file")
        self._active: set[_Reader] = set()
        self._closed = False
        self._admitted = self._completed = self._failed = self._peak = self._fallback = 0
        self._before_eof = self._terminal = 0

    def response(self, path, **kwargs):
        return _FileResponse(self, path, **kwargs)

    def counts(self):
        return {"limit": LIMIT, "active": len(self._active), "peak": self._peak,
                "admitted": self._admitted, "completed": self._completed, "failed": self._failed,
                "fallback": self._fallback, "chunk": CHUNK,
                "failed_before_eof": self._before_eof, "failed_at_terminal": self._terminal}

    @asynccontextmanager
    async def acquire(self, path, expected):
        if self._closed:
            raise RuntimeError("private file workers stopped")
        if expected is None or not CHUNK <= expected.st_size <= 16 << 20:
            yield None
            return
        if len(self._active) >= LIMIT:
            self._fallback += 1
            yield None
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
        if readers:
            # A twice-cancelled waiter can leave a pending release callback.
            # Errors count as failed reads in _release, never as completions.
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*(asyncio.shield(r.worker) for r in readers), return_exceptions=True)
                await asyncio.sleep(0)
        if self._active:
            raise RuntimeError("private file transfers still owned at shutdown")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._closed = True
        for reader in self._active:
            reader.stop()
        self._pool.shutdown(wait=True)
        print("app-engine file resources " + json.dumps(self.counts(), sort_keys=True), flush=True)
