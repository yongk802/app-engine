"""Two pressure-only routes for one pre-approved, fixed lab program.

The server has no general command, application, path or size input.
"""
import asyncio
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import eager_worker
from credited_app import CHUNK, CreditError, with_deadline

WORKER_LIMIT = eager_worker.WORKER_LIMIT
SLOTS = 8
PREFIX = "/lab-queue/"


def launch():
    import fcntl

    reader, writer = os.pipe()
    try:
        fcntl.fcntl(writer, fcntl.F_SETPIPE_SZ, CHUNK)
        if fcntl.fcntl(reader, fcntl.F_GETPIPE_SZ) != CHUNK:
            raise RuntimeError("unexpected pipe capacity")
        os.set_blocking(reader, False)
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", str(Path(eager_worker.__file__).resolve())],
            cwd="/", env={}, stdin=subprocess.DEVNULL, stdout=writer,
            stderr=subprocess.DEVNULL, close_fds=True,
        )
    except BaseException:
        os.close(reader)
        raise
    finally:
        os.close(writer)
    return reader, process


async def read_ready(fd):
    # StreamReader can prefetch body bytes behind the credit check.
    # Register readiness only, then issue a single nonblocking read.
    loop = asyncio.get_running_loop()
    while True:
        try:
            return os.read(fd, CHUNK)
        except BlockingIOError:
            ready = asyncio.Event()
            loop.add_reader(fd, ready.set)
            try:
                await with_deadline(ready.wait(), 4)
            finally:
                loop.remove_reader(fd)


def worker_usage(pid):
    # All samples refer to direct children with a live slot. Exit can
    # race a status poll. An absent sample never proves a running limit.
    proc = Path("/proc") / str(pid)
    try:
        status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
        limits = (proc / "limits").read_text().splitlines()
        fields = next(line for line in limits if line.startswith("Max address space")).split()
        return {
            "rss": int(status["VmRSS"].split()[0]) * 1024,
            "vms": int(status["VmSize"].split()[0]) * 1024,
            "limit": int(fields[3]) if fields[3] == fields[4] else 0,
            "unprivileged": int(status["Uid"].split()[1]) != 0,
        }
    except (OSError, KeyError, StopIteration, ValueError):
        return {}


@dataclass(eq=False)
class Slot:
    window: object
    fd: int = -1
    worker: subprocess.Popen | None = None
    retained: int = 0
    forwarded: int = 0

    def sample(self):
        row = {"retained": self.retained, "forwarded": self.forwarded, "pipe": 0, "capacity": 0}
        row.update(sent=getattr(self.window, "sent", 0), outstanding=getattr(self.window, "outstanding", 0),
                   waits=getattr(self.window, "waits", 0))
        if self.fd >= 0:
            import array
            import fcntl
            import termios

            queued = array.array("i", [0])
            fcntl.ioctl(self.fd, termios.FIONREAD, queued)
            row.update(pipe=queued[0], capacity=fcntl.fcntl(self.fd, fcntl.F_GETPIPE_SZ))
            row.update(worker_usage(self.worker.pid))
        return row


async def status(send, code, body, media=b"text/plain"):
    await send({"type": "http.response.start", "status": code, "headers": [(b"content-type", media)]})
    await send({"type": "http.response.body", "body": body})


class QueueLab:
    def __init__(self):
        self.slots = {}
        self.transitions = 0
        self.opened = self.reaped = self.refused = 0
        self.completed = self.cancelled = self.failed = 0
        self.peak_active = self.peak_retained = self.largest_slice = 0

    def snapshot(self):
        rows = [slot.sample() for slot in self.slots]
        return {
            "active": len(rows), "peak_active": self.peak_active, "slots": rows,
            "retained_bytes": sum(row["retained"] for row in rows),
            "pipe_bytes": sum(row["pipe"] for row in rows),
            "peak_retained": self.peak_retained, "largest_slice": self.largest_slice,
            "opened": self.opened, "reaped": self.reaped, "refused": self.refused,
            "completed": self.completed, "cancelled": self.cancelled, "failed": self.failed,
        }

    async def route(self, path, window, send):
        mode = path.removeprefix(PREFIX)
        if mode == "state":
            data = json.dumps(self.snapshot(), separators=(",", ":")).encode()
            return await status(send, 200, data, b"application/json")
        if mode not in ("inline", "pipe"):
            return await status(send, 404, b"")
        await self.serve(mode, window, send)

    async def serve(self, mode, window, send):
        if len(self.slots) >= SLOTS:
            self.refused += 1
            return await status(send, 503, b"producer busy\n")
        slot = Slot(window)
        self.slots[slot] = None
        self.peak_active = max(self.peak_active, len(self.slots))
        try:
            if mode == "pipe":
                slot.fd, slot.worker = launch()
                self.opened += 1
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/octet-stream")]})
            if mode == "inline":
                # The existing adapter segments this message but the complete
                # argument stays referenced while any one segment is stalled.
                await self.transfer(slot, eager_worker.materialize(), send, more=False)
            else:
                await self.drain(slot, window, send)
            self.completed += 1
        except (CreditError, asyncio.CancelledError):
            self.cancelled += 1
            raise
        except BaseException:
            self.failed += 1
            raise
        finally:
            try:
                if slot.worker is not None:
                    await self.reap(slot, terminate=True)
            finally:
                del self.slots[slot]

    async def transfer(self, slot, body, send, *, more):
        self.transitions += 1
        slot.retained = len(body)
        self.peak_retained = max(self.peak_retained, sum(s.retained for s in self.slots))
        if slot.worker is not None:
            self.largest_slice = max(self.largest_slice, len(body))
        try:
            await send({"type": "http.response.body", "body": body, "more_body": more})
            slot.forwarded += len(body)
        finally:
            self.transitions += 1
            slot.retained = 0

    async def drain(self, slot, window, send):
        while True:
            # The trusted ASGI forwarder charges the actual slice. Reserve
            # before even asking the kernel for bytes and never read ahead.
            await window.reserve(CHUNK)
            data = await read_ready(slot.fd)
            self.transitions += 1
            if not data:
                break
            if slot.forwarded + len(data) > eager_worker.SIZE:
                raise RuntimeError("excess worker output")
            await self.transfer(slot, data, send, more=True)
            del data
        code = await self.reap(slot, terminate=False)
        if code != 0 or slot.forwarded != eager_worker.SIZE:
            raise RuntimeError("incomplete worker output")
        await send({"type": "http.response.body", "body": b""})

    async def reap(self, slot, *, terminate):
        worker = slot.worker
        if slot.fd >= 0:
            os.close(slot.fd)
            slot.fd = -1
        if terminate and worker.poll() is None:
            worker.kill()
        code = await asyncio.to_thread(worker.wait, timeout=2)
        slot.worker = None
        self.reaped += 1
        return code


if __name__ == "__main__":
    from credited_app import serve

    serve(Path(sys.argv[1]), queues=QueueLab(), joint=sys.argv[2:] == ["--joint"])
