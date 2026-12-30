"""Provider-neutral ASGI context and exchange observations for HTTP scopes."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from time import monotonic_ns
from typing import Any, Literal
from uuid import uuid4

EXTENSION = "app_engine.transport.context"
VERSION = "1.0"
CAPABILITIES = frozenset({"connection-id", "stream-id", "verified-peer", "exchange-deadline"})
_VERSION = re.compile(r"(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})")
_IDENTIFIER = re.compile(r"[ -~]{1,128}")
_log = logging.getLogger(__name__)

Scope = dict[str, Any]
Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]
Outcome = Literal["terminal_send_returned", "peer_lost", "cancelled", "application_error", "unknown"]


class InvalidTransportContext(ValueError):
    """The configured adapter supplied malformed or conflicting context."""


class UnsupportedContextVersion(ValueError):
    """The producer's context major version is unsupported."""


@dataclass(frozen=True, slots=True)
class VerifiedPeerV1:
    principal_id: str
    issuer_id: str
    provenance: Literal["terminator", "authenticated_bridge"]


@dataclass(frozen=True, slots=True)
class RequestContextV1:
    version: str
    request_id: str
    connection_id: str | None
    stream_id: str | None
    verified_peer: VerifiedPeerV1 | None
    deadline_monotonic_ns: int | None
    capabilities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExchangeObservation:
    request_id: str
    active_at_start: int
    started_ns: int
    response_started_ns: int | None
    first_body_ns: int | None
    finished_ns: int
    request_body_bytes: int
    response_body_bytes: int | None
    outcome: Outcome


