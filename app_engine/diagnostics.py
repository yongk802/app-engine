"""Optional bounded, owner-side transport and execution observations.

One collector per standalone server, mutated only on its serving event loop.
There is no request-path logging, body retention or network exporter.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import queue
import re
import secrets
import sys
import threading
from collections import Counter, deque
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic_ns
from uuid import uuid4

from .contracts import RuntimeEvent, RuntimeState
from .transport import ASGIApp, ObservedExchange, read_context
from .transport_logging import route_family

_SCHEMA = "app-engine.diagnostics.v1"
_ID = re.compile("[a-f0-9]{32}")
_SAMPLES = 32
_WRITES = frozenset(("prepared", "cancelled", "committed", "stale", "unknown", "reused", "full"))
_EVENTS = frozenset(s.value for s in RuntimeState) | {"write_" + state for state in _WRITES}
_HTTP = frozenset(("1.0", "1.1", "2", "3"))
_FINAL = frozenset(("stopped", "failed"))


def _log_fd() -> int:
    return os.dup(sys.stderr.fileno())


class _LifecycleOutput:
    """One best-effort writer for a server's three lifespan log records."""

    def __init__(self) -> None:
        self.queue = queue.Queue(maxsize=4)
        self.worker = threading.Thread(target=self._write, daemon=True, name="app-engine-operator-log")
        try:
            self.worker.start()
        except RuntimeError:
            pass  # Never block a startup or cleanup on optional logging.

    def _write(self):
        try:
            fd = _log_fd()
        except (AttributeError, OSError, ValueError):
            return
        try:
            # No shared Python stream locks or blocking calls on the event loop.
            while True:
                item = self.queue.get()
                if item is None:
                    return
                view = memoryview(item)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        return
                    view = view[written:]
        except OSError:
            pass
        finally:
            os.close(fd)

    def submit(self, message: bytes | None):
        if message is not None and self.queue.qsize() >= 3:
            return  # Leave one slot for the sentinel even on broken lifespan sequences.
        try:
            self.queue.put_nowait(message)
        except queue.Full:
            pass

    async def finish(self):
        self.submit(None)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 0.1
        while self.worker.is_alive():
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.002, remaining))


@dataclass(slots=True)
class _Span:
    signals: Signals
    request_id: str
    active: bool = True


_current: ContextVar[_Span | None] = ContextVar("app_engine_diagnostic_span", default=None)


def record_write(execution_id: str | None, outcome: str) -> None:
    """Expose no ledger keys, caller identities, arguments, revisions or results."""
    span = _current.get()
    if span is not None and span.active and outcome in _WRITES:
        span.signals.observe("write_" + outcome, execution_id)


def configured_signals(env) -> Signals | None:
    flag = env.get("APP_ENGINE_TRANSPORT_DIAGNOSTICS", "0")
    if flag not in ("0", "1"):
        raise SystemExit("app-engine: APP_ENGINE_TRANSPORT_DIAGNOSTICS must be 0 or 1")
    return Signals() if flag == "1" else None


class _TimedExchange(ObservedExchange):
    status: int | None = None
    max_send_ns = 0

    async def send(self, message):
        start = monotonic_ns()
        try:
            await super().send(message)
        finally:
            self.max_send_ns = max(self.max_send_ns, monotonic_ns() - start)
        if message["type"] == "http.response.start":
            status = message.get("status")
            if type(status) is int and 100 <= status <= 599:
                self.status = status


def _request_id(scope, ingress: str) -> str:
    # The only configured producers are the ASGI adapter and the authenticated
    # lab listener. Direct requests and the separate nginx hop always get new IDs.
    if ingress in ("edge", "asgi"):
        context = read_context(scope)
        if context is not None and _ID.fullmatch(context.request_id):
            return context.request_id
    return uuid4().hex


def _time_us(start_ns: int, end_ns: int | None) -> int | None:
    return None if end_ns is None else (end_ns - start_ns) // 1000


