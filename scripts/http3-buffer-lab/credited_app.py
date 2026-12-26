"""Receiver-driven byte windows for the explicitly enrolled benchmark producer.

A private per-exchange socket carries only cumulative byte counts, in units
of one complete slice. HTTP payload still traverses both original hops.
"""
import asyncio
import hashlib
import os
import re
import struct
import sys
from pathlib import Path

HEADER = b"x-app-engine-lab-credit"

CHUNK = 16 * 1024
WINDOW = 2 * CHUNK
ACK = struct.Struct("!Q")
CREDIT_TIMEOUT = 10


class CreditError(OSError):
    """The exchange lost its receiver or broke the byte contract."""


class ResponseWindow:
    """One sequential ASGI producer, at most two slices ahead of the edge."""

    def __init__(self, reader: asyncio.StreamReader):
        self.reader = reader
        self.sent = self.returned = self.peak = self.waits = 0

    @property
    def outstanding(self) -> int:
        return self.sent - self.returned

    async def _advance(self) -> None:
        try:
            async with asyncio.timeout(CREDIT_TIMEOUT):
                raw = await self.reader.readexactly(ACK.size)
        except (asyncio.IncompleteReadError, OSError, TimeoutError) as exc:
            raise CreditError("response consumer disconnected") from exc
        (value,) = ACK.unpack(raw)
        if value != self.returned + CHUNK or value > self.sent:
            raise CreditError("invalid response acknowledgement")
        self.returned = value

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

    def __init__(self, receive, writer: asyncio.StreamWriter):
        self._receive = receive
        self.writer = writer
        self.total = self.previous = 0
        self.pending = b""
        self.more = False

    async def consumed(self) -> None:
        before = self.total
        self.total += self.previous
        self.previous = 0
        if self.total // CHUNK > before // CHUNK:
            self.writer.write(ACK.pack(self.total // CHUNK * CHUNK))
            async with asyncio.timeout(CREDIT_TIMEOUT):
                await self.writer.drain()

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
        return {"type": "http.request", "body": body, "more_body": bool(self.pending) or self.more}


class CreditedApp:
    """ASGI adapter for a single trusted, supervised benchmark application."""

    def __init__(self, app, directory: Path):
        self.app = app
        self.directory = directory

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        names = [value for name, value in scope["headers"] if name.lower() == HEADER]
        if not names and scope["path"] == "/health":
            return await self.app(scope, receive, send)  # direct lifecycle check
        try:
            if len(names) != 1 or not re.fullmatch(rb"[a-f0-9]{32}", names[0]):
                raise CreditError("missing or invalid credit name")
            async with asyncio.timeout(2):
                reader, writer = await asyncio.open_unix_connection(
                    self.directory / names[0].decode("ascii"), limit=64,
                )
        except (OSError, TimeoutError):
            await send({"type": "http.response.start", "status": 503, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return

        upload = UploadReceiver(receive, writer)
        window = ResponseWindow(reader)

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

        try:
            headers = [(k, v) for k, v in scope["headers"] if k.lower() != HEADER]
            await self.app({**scope, "headers": headers, "lab.event_parts": parts,
                            "lab.credit_reader": reader}, upload.receive, forward)
            await window.finish()
        finally:
            writer.close()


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


def serve(directory: Path):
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

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        configure_socket(listener)
        listener.bind(("127.0.0.1", int(os.environ["PORT"])))
        config = uvicorn.Config(CreditedApp(server.app, directory), http=BoundedHTTP,
                                loop="asyncio", access_log=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
