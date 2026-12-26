"""Synthetic loopback backend copied to server.py by the transport benchmark."""

import asyncio
import hashlib
import json
import os
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Annotated, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

ProbeState = Literal["streaming", "completed", "cancelled"]
PROBE_CAPACITY = 256


@dataclass
class Probe:
    state: ProbeState = "streaming"
    event_count: int = 0
    observed_ns: int = field(default_factory=time.monotonic_ns)

    def emitted(self) -> None:
        self.event_count += 1
        self.observed_ns = time.monotonic_ns()

    def finish(self, state: ProbeState) -> None:
        self.state = state
        self.observed_ns = time.monotonic_ns()


# Routes and the generator mutate probe state without awaiting on one event loop.
probes: dict[str, Probe] = {}


def open_probe(token: str) -> Probe:
    if token in probes:
        raise HTTPException(status_code=409, detail="Probe token already exists")
    if len(probes) == PROBE_CAPACITY:
        expired = next((key for key, value in probes.items() if value.state != "streaming"), None)
        if expired is None:
            raise HTTPException(status_code=503, detail="Probe capacity reached")
        del probes[expired]
    receipt = Probe()
    probes[token] = receipt
    return receipt


@app.get("/health")
async def health() -> dict[str, bool | int]:
    return {"ok": True, "pid": os.getpid()}


@app.get("/short")
async def short(request: Request, response: Response) -> dict[str, bool]:
    if request.headers.get("X-AE-Ingress-Trace") == "1":
        response.headers["X-AE-App-Entered-Ns"] = str(time.time_ns())
    return {"ok": True}


@app.post("/upload")
async def upload(request: Request) -> dict[str, int | str]:
    digest = hashlib.sha256()
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        digest.update(chunk)
    return {"bytes": size, "sha256": digest.hexdigest()}


class ToolInput(BaseModel):
    text: str


@app.post("/tool")
async def tool(body: ToolInput) -> dict[str, str]:
    return {"echo": body.text}


async def event_body(
    count: int, interval_ms: int, event_bytes: int, receipt: Probe | None, parts=None
) -> AsyncGenerator[str, None]:
    payload = json.dumps("x" * event_bytes) if parts is None else None
    completed = False
    try:
        for index in range(count):
            if index:
                await asyncio.sleep(interval_ms / 1000)
            if parts is None:
                yield f'data: {{"index": {index}, "payload": {payload}}}\n\n'
            else:
                async for part in parts(index, event_bytes, receipt):
                    yield part
            if receipt is not None:
                receipt.emitted()
        completed = True
    finally:
        if receipt is not None:
            receipt.finish("completed" if completed else "cancelled")


class EventStream(StreamingResponse):
    def __init__(self, body: AsyncGenerator[str, None], receipt: Probe | None) -> None:
        super().__init__(body, media_type="text/event-stream")
        self.events = body
        self.receipt = receipt

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            # Close the generator even when disconnect interrupts the response send.
            async with aclosing(self.events):
                await super().__call__(scope, receive, send)
        except ClientDisconnect:
            pass
        finally:
            # The generator's finally block never runs if it was closed before iteration.
            if self.receipt is not None and self.receipt.state == "streaming":
                self.receipt.finish("cancelled")


@app.get("/events")
async def events(
    request: Request,
    count: Annotated[int, Query(ge=1, le=200)],
    interval_ms: Annotated[int, Query(ge=0, le=200)],
    event_bytes: Annotated[int, Query(ge=0, le=65_536)],
    probe: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_-]{1,64}$")] = None,
) -> StreamingResponse:
    receipt = open_probe(probe) if probe is not None else None
    body = event_body(count, interval_ms, event_bytes, receipt, request.scope.get("lab.event_parts"))
    return EventStream(body, receipt)


@app.get("/probe/{token}")
async def read_probe(token: str) -> Probe:
    receipt = probes.get(token)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Unknown probe")
    return receipt


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["PORT"]), access_log=False)