class Signals:
    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._traces: deque[dict] = deque(maxlen=_SAMPLES)
        self._executions: deque[dict] = deque(maxlen=_SAMPLES)
        self._counts = {metric: Counter() for metric in ("route", "http", "ingress", "outcome", "status", "event")}
        self.active = self.peak = self.completed = self.limited = self.failures = self.reaped = 0
        self.recovery_attempts = self.incomplete = 0
        self.phase = "starting"

    def runtime_event(self, event: RuntimeEvent) -> None:
        if isinstance(event.state, RuntimeState):
            self.observe(event.state.value, event.launch_id)

    def observe(self, event: str, identity: str | None) -> None:
        if event not in _EVENTS:
            return
        # Never use a launch handle or a write receipt itself as a trace label.
        tag = None
        if isinstance(identity, str) and _ID.fullmatch(identity):
            tag = hashlib.blake2s(identity.encode("ascii"), key=self._key, digest_size=16).hexdigest()
        span = _current.get()
        request_id = span.request_id if span and span.active and span.signals is self else None
        self._executions.append({"request_id": request_id, "execution": tag, "event": event})
        self._counts["event"][event] += 1

    def snapshot(self, *, traces: bool = True) -> dict:
        data = {"schema": _SCHEMA, "phase": self.phase,
                "cleanup": {"recovery_attempts": self.recovery_attempts, "incomplete_launches": self.incomplete},
                "reports": {"active": self.active, "peak": self.peak, "completed": self.completed,
                            "limited": self.limited, "failures": self.failures, "reaped": self.reaped},
                **{"by_" + name: dict(counts) for name, counts in self._counts.items()}}
        if traces:
            data.update(traces=list(self._traces), executions=list(self._executions))
        return data

    def _emit(self, output: _LifecycleOutput, phase: str) -> None:
        self.phase = phase
        record = json.dumps(self.snapshot(traces=phase in _FINAL), separators=(",", ":"))
        output.submit(("app-engine diagnostics " + record + "\n").encode("ascii"))

    async def _lifespan(self, app, scope, receive, send):
        output = _LifecycleOutput()
        closing = False

        async def read():
            message = await receive()
            if message["type"] == "lifespan.shutdown":
                self._emit(output, "draining")
            return message

        async def response(message):
            nonlocal closing
            phase = {"lifespan.startup.complete": "runtime_ready", "lifespan.startup.failed": "failed",
                     "lifespan.shutdown.complete": "stopped", "lifespan.shutdown.failed": "failed"}.get(message["type"])
            if phase in _FINAL and not closing:
                # Uvicorn may re-raise SIGTERM as soon as send wakes it. Drain
                # the application's final record under the same 100 ms budget.
                self._emit(output, phase)
                closing = True
                await output.finish()
            await send(message)
            if phase == "runtime_ready" and not closing:
                self._emit(output, phase)

        try:
            await app(scope, read, response)
        finally:
            if not closing:
                self._emit(output, "failed")
                await output.finish()

    def _finish(self, exchange: _TimedExchange, meta: dict, failed: bool) -> None:
        row = exchange.receipt()
        status = exchange.status
        self.completed += 1
        self.limited += int(status in (429, 503))
        self.failures += int(failed or (status is not None and status >= 500))
        for key, value in (("ingress", meta["ingress"]), ("route", meta["route"]), ("http", meta["asgi_http"]),
                           ("outcome", row.outcome), ("status", str(status // 100) + "xx" if status else "unknown")):
            self._counts[key][value] += 1
        self._traces.append({
            **meta, "request_id": row.request_id, "outcome": row.outcome,
            "status": status, "raised": failed, "active": row.active_at_start,
            "duration_us": _time_us(row.started_ns, row.finished_ns),
            "response_start_us": _time_us(row.started_ns, row.response_started_ns),
            "first_body_us": _time_us(row.started_ns, row.first_body_ns),
            "max_send_us": exchange.max_send_ns // 1000,
            "request_bytes": row.request_body_bytes, "response_bytes": row.response_body_bytes,
        })

    def wrap(self, app: ASGIApp, ingress: str) -> ASGIApp:
        if ingress not in ("direct", "asgi", "edge", "gateway"):
            raise ValueError("invalid diagnostic ingress")

        async def wrapped(scope, receive, send):
            if scope["type"] == "lifespan":
                return await self._lifespan(app, scope, receive, send)
            if scope["type"] != "http":
                return await app(scope, receive, send)
            protocol = scope.get("http_version")
            meta = {"ingress": ingress, "route": route_family(scope.get("path", "")),
                    "asgi_http": protocol if protocol in _HTTP else "unknown"}
            span = _Span(self, _request_id(scope, ingress))
            exchange = _TimedExchange(span.request_id, self.active + 1, scope, receive, send)
            token = _current.set(span)
            self.active += 1
            self.peak = max(self.peak, self.active)
            failed = False
            try:
                await exchange.run(app, scope)
            except Exception:
                failed = True
                raise
            finally:
                span.active = False
                _current.reset(token)
                self.active -= 1
                self._finish(exchange, meta, failed)

        return wrapped
