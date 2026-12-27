"""Linux-only span and loop observer. Installed by the private lab wrapper only."""
import asyncio
import contextvars
import json
import time
from contextlib import contextmanager

HEADER = b"x-lab-dispatch-ns"
CURRENT = contextvars.ContextVar("lab_measurement", default=None)
STEP = 20_000_000


@contextmanager
def upstream():
    span = CURRENT.get()
    if span is not None:
        if span[1]:
            raise RuntimeError("unexpected second managed exchange")
        span[1] = time.monotonic_ns()
    try:
        yield
    finally:
        if span is not None:
            span[2] = time.monotonic_ns()


def instrument(app, pulse=None, *, timing=True):
    async def measured(scope, receive, send):
        if pulse is not None:
            pulse.start()
        if scope["type"] != "http":
            return await app(scope, receive, send)
        path = scope["path"]
        record = (timing and path.startswith("/api/app-engine/sessions/")
                  and path.endswith(("/proxy/short", "/proxy/upload")))
        span = [time.monotonic_ns(), 0, 0] if record else None
        token = CURRENT.set(span)

        async def stamped(msg):
            if msg["type"] == "http.response.start":
                headers = [(k, v) for k, v in msg.get("headers", []) if k.lower() != HEADER]
                if span and span[2] and msg["status"] == 200:
                    stamps = [*span, time.monotonic_ns()]
                    headers.append((HEADER, ",".join(map(str, stamps)).encode("ascii")))
                msg = {**msg, "headers": headers}
            await send(msg)

        try:
            return await app(scope, receive, stamped)
        finally:
            CURRENT.reset(token)

    return measured


class Pulse:
    """A delayed callback contributes one observation, never a spurious burst."""

    def __init__(self, target):
        self.output = target.open("x")
        self.handle = None

    def start(self):
        if self.handle is None:
            self.loop = asyncio.get_running_loop()
            self.due = time.monotonic_ns() + STEP
            self.handle = self.loop.call_later(STEP / 1e9, self.tick)

    def tick(self):
        now = time.monotonic_ns()
        late = max(now - self.due, 0)
        self.output.write(json.dumps([now, late, time.thread_time_ns()]) + "\n")
        self.due += (1 + late // STEP) * STEP
        self.handle = self.loop.call_later(max(0, self.due - time.monotonic_ns()) / 1e9, self.tick)

    def close(self):
        if self.handle is not None:
            self.handle.cancel()
        self.output.close()


def install(root, *, timing):
    import atexit

    from app_engine import http3_lab_asgi

    pulse = Pulse(root / "dispatch-loop.jsonl")
    atexit.register(pulse.close)
    original = http3_lab_asgi.authenticated_lab_app

    def factory(app, generation):
        return instrument(original(app, generation), pulse, timing=timing)

    http3_lab_asgi.authenticated_lab_app = factory
