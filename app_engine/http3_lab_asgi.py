"""ASGI ingress for the enrolled lab bridge's private, mutual-TLS listener.

The supervisor configures TLS 1.3, requires the matching edge certificate,
and disables Uvicorn proxy-header parsing on this listener. ASGI cannot
attest the TLS peer itself. Only install this adapter on that listener.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
from collections.abc import Mapping

from .request_limits import MANAGED_PROXY_ADMISSION, STATIC_DELIVERY, StaticDelivery
from .transport import EXTENSION, VERSION, ASGIApp, Message, Receive, Scope, Send

_MANAGED_REQUESTS_PER_IDENTITY = 16
_HEADER = b"x-app-engine-lab-context"
_STATIC = b"x-app-engine-lab-static"
_STRIP = frozenset({_HEADER, _STATIC, b"forwarded", b"x-real-ip", b"x-app-engine-mtls-proxy", b"early-data"})
_FIELDS = frozenset({"version", "generation", "request_id", "scheme", "authority", "client_ip"})
_STATIC_FIELDS = _FIELDS | {"static_read"}
_STATIC_PATH = re.compile(r"/apps/([a-z0-9][a-z0-9-]{0,62})/[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.(?:json|bin)")
_STATIC_HEADERS = frozenset({_HEADER, b"host", b"accept", b"user-agent", b"accept-encoding", b"connection"})
_ID = re.compile(r"[0-9a-f]{32}")
_ENVELOPE = re.compile(rb"[A-Za-z0-9_-]{1,1024}")
_AUTHORITY = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?")
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _ip(value: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if not isinstance(value, str) or "%" in value:
        raise ValueError("invalid address")
    return ipaddress.ip_address(value)


def _loopback(endpoint: object) -> bool:
    return isinstance(endpoint, (tuple, list)) and len(endpoint) == 2 and _ip(endpoint[0]).is_loopback


def _authority(value: str) -> bool:
    match = _AUTHORITY.fullmatch(value)
    if match is None:
        return False
    host, port = match.groups()
    if port is not None and not 1 <= int(port) <= 65535:
        return False
    if host.startswith("["):
        return isinstance(_ip(host[1:-1]), ipaddress.IPv6Address)
    domain = host.removesuffix(".")
    return len(domain) <= 253 and all(_LABEL.fullmatch(label) for label in domain.split("."))


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate envelope field")
    return fields


def _decode(raw: bytes, generation: str) -> dict[str, str]:
    if not _ENVELOPE.fullmatch(raw):
        raise ValueError("invalid envelope encoding")
    decoded = base64.b64decode(raw + b"=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    if base64.urlsafe_b64encode(decoded).rstrip(b"=") != raw:
        raise ValueError("noncanonical envelope")
    payload = json.loads(decoded.decode("ascii"), object_pairs_hook=_unique_fields)
    if not isinstance(payload, dict) or payload.keys() not in (_FIELDS, _STATIC_FIELDS):
        raise ValueError("invalid envelope fields")
    if not all(isinstance(value, str) for value in payload.values()):
        raise ValueError("invalid envelope values")
    if payload["version"] != VERSION or payload["generation"] != generation or payload["scheme"] != "https":
        raise ValueError("unexpected bridge identity")
    if not _ID.fullmatch(payload["request_id"]) or not _authority(payload["authority"]):
        raise ValueError("invalid request identity")
    return payload


def _static_request(scope: Scope, context: dict[str, str], headers: list[tuple[bytes, bytes]]) -> StaticDelivery:
    # These are policy hints from the authenticated, generation-bound edge.
    # Independently constrain them to bodyless, credential-free local reads.
    path = scope.get("path", "")
    match = _STATIC_PATH.fullmatch(path)
    fields = dict(headers)
    if (not match or context["static_read"] not in ("probe", "lease") or
            context["authority"].partition(":")[0] != match[1] + ".localhost" or
            not context["authority"].partition(":")[2] or not _ip(context["client_ip"]).is_loopback or
            scope.get("method") != "GET" or scope.get("raw_path") != path.encode("ascii") or
            scope.get("query_string") != b"" or len(fields) != len(headers) or
            not fields.keys() <= _STATIC_HEADERS or fields.get(b"connection", b"close").lower() != b"close" or
            fields.get(b"accept-encoding", b"identity") != b"identity"):
        raise ValueError("invalid static request")
    return StaticDelivery(reused=context["static_read"] == "lease")


def _static_send(send: Send, delivery: StaticDelivery, request_id: str) -> Send:
    async def checked(event: Message) -> None:
        if event["type"] in ("http.response.start", "http.response.trailers"):
            headers = [(k, v) for k, v in event.get("headers", ()) if k.lower() != _STATIC]
            if event["type"] == "http.response.start" and event["status"] == 200 and delivery.confirmed:
                headers.append((_STATIC, request_id.encode("ascii")))
            event = {**event, "headers": headers}
        await send(event)

    return checked


def _verified_scope(scope: Scope, generation: str, allow_static: bool = False) -> Scope:
    if scope.get("scheme") != "https" or not _loopback(scope.get("server")) or not _loopback(scope.get("client")):
        raise ValueError("bridge endpoint must be TLS on loopback")
    extensions = scope.get("extensions", {})
    if not isinstance(extensions, Mapping) or EXTENSION in extensions or STATIC_DELIVERY in scope:
        raise ValueError("bridge requires a single context producer")

    headers = [(key.lower(), value) for key, value in scope["headers"]]
    envelope = [value for key, value in headers if key == _HEADER]
    hosts = [value for key, value in headers if key == b"host"]
    if len(envelope) != 1 or len(hosts) != 1:
        raise ValueError("expected exactly one authority and envelope")
    context = _decode(envelope[0], generation)
    if hosts[0] != context["authority"].encode("ascii"):
        raise ValueError("authority does not match the edge request")
    if "static_read" in context:
        if not allow_static:
            raise ValueError("static delivery unavailable")
        scope = {**scope, STATIC_DELIVERY: _static_request(scope, context, headers)}
    return {
        **scope,
        "scheme": context["scheme"],
        # The envelope carries the client IP, not its source port.
        "client": (str(_ip(context["client_ip"])), 0),
        "headers": [
            (key, value) for key, value in headers if key not in _STRIP and not key.startswith(b"x-forwarded-")
        ],
        # mTLS authenticates the local edge. It says nothing about the browser's principal.
        "extensions": {**extensions, EXTENSION: {"version": VERSION, "request_id": context["request_id"]}},
    }


def authenticated_lab_app(app: ASGIApp, generation: str, *, allow_static: bool = False, file_response=None) -> ASGIApp:
    """Forward only well-formed requests from the configured, authenticated edge."""
    if not _ID.fullmatch(generation):
        raise ValueError("invalid lab generation")
    if file_response is not None and not allow_static:
        raise ValueError("file response requires verified static ingress")

    # Both protocols share this wrapper on one Uvicorn event loop. There are
    # no awaits between reading and updating a principal's active count.
    active_by_principal: dict[str, int] = {}

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        try:
            adapted = _verified_scope(scope, generation, allow_static)
        except ValueError:
            await send({"type": "http.response.start", "status": 400, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        admitted_principal: str | None = None

        def admit(principal: str) -> bool:
            nonlocal admitted_principal
            if admitted_principal is not None:
                return admitted_principal == principal
            count = active_by_principal.get(principal, 0)
            if count >= _MANAGED_REQUESTS_PER_IDENTITY:
                return False
            active_by_principal[principal] = count + 1
            admitted_principal = principal
            return True

        adapted[MANAGED_PROXY_ADMISSION] = admit
        if STATIC_DELIVERY in adapted:
            adapted[STATIC_DELIVERY].file_response = file_response
            send = _static_send(send, adapted[STATIC_DELIVERY], adapted["extensions"][EXTENSION]["request_id"])
        try:
            await app(adapted, receive, send)
        finally:
            if admitted_principal is not None:
                remaining = active_by_principal[admitted_principal] - 1
                if remaining:
                    active_by_principal[admitted_principal] = remaining
                else:
                    del active_by_principal[admitted_principal]

    return wrapped


def authenticated_mcp_app(app: ASGIApp, host: str) -> ASGIApp:
    """Limit the pinned nginx listener to MCP on its configured authority."""
    authority = host.encode("ascii")
    strip = (_STRIP - {b"x-app-engine-mtls-proxy"}) | {b"cookie"}

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return
        headers = [(name.lower(), value) for name, value in scope["headers"]]
        accepted = (
            scope.get("scheme") == "https"
            and scope.get("path") == "/api/mcp"
            and scope.get("raw_path", b"/api/mcp") == b"/api/mcp"
            and [value.lower() for key, value in headers if key == b"host"] == [authority]
        )
        if not accepted:
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await app({
            **scope,
            "headers": [
                (key, value) for key, value in headers if key not in strip and not key.startswith(b"x-forwarded-")
            ],
        }, receive, send)

    return wrapped
