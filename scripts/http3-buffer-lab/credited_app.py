"""Receiver-driven byte windows for the explicitly enrolled benchmark producer.

A private per-exchange socket carries only cumulative byte counts, in units
of one complete slice. HTTP payload still traverses both original hops.
"""
import asyncio
import hashlib
import json
import os
import re
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

HEADER = b"x-app-engine-lab-credit"

CHUNK = 16 * 1024
WINDOW = 2 * CHUNK
ACK = struct.Struct("!Q")
CREDIT_TIMEOUT = 10


async def with_deadline(operation, timeout=CREDIT_TIMEOUT):
    if sys.version_info < (3, 11):
        return await asyncio.wait_for(operation, timeout)
    async with asyncio.timeout(timeout):
        return await operation


class CreditError(OSError):
    """The exchange lost its receiver or broke the byte contract."""


@dataclass
class ProducerMeter:
    """Process-local accounting at producer transitions on the sole ASGI loop."""

    upload_transitions = 0  # joint observer only, excluded from the prior terminal receipt
    active: int = 0
    peak_active: int = 0
    opened: int = 0
    closed: int = 0
    refused: int = 0
    waiting: int = 0
    peak_waiting: int = 0
    live_bytes: int = 0
    peak_bytes: int = 0
    peak_owner_bytes: int = 0
    sent_bytes: int = 0
    returned_bytes: int = 0
    retired_bytes: int = 0

    def open(self, reader):
        # Edge cancellation and producer teardown are asynchronous. Do
        # not spend a returning edge slot twice inside this process.
        if self.active >= 64:
            self.refused += 1
            return None
        self.active += 1
        self.opened += 1
        self.peak_active = max(self.peak_active, self.active)
        return ResponseWindow(reader, self)


class ResponseWindow:
    """One sequential ASGI producer, at most two slices ahead of the edge."""

    def __init__(self, reader: asyncio.StreamReader, meter: ProducerMeter | None = None):
        self.reader = reader
        self.meter = meter
        self.sent = self.returned = self.peak = self.waits = 0
        self.observe = None

    @property
    def outstanding(self) -> int:
        return self.sent - self.returned

    def close(self) -> None:
        if self.reader is None:
            return
        # A completed probe retains numbers only, never its socket reader.
        self.reader = None
        if meter := self.meter:
            meter.active -= 1
            meter.closed += 1
            meter.live_bytes -= self.outstanding
            meter.retired_bytes += self.outstanding

    async def _advance(self) -> None:
        if meter := self.meter:
            meter.waiting += 1
            meter.peak_waiting = max(meter.waiting, meter.peak_waiting)
        try:
            raw = await with_deadline(self.reader.readexactly(ACK.size))
        except (asyncio.IncompleteReadError, OSError, asyncio.TimeoutError) as exc:
            raise CreditError("response consumer disconnected") from exc
        finally:
            if meter:
                meter.waiting -= 1
        (value,) = ACK.unpack(raw)
        if value != self.returned + CHUNK or value > self.sent:
            raise CreditError("invalid response acknowledgement")
        self.returned = value
        if meter:
            meter.live_bytes -= CHUNK
            meter.returned_bytes += CHUNK
            if self.observe:
                self.observe(self)

    async def reserve(self, size: int) -> None:
        if not 0 <= size <= CHUNK:
            raise CreditError("invalid slice size")
        while size + self.outstanding > WINDOW:
            self.waits += 1
            await self._advance()

    def charge(self, size: int) -> None:
        if not 0 <= size <= CHUNK or size + self.outstanding > WINDOW:
            raise CreditError("response window exhausted")
        self.sent += size
        self.peak = max(self.peak, self.outstanding)
        if meter := self.meter:
            meter.sent_bytes += size
            meter.live_bytes += size
            meter.peak_bytes = max(meter.peak_bytes, meter.live_bytes)
            meter.peak_owner_bytes = max(meter.peak_owner_bytes, self.outstanding)
            if size and self.observe:
                self.observe(self)

    async def finish(self) -> None:
        # Keep the acknowledgement side open through the last complete quantum.
        while self.outstanding >= CHUNK:
            await self._advance()


