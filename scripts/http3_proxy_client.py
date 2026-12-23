"""Loopback-lab HTTPX transport backed by the independent libcurl client."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from contextlib import suppress
from pathlib import Path

import httpx
import pycurl

BUFFER_BYTES = 256 * 1024
VERSIONS = {"h1": pycurl.CURL_HTTP_VERSION_1_1, "h2": pycurl.CURL_HTTP_VERSION_2_0,
            "h3": pycurl.CURL_HTTP_VERSION_3ONLY}
HTTP_VERSIONS = {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}


class Transfer(httpx.AsyncByteStream):
    def __init__(self, owner: CurlTransport, request: httpx.Request):
        self.owner = owner
        self.request = request
        self.handle = pycurl.Curl()
        self.headers_ready = owner.loop.create_future()
        self.body_ready = asyncio.Event()
        self.upload_ready = asyncio.Event()
        self.upload_ready.set()
        self.chunks = deque()
        self.buffered = 0
        self.upload_chunk = b""
        self.upload_finished = False
        self.pause_mask = 0
        self.headers = []
        self.version = ""
        self.status = 0
        self.done = False
        self.error = None
        self.upload_task = None
        self.timing = {}
        self.trace = request.headers.get("X-AE-Ingress-Trace") == "1"
        self.started_ns = time.monotonic_ns()
        self.upload_ready_ms = []
        self.upload_drained_ms = []

    def configure(self):
        handle = self.handle
        request = self.request
        headers = [f"{format_name}: {value}" for format_name, value in request.headers.multi_items()
                   if format_name != "transfer-encoding"]
        headers.append("Expect:")
        handle.setopt(pycurl.URL, str(request.url))
        handle.setopt(pycurl.CUSTOMREQUEST, request.method)
        handle.setopt(pycurl.HTTPHEADER, headers)
        handle.setopt(pycurl.HTTP_VERSION, VERSIONS[self.owner.protocol])
        handle.setopt(pycurl.CAINFO, str(self.owner.ca))
        handle.setopt(pycurl.SSL_VERIFYPEER, 1)
        handle.setopt(pycurl.SSL_VERIFYHOST, 2)
        handle.setopt(pycurl.SSLVERSION, pycurl.SSLVERSION_TLSv1_3 | pycurl.SSLVERSION_MAX_TLSv1_3)
        handle.setopt(pycurl.SSL_SESSIONID_CACHE, 0)
        handle.setopt(pycurl.PROXY, "")
        handle.setopt(pycurl.NOSIGNAL, 1)
        handle.setopt(pycurl.PIPEWAIT, 1)
        handle.setopt(pycurl.FRESH_CONNECT, int(self.owner.cold))
        handle.setopt(pycurl.FORBID_REUSE, int(self.owner.cold))
        handle.setopt(pycurl.TIMEOUT_MS, 20_000)
        handle.setopt(pycurl.CONNECTTIMEOUT_MS, 5_000)
        handle.setopt(pycurl.HEADERFUNCTION, self.read_header)
        handle.setopt(pycurl.WRITEFUNCTION, self.receive)
        length = request.headers.get("content-length")
        if length != "0" and (length is not None or "transfer-encoding" in request.headers):
            handle.setopt(pycurl.UPLOAD, 1)
            handle.setopt(pycurl.INFILESIZE_LARGE, int(length) if length is not None else -1)
            handle.setopt(pycurl.READFUNCTION, self.read_upload)
            self.upload_task = self.owner.loop.create_task(self.fill_upload())

    def read_header(self, raw: bytes) -> int:
        if self.headers_ready.done():
            return len(raw)
        if raw.startswith(b"HTTP/"):
            protocol, status, *_ = raw.split()
            self.version, self.status = protocol.decode("ascii"), int(status)
            self.headers.clear()
        elif raw == b"\r\n":
            if self.status >= 200:
                self.headers_ready.set_result(None)
        elif b":" in raw:
            name, value = raw.split(b":", 1)
            self.headers.append((name.lower(), value.strip()))
        return len(raw)

    def receive(self, chunk: bytes) -> int:
        if self.buffered + len(chunk) > BUFFER_BYTES:
            self.pause_mask |= pycurl.PAUSE_RECV
            return pycurl.WRITEFUNC_PAUSE
        self.chunks.append(chunk)
        self.buffered += len(chunk)
        self.body_ready.set()
        return len(chunk)

    def read_upload(self, amount: int):
        if self.upload_chunk:
            data = self.upload_chunk[:amount]
            self.upload_chunk = self.upload_chunk[len(data):]
            if not self.upload_chunk:
                if self.trace:
                    self.upload_drained_ms.append((time.monotonic_ns() - self.started_ns) / 1e6)
                self.upload_ready.set()
            return data
        if self.upload_finished:
            return b""
        self.pause_mask |= pycurl.PAUSE_SEND
        return pycurl.READFUNC_PAUSE

    def unpause(self, flag: int) -> None:
        if not self.done and self.pause_mask & flag:
            self.pause_mask &= ~flag
            self.handle.pause(self.pause_mask)
            self.owner.drain()

    async def fill_upload(self) -> None:
        try:
            async for chunk in self.request.stream:
                if chunk:
                    await self.upload_ready.wait()
                    self.upload_ready.clear()
                    self.upload_chunk = chunk
                    if self.trace:
                        self.upload_ready_ms.append((time.monotonic_ns() - self.started_ns) / 1e6)
                    self.unpause(pycurl.PAUSE_SEND)
            await self.upload_ready.wait()
            self.upload_finished = True
            self.unpause(pycurl.PAUSE_SEND)
        except Exception as error:  # noqa: BLE001  # static-gate: allow-silent-fallback exception is delivered to the waiting response
            if not self.done:
                self.owner.finish(self.handle, error)

    async def __aiter__(self):
        while self.chunks or not self.done:
            if not self.chunks:
                self.body_ready.clear()
                await self.body_ready.wait()
                continue
            chunk = self.chunks.popleft()
            self.buffered -= len(chunk)
            if self.buffered <= BUFFER_BYTES // 2:
                self.unpause(pycurl.PAUSE_RECV)
            yield chunk
        if self.error is not None:
            raise self.error

    async def aclose(self):
        if not self.done:
            self.owner.finish(self.handle, cancelled=True)
        if self.upload_task is not None and self.upload_task is not asyncio.current_task():
            self.upload_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.upload_task


class CurlTransport(httpx.AsyncBaseTransport):
    """An isolated pool per logical client with libcurl socket callbacks."""

    def __init__(self, protocol: str, ca: Path, connections: int, *, cold: bool = False):
        self.protocol, self.ca, self.cold = protocol, ca, cold
        self.loop = asyncio.get_running_loop()
        self.timer = None
        self.sockets = set()
        self.active = {}
        self.new_connections = 0
        self.cancelled = 0
        self.multi = pycurl.CurlMulti()
        self.multi.setopt(pycurl.M_PIPELINING, pycurl.PIPE_MULTIPLEX)
        self.multi.setopt(pycurl.M_MAX_HOST_CONNECTIONS, connections)
        self.multi.setopt(pycurl.M_MAX_TOTAL_CONNECTIONS, connections)
        self.multi.setopt(pycurl.M_SOCKETFUNCTION, self.socket_update)
        self.multi.setopt(pycurl.M_TIMERFUNCTION, self.timer_update)

    def socket_update(self, event, fd, _multi, _data):
        if fd in self.sockets:
            self.loop.remove_reader(fd)
            self.loop.remove_writer(fd)
            self.sockets.discard(fd)
        if event in (pycurl.POLL_IN, pycurl.POLL_INOUT):
            self.loop.add_reader(fd, self.step, fd, pycurl.CSELECT_IN)
            self.sockets.add(fd)
        if event in (pycurl.POLL_OUT, pycurl.POLL_INOUT):
            self.loop.add_writer(fd, self.step, fd, pycurl.CSELECT_OUT)
            self.sockets.add(fd)

    def timer_update(self, milliseconds):
        if self.timer is not None:
            self.timer.cancel()
        self.timer = None if milliseconds < 0 else self.loop.call_later(
            milliseconds / 1000, self.step, pycurl.SOCKET_TIMEOUT, 0,
        )

    def step(self, fd, event):
        self.multi.socket_action(fd, event)
        self.drain()

    def drain(self):
        while True:
            remaining, succeeded, failures = self.multi.info_read()
            for handle in succeeded:
                self.finish(handle)
            for handle, number, _message in failures:
                self.finish(handle, httpx.RequestError(f"libcurl transfer failed ({number})"))
            if not remaining:
                return

    def finish(self, handle, error=None, *, cancelled=False):
        transfer = self.active.pop(handle)
        self.multi.remove_handle(handle)
        if not cancelled:
            connects = handle.getinfo(pycurl.NUM_CONNECTS)
            self.new_connections += connects
            transfer.timing.update(
                new_connections=connects,
                queue_ms=handle.getinfo(pycurl.QUEUE_TIME_T) / 1000,
                pretransfer_ms=handle.getinfo(pycurl.PRETRANSFER_TIME_T) / 1000,
                starttransfer_ms=handle.getinfo(pycurl.STARTTRANSFER_TIME_T) / 1000,
                connect_ms=handle.getinfo(pycurl.CONNECT_TIME) * 1000,
                secure_ms=max(0, handle.getinfo(pycurl.APPCONNECT_TIME) - handle.getinfo(pycurl.CONNECT_TIME)) * 1000,
            )
            if transfer.trace:
                transfer.timing.update(
                    posttransfer_ms=handle.getinfo(pycurl.POSTTRANSFER_TIME_T) / 1000,
                    upload_ready_ms=transfer.upload_ready_ms,
                    upload_drained_ms=transfer.upload_drained_ms,
                )
        else:
            self.cancelled += 1
        transfer.done, transfer.error = True, error
        if not transfer.headers_ready.done():
            transfer.headers_ready.set_exception(error or httpx.RequestError("no HTTP response headers"))
        transfer.body_ready.set()
        handle.close()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        transfer = Transfer(self, request)
        try:
            transfer.configure()
            self.multi.add_handle(transfer.handle)
        except BaseException:
            if transfer.upload_task is not None:
                transfer.upload_task.cancel()
            transfer.handle.close()
            raise
        self.active[transfer.handle] = transfer
        try:
            await transfer.headers_ready
            if transfer.version != HTTP_VERSIONS[self.protocol]:
                raise httpx.RequestError(f"unexpected negotiated HTTP version {transfer.version}")
            return httpx.Response(transfer.status, headers=transfer.headers, stream=transfer, extensions={
                "http_version": transfer.version.encode("ascii"), "curl_timing": transfer.timing,
            })
        except BaseException:
            await transfer.aclose()
            raise

    async def aclose(self):
        for transfer in list(self.active.values()):
            await transfer.aclose()
        if self.timer is not None:
            self.timer.cancel()
        for fd in tuple(self.sockets):
            self.socket_update(pycurl.POLL_REMOVE, fd, self.multi, None)
        self.multi.close()