def _identifier(value: object, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise InvalidTransportContext("invalid transport identifier")
    return value


def _peer(value: object) -> VerifiedPeerV1 | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or value.get("provenance") not in ("terminator", "authenticated_bridge"):
        raise InvalidTransportContext("invalid transport peer provenance")
    principal = _identifier(value.get("principal_id"))
    issuer = _identifier(value.get("issuer_id"))
    return VerifiedPeerV1(principal, issuer, value["provenance"])


def read_context(scope: Scope) -> RequestContextV1 | None:
    """Read the configured producer's extension without consulting request data."""
    extensions = scope.get("extensions", {})
    if not isinstance(extensions, Mapping):
        raise InvalidTransportContext("invalid ASGI extensions mapping")
    if EXTENSION not in extensions:
        return None
    payload = extensions[EXTENSION]
    if not isinstance(payload, Mapping):
        raise InvalidTransportContext("invalid transport context mapping")
    version = payload.get("version")
    version_match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    if version_match is None:
        raise InvalidTransportContext("invalid transport context version")
    if version_match[1] != "1":
        raise UnsupportedContextVersion("unsupported transport context major version")

    supplied = payload.get("capabilities", [])
    if not isinstance(supplied, list) or any(not isinstance(name, str) for name in supplied):
        raise InvalidTransportContext("invalid transport capability list")
    capabilities = tuple(name for name in supplied if name in CAPABILITIES)
    declared = set(capabilities)
    if len(declared) != len(capabilities) or ("stream-id" in declared and "connection-id" not in declared):
        raise InvalidTransportContext("inconsistent transport capabilities")

    request_id = _identifier(payload.get("request_id"))
    connection_id = _identifier(payload.get("connection_id"), optional=True)
    stream_id = _identifier(payload.get("stream_id"), optional=True)
    peer = _peer(payload.get("verified_peer"))
    deadline = payload.get("deadline_monotonic_ns")
    if deadline is not None and (type(deadline) is not int or deadline <= 0):
        raise InvalidTransportContext("invalid transport deadline")
    if stream_id is not None and connection_id is None:
        raise InvalidTransportContext("stream identity requires connection identity")
    for capability, value in zip(("connection-id", "stream-id", "verified-peer", "exchange-deadline"),
                                 (connection_id, stream_id, peer, deadline), strict=True):
        if value is not None and capability not in declared:
            raise InvalidTransportContext("transport field is present without its capability")
    return RequestContextV1(version, request_id, connection_id, stream_id, peer, deadline, capabilities)


class ObservedExchange:
    """Account for one scope with the same outcome semantics at every ingress."""
    def __init__(self, request_id: str, active: int, scope: Scope, receive: Receive, send: Send):
        self.request_id = request_id
        self.active = active
        self.asgi_spec = scope.get("asgi", {}).get("spec_version", "2.0")
        self.extensions = scope.get("extensions", {})
        self.started_ns = monotonic_ns()
        self.response_started_ns: int | None = None
        self.first_body_ns: int | None = None
        self.request_bytes = 0
        self.response_bytes: int | None = 0
        self.outcome: Outcome | None = None
        self.trailers_expected = False
        self.pending_terminal_sends = 0
        self._receive = receive
        self._send = send

    async def run(self, app: ASGIApp, scope: Scope) -> None:
        try:
            await app(scope, self.receive, self.send)
        except asyncio.CancelledError:
            if self.outcome is None:
                self.outcome = "cancelled"
            raise
        except Exception:
            if self.outcome is None:
                self.outcome = "application_error"
            raise

    async def receive(self) -> Message:
        message = await self._receive()
        if message["type"] == "http.request":
            self.request_bytes += len(message.get("body", b""))
        elif message["type"] == "http.disconnect" and self.outcome is None:
            self.outcome = "unknown" if self.pending_terminal_sends else "peer_lost"
        return message

    async def send(self, message: Message) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            self.trailers_expected = message.get("trailers", False)
        file_send = kind in ("http.response.pathsend", "http.response.zerocopysend") and kind in self.extensions
        body_send = kind == "http.response.body" or file_send
        terminal = (
            kind == "http.response.trailers" and kind in self.extensions and not message.get("more_trailers", False)
            or body_send and not self.trailers_expected and not message.get("more_body", False)
        )
        self.pending_terminal_sends += terminal
        try:
            await self._send(message)
        except OSError:
            spec = _VERSION.fullmatch(self.asgi_spec)
            if self.outcome is None:
                self.outcome = "unknown"
            if self.outcome == "unknown" and spec and (int(spec[1]), int(spec[2])) >= (2, 4):
                self.outcome = "peer_lost"
            raise
        finally:
            self.pending_terminal_sends -= terminal
        if terminal and self.outcome is None:
            self.outcome = "terminal_send_returned"
        if kind == "http.response.start":
            self.response_started_ns = monotonic_ns()
        if file_send:
            self.response_bytes = None
        if body_send:
            length = len(message.get("body", b""))
            if self.response_bytes is not None:
                self.response_bytes += length
            if self.first_body_ns is None and (length or file_send):
                self.first_body_ns = monotonic_ns()

    def receipt(self) -> ExchangeObservation:
        return ExchangeObservation(self.request_id, self.active, self.started_ns, self.response_started_ns,
                                   self.first_body_ns, monotonic_ns(), self.request_bytes, self.response_bytes,
                                   self.outcome or "unknown")


def wrap_asgi(app: ASGIApp, *, observe: Callable[[ExchangeObservation], None] | None = None) -> ASGIApp:
    """Add Phase 1 context without changing ASGI messages or application policy."""
    active: dict[asyncio.AbstractEventLoop, int] = {}

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        extensions = scope.get("extensions", {})
        if not isinstance(extensions, Mapping) or EXTENSION in extensions:
            raise InvalidTransportContext("the Phase 1 adapter requires one context producer")
        request_id = uuid4().hex
        adapted = {**scope, "extensions": {**extensions, EXTENSION: {"version": VERSION, "request_id": request_id}}}
        if observe is None:
            await app(adapted, receive, send)
            return
        loop = asyncio.get_running_loop()
        count = active.get(loop, 0) + 1
        exchange = ObservedExchange(request_id, count, scope, receive, send)
        active[loop] = count
        try:
            await exchange.run(app, adapted)
        finally:
            if active[loop] == 1:
                del active[loop]
            else:
                active[loop] -= 1
            try:
                observe(exchange.receipt())
            except Exception:  # noqa: BLE001 — optional observation cannot break the exchange
                _log.warning("ASGI exchange observer failed")

    return wrapped