async def event_parts(index: int, event_bytes: int, window: ResponseWindow):
    """Preserve SSE framing byte-for-byte without first making a large event."""
    prefix = f'data: {{"index": {index}, "payload": "'
    suffix = '"}\n\n'
    while True:
        count = min(CHUNK - len(prefix), event_bytes)
        final = len(prefix) + count + len(suffix) <= CHUNK and count == event_bytes
        end = suffix if final else ""
        await window.reserve(len(prefix) + count + len(end))
        yield prefix + "x" * count + end
        if final:
            return
        event_bytes -= count
        prefix = ""


class UploadReceiver:
    """Credit only the previous body slice when the consumer asks for more."""

    def __init__(self, receive, writer: asyncio.StreamWriter, meter=None):
        self.meter = meter
        self._receive = receive
        self.writer = writer
        self.total = self.previous = 0
        self.window = None
        self.pending = b""
        self.more = False

    async def consumed(self) -> None:
        before = self.total
        if self.meter and self.previous:
            self.meter.upload_transitions += 1
        self.total += self.previous
        self.previous = 0
        if self.window is not None and before != self.total:
            self.window.observe(self.window)
        if self.total // CHUNK > before // CHUNK:
            self.writer.write(ACK.pack(self.total // CHUNK * CHUNK))
            await with_deadline(self.writer.drain())

    async def receive(self):
        await self.consumed()
        if not self.pending:
            message = await self._receive()
            if message["type"] != "http.request":
                return message
            self.pending = message.get("body", b"")
            self.more = message.get("more_body", False)
            if len(self.pending) > WINDOW:
                raise CreditError("upload window exceeded")
        body, self.pending = self.pending[:CHUNK], self.pending[CHUNK:]
        self.previous = len(body)
        if self.meter:
            self.meter.upload_transitions += 1
            if self.window is not None:
                self.window.observe(self.window)
        return {"type": "http.request", "body": body, "more_body": bool(self.pending) or self.more}


class CreditedApp:
    """ASGI adapter for a single trusted, supervised benchmark application."""

    def __init__(self, app, directory: Path, *, queues=None, joint=False, audit=None):
        self.audit = audit
        self.joint = joint
        self.monitor = None
        self.app = app
        self.directory = directory
        self.meter = ProducerMeter()
        self.queues = queues

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            if self.joint:
                from joint_probe import Producer
                self.monitor = Producer(self.directory.parent / "joint", self.queues, self.meter)
            try:
                await self.app(scope, receive, send)
            finally:
                if self.monitor:
                    self.monitor.stop()
            # Uvicorn drains request tasks before its lifespan shutdown.
            with (self.directory / "producer.json").open("x") as stream:
                json.dump(asdict(self.meter), stream)
            if self.audit is not None:
                self.audit.write(self.directory.parent / "dispatch" / "app-tcp.json")
            if self.queues is not None:
                with (self.directory / "queues.json").open("x") as stream:
                    json.dump(self.queues.snapshot(), stream)
            return
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        names = [value for name, value in scope["headers"] if name.lower() == HEADER]
        if not names and scope["path"] == "/health":
            return await self.app(scope, receive, send)  # direct lifecycle check
        try:
            if len(names) != 1 or not re.fullmatch(rb"[a-f0-9]{32}", names[0]):
                raise CreditError("missing or invalid credit name")
            reader, writer = await with_deadline(
                asyncio.open_unix_connection(self.directory / names[0].decode("ascii"), limit=64), 2,
            )
        except (OSError, asyncio.TimeoutError):
            await send({"type": "http.response.start", "status": 503, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return

        upload = UploadReceiver(receive, writer, self.meter if self.monitor else None)
        window = self.meter.open(reader)
        if window is None:
            writer.close()
            await send({"type": "http.response.start", "status": 503, "headers": []})
            await send({"type": "http.response.body", "body": b"producer busy\n"})
            return
        try:
            if self.monitor:
                self.monitor.attach(window, names[0], upload)
            await self.exchange(scope, upload, send, window)
        finally:
            if self.monitor:
                self.monitor.detach(window)
            window.close()
            writer.close()

    async def exchange(self, scope, upload, send, window):
        async def forward(message):
            if message["type"] == "http.response.start":
                await upload.consumed()
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != HEADER]
                return await send({**message, "headers": [*headers, (HEADER, b"1")]})
            if message["type"] != "http.response.body" or not message.get("body"):
                return await send(message)
            body = message["body"]
            for offset in range(0, len(body), CHUNK):
                size = min(len(body) - offset, CHUNK)
                await window.reserve(size)
                window.charge(size)
                await send({
                    **message, "body": body[offset:offset + size],
                    "more_body": offset + size < len(body) or message.get("more_body", False),
                })

        async def parts(index, size, receipt):
            if receipt is not None:
                receipt.window = window
            async for part in event_parts(index, size, window):
                yield part

        if self.queues is not None and scope["method"] == "GET" and scope["path"].startswith("/lab-queue/"):
            await self.queues.route(scope["path"], window, forward)
        else:
            headers = [(k, v) for k, v in scope["headers"] if k.lower() != HEADER]
            await self.app({**scope, "headers": headers, "lab.event_parts": parts,
                            "lab.credit_reader": window.reader}, upload.receive, forward)
        await window.finish()


class UploadHold:
    """Pause the application consumer without reading ahead of cancellation."""

    def __init__(self):
        self.release = asyncio.Event()
        self.state = "waiting"

    async def wait(self, reader: asyncio.StreamReader) -> bool:
        ready = asyncio.create_task(self.release.wait())
        lost = asyncio.create_task(reader.read(1))
        try:
            done, _ = await asyncio.wait((ready, lost), timeout=6, return_when=asyncio.FIRST_COMPLETED)
            if lost in done:
                if lost.result():
                    raise CreditError("premature response acknowledgement")
                return False
            if ready not in done:
                raise CreditError("upload never resumed")
            self.state = "resumed"
            return True
        finally:
            if self.state != "resumed":
                self.state = "cancelled"
            for task in (ready, lost):
                task.cancel()
            await asyncio.gather(ready, lost, return_exceptions=True)


def serve(directory: Path, *, queues=None, joint=False, private=None):
    import socket

    import server
    import uvicorn
    from fastapi import HTTPException, Request, Response
    from http3_backpressure import BoundedHTTP, configure_socket

    holds: dict[str, UploadHold] = {}

    @server.app.post("/held-upload/{token}")
    async def held_upload(token: str, request: Request):
        if token in holds or len(holds) >= 8 or not re.fullmatch(r"[a-z0-9-]{1,32}", token):
            raise HTTPException(409)
        gate = holds[token] = UploadHold()
        digest = hashlib.sha256()
        size = 0
        async for chunk in request.stream():
            if not size and not await gate.wait(request.scope["lab.credit_reader"]):
                return Response(status_code=499)
            digest.update(chunk)
            size += len(chunk)
        gate.state = "completed"
        return {"bytes": size, "sha256": digest.hexdigest()}

    @server.app.get("/held-upload/{token}")
    async def inspect_hold(token: str):
        return {"state": holds[token].state if token in holds else "pending"}

    @server.app.post("/resume-upload/{token}")
    async def resume_upload(token: str):
        if token not in holds or holds[token].state != "waiting":
            raise HTTPException(409)
        holds[token].release.set()
        return {"ok": True}

    @server.app.get("/window/{token}")
    async def window(token: str):
        receipt = server.probes.get(token)
        if receipt is None or not hasattr(receipt, "window"):
            raise HTTPException(404)
        credit = receipt.window
        return {"sent": credit.sent, "outstanding": credit.outstanding, "peak": credit.peak,
                "waits": credit.waits, "state": receipt.state}

    audit = None
    if private is not None:
        from http3_private_tcp import PrivateListener
        from private_tcp import Audit

        if private not in ("private", "private-control") or not joint or queues:
            raise ValueError("unexpected private TCP profile")
        audit = Audit(private == "private")
        audit.probes = server.probes
        bound = audit.listener(PrivateListener, lambda port: "managed")(nodelay=audit.required)
    else:
        bound = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with bound as listener:
        configure_socket(listener)
        listener.bind(("127.0.0.1", int(os.environ["PORT"])))
        service = CreditedApp(server.app, directory, queues=queues, joint=joint, audit=audit)
        config = uvicorn.Config(service, http=BoundedHTTP, loop="asyncio", access_log=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    serve(Path(sys.argv[1]), joint=sys.argv[2:3] == ["--joint"],
          private=sys.argv[3] if len(sys.argv) == 4 else None)
