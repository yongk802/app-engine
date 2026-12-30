"""Q-L02. A FastAPI counter service and its private, offline HTTP client."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import platform
import secrets
import socket
import sys
from tempfile import TemporaryDirectory

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
import httpx
import uvicorn

from app_engine import transport

EVENT = b"data: ready\n\n"
POST = b'{"increment":1}'


class Failed(Exception):
    """Only fixed check names may enter the public receipt."""


def require(condition: bool, check: str) -> None:
    if not condition:
        raise Failed(check)


def only_local_ipc(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo" or (
        event in {"socket.bind", "socket.connect", "socket.sendto"} and args[0].family != socket.AF_UNIX
    ):
        raise Failed("unexpected_network")


async def preflight() -> dict:
    def scope(value: str) -> dict:
        return {"type": "http", "extensions": {transport.EXTENSION: {"version": value, "request_id": "probe"}}}

    require(transport.read_context({}) is None, "absent")
    future = scope("1.2")
    future["extensions"][transport.EXTENSION].update(capabilities=["future"], extra=True)
    context = transport.read_context(future)
    require(context is not None and context.version == "1.2" and not context.capabilities, "additive")
    for value, refusal in (("2.0", transport.UnsupportedContextVersion), ("1.00", transport.InvalidTransportContext)):
        try:
            transport.read_context(scope(value))
        except refusal:
            continue
        raise Failed("version_refusal")

    async def unexpected(*_args):
        raise Failed("duplicate_dispatch")

    try:
        await transport.wrap_asgi(unexpected)(scope("1.0"), unexpected, unexpected)
    except transport.InvalidTransportContext:
        return {"absent": "none", "additive": "accepted", "unknown_major": "UnsupportedContextVersion",
                "malformed": "InvalidTransportContext", "duplicate": "refused_before_dispatch"}
    raise Failed("duplicate_producer")


class Counter:
    def __init__(self):
        self.authorization = "Bearer " + secrets.token_urlsafe(24)
        self.value = 0
        self.ids = []
        self.lifecycle = []
        self.cancelled = self.cleaned = 0
        self.app = FastAPI(lifespan=self.lifespan, docs_url=None, redoc_url=None, openapi_url=None)
        self.app.post("/counter")(self.increment)
        self.app.get("/events")(self.events)

    @asynccontextmanager
    async def lifespan(self, _app):
        self.lifecycle.append("started")
        try:
            yield
        finally:
            self.lifecycle.append("closed")

    def authorize(self, request: Request) -> None:
        ctx = transport.read_context(request.scope)
        require(ctx is not None and ctx.version == "1.0", "live_version")
        require(ctx.connection_id is ctx.stream_id is ctx.verified_peer is ctx.deadline_monotonic_ns is None
                and not ctx.capabilities, "unexpected_identity")
        require(ctx.request_id not in self.ids and ctx.request_id != request.headers.get("x-request-id"), "fresh_id")
        self.ids.append(ctx.request_id)
        if request.headers.get("authorization") != self.authorization:
            raise HTTPException(403)

    async def increment(self, request: Request, body: dict[str, int]):
        self.authorize(request)
        self.value += body["increment"]
        return {"counter": self.value}

    async def events(self, request: Request):
        self.authorize(request)

        async def stream():
            try:
                yield EVENT
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
            finally:
                self.cleaned += 1

        return StreamingResponse(stream(), media_type="text/event-stream")


async def exercise(client: httpx.AsyncClient, service: Counter, observations: asyncio.Queue) -> list[dict]:
    exchanges = []

    async def check(role, request_id, response, received, sent, *, outcome="terminal_send_returned", active=1):
        receipt = await asyncio.wait_for(observations.get(), 3)
        require(receipt.request_id == request_id and receipt.outcome == outcome and receipt.active_at_start == active,
                "correlation")
        require(receipt.request_body_bytes == received and receipt.response_body_bytes == sent
                and receipt.response_started_ns is not None and receipt.first_body_ns is not None, "accounting")
        exchanges.append({"role": role, "status": response.status_code, "outcome": receipt.outcome,
                          "request_bytes": received, "response_bytes": sent, "active": receipt.active_at_start})

    auth = {"authorization": service.authorization}

    async def increment(role, value, active=1):
        reply = await client.post("/counter", content=POST, headers={**auth, "content-type": "application/json"})
        require(reply.status_code == 200 and reply.json() == {"counter": value}, "round_trip")
        await check(role, service.ids[-1], reply, len(POST), len(reply.content), active=active)

    denied = await client.get("/events")
    require(denied.status_code == 403 and service.value == 0, "authorization")
    await check("refusal", service.ids[-1], denied, 0, len(denied.content))
    await increment("initial", 1)
    async with client.stream("GET", "/events", headers=auth) as stream:
        require(stream.status_code == 200, "stream_status")
        lines = stream.aiter_lines()
        require(await anext(lines) == "data: ready" and await anext(lines) == "", "first_event")
        stream_request_id = service.ids[-1]
        await increment("sibling", 2, active=2)
        require(not service.cleaned, "early_cleanup")
    # Close a partially consumed real HTTP response. Do not cancel the server.
    await check("stream", stream_request_id, stream, 0, len(EVENT), outcome="peer_lost")
    require(service.cancelled == service.cleaned == 1, "stream_cleanup")
    await increment("followup", 3)
    return exchanges


async def run() -> dict:
    refusals = await preflight()
    service = Counter()
    observations = asyncio.Queue(maxsize=6)
    adapter = transport.wrap_asgi(service.app, observe=observations.put_nowait)
    config = uvicorn.Config(adapter, lifespan="on", interface="asgi3", http="h11", ws="none",
                            proxy_headers=False, access_log=False, log_config=None, timeout_graceful_shutdown=2)
    server = uvicorn.Server(config)
    with TemporaryDirectory(dir=".") as directory, socket.socket(socket.AF_UNIX) as listener:
        # Keep the Unix address short even when the checkout path is long.
        address = f"{Path(directory).name}/private.sock"
        listener.bind(address)
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                require(not server_task.done(), "startup")
                await asyncio.sleep(0.01)
            require(service.lifecycle == ["started"], "startup")
            client_transport = httpx.AsyncHTTPTransport(uds=address, trust_env=False)
            async with httpx.AsyncClient(transport=client_transport, trust_env=False, base_url="http://fixture.invalid",
                                         headers={"x-request-id": "untrusted", "x-verified-peer": "untrusted"},
                                         timeout=3) as client:
                exchanges = await exercise(client, service, observations)
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, 5)
    require(service.lifecycle == ["started", "closed"] and not server.server_state.tasks
            and not server.server_state.connections and not await asyncio.to_thread(Path(directory).exists), "shutdown")
    require(observations.empty() and len(service.ids) == len(exchanges) == 5, "observation_count")
    return {"interface": transport.VERSION, "ipc": "unix", "context": refusals, "exchanges": exchanges,
            "closed_after_first_event": True,
            "distinct_correlated_ids": len(service.ids), "transport_identity": "absent",
            "cancelled_producers": service.cancelled, "cleanups": service.cleaned,
            "lifespan": service.lifecycle, "remaining_server_tasks": len(server.server_state.tasks),
            "remaining_connections": len(server.server_state.connections)}


def main() -> None:
    logging.disable(logging.CRITICAL)
    artifact = Path(sys.argv[0]).resolve()
    result = {"test_id": "Q-L02", "artifact_sha256": sha256(artifact.read_bytes()).hexdigest()}
    try:
        require(Path(transport.__file__).resolve() == artifact / "app_engine/transport.py", "import_source")
        require(transport.VERSION == "1.0" and transport.EXTENSION == "app_engine.transport.context", "version")
        require(os.name == "posix" and hasattr(socket, "AF_UNIX"), "requires_unix_ipc")
        sys.addaudithook(only_local_ipc)
        details = asyncio.run(asyncio.wait_for(run(), 15))
        require({n for n in sys.modules if n.startswith("app_engine.")} == {"app_engine.transport"}, "imports")
    except Exception as error:
        result.update(status="FAIL", check=str(error) if isinstance(error, Failed) else "execution")
        print(json.dumps(result, sort_keys=True))
        raise SystemExit(1) from None
    packages = ("fastapi", "starlette", "uvicorn", "httpx", "httpcore", "h11", "anyio")
    result.update(details, status="PASS", python=platform.python_version(),
                  dependencies={item: version(item) for item in packages})
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
