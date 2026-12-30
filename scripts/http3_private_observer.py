"""Test-process observer for two real private HTTP/1.1 listeners. Never installed by the launcher."""
from __future__ import annotations

import json
import os
import re
import runpy
import socket
import ssl
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

HOST = "127.0.0.1"
HYBRID = "X25519MLKEM768"
CIPHERS = {"TLS_AES_128_GCM_SHA256", "TLS_AES_256_GCM_SHA384", "TLS_CHACHA20_POLY1305_SHA256"}
MAX_ROWS = 32


def negotiated(tls: ssl.SSLObject | ssl.SSLSocket, role: str, *, strict: bool) -> dict:
    """Emit only allowlisted public data. No subject, endpoint, certificate or session bytes."""
    if (tls.version() != "TLSv1.3" or tls.session_reused or tls.context.verify_mode != ssl.CERT_REQUIRED
            or tls.context.num_tickets != 0 or not tls.getpeercert(binary_form=True)):
        raise ValueError("unverified or resumed private connection")
    alpn, group, cipher = tls.selected_alpn_protocol(), tls.group(), tls.cipher()[0]
    if group == "x25519":
        group = "X25519"
    if (role not in {"edge", "gateway"} or alpn not in {None, "http/1.1"} or cipher not in CIPHERS
            or group not in ({HYBRID} if strict else {HYBRID, "X25519"})):
        raise ValueError("unexpected private transport metadata")
    signatures = {"client": tls.client_sigalg(), "server": tls.server_sigalg()}
    expected = "ecdsa_secp256r1_sha256" if role == "edge" else "rsa_pss_rsae_sha256"
    if any(name != expected for name in signatures.values()):
        raise ValueError("unexpected certificate authentication algorithm")
    return {"role": role, "tls": tls.version(), "alpn": alpn, "group": group, "cipher": cipher,
            "authentication": signatures, "mtls": True, "resumed": False}


def challenge(context, role, name, ca, cert, key, *, strict):
    """Offer only one group on a socket pair using the exact listener SSLContext.

    Keep failures on the server side distinguishable. EOF, timeouts, wrong
    credentials and unrelated provider errors cannot satisfy a group refusal.
    """
    def serve(sock):
        try:
            with context.wrap_socket(sock, server_side=True) as tls:
                row = negotiated(tls, role, strict=strict)
                tls.sendall(b".")
                return row
        except ssl.SSLError as error:
            return error.reason

    results = {}
    for group in (HYBRID, "X25519"):
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(cadata=ca)
        client.load_cert_chain(cert, key)
        client.set_alpn_protocols(["http/1.1"])
        client.set_groups(group)
        refusing = strict and group == "X25519"
        left, right = socket.socketpair()
        with left, right, ThreadPoolExecutor(max_workers=1) as pool:
            left.settimeout(2)
            right.settimeout(2)
            response = pool.submit(serve, left)
            try:
                with client.wrap_socket(right, server_hostname=name) as tls:
                    if (refusing or tls.recv(1) != b"." or tls.version() != "TLSv1.3" or tls.session_reused
                            or tls.group().upper() != group or tls.selected_alpn_protocol() != "http/1.1"):
                        raise ValueError("unexpected private client result")
                    cipher = tls.cipher()[0]
            except ssl.SSLError:
                if not refusing:
                    raise
            row = response.result(3)
        if refusing:
            if not isinstance(row, str) or row not in {"NO_SUITABLE_KEY_SHARE", "NO_SHARED_GROUP"}:
                raise ValueError("missing private group refusal")
            results[group] = {"rejected": row}
        elif not isinstance(row, dict) or (row["group"], row["alpn"], row["cipher"]) != (group, "http/1.1", cipher):
            raise ValueError("private client and server disagreed")
        else:
            results[group] = row
    return results


def instrument_contexts(target, strict):
    from app_engine import http3_lab

    backhaul = http3_lab._backhaul_credentials
    mcp = http3_lab._mcp_backhaul_context

    def edge(directory, *args, **kwargs):
        credentials = backhaul(directory, *args, **kwargs)
        # Temporary key material belongs only to this synthetic generation.
        with tempfile.NamedTemporaryFile(dir=directory) as cert, tempfile.NamedTemporaryFile(dir=directory) as key:
            cert.write(credentials.client_cert_pem.encode("ascii"))
            key.write(credentials.client_key_pem.encode("ascii"))
            cert.flush()
            key.flush()
            rows = challenge(credentials.server_context, "edge", HOST, credentials.server_ca_pem,
                             cert.name, key.name, strict=strict)
        (target / "edge-controls.json").write_text(json.dumps(rows))
        return credentials

    def gateway(settings, profile):
        context = mcp(settings, profile)
        rows = challenge(context, "gateway", "mcp-backhaul.localhost", settings.cert.read_text(),
                         settings.client_cert, settings.client_cert.with_suffix(".key"), strict=strict)
        (target / "gateway-controls.json").write_text(json.dumps(rows))
        return context

    http3_lab._backhaul_credentials = edge
    http3_lab._mcp_backhaul_context = gateway


def run() -> None:
    """Run the ordinary engine in a disposable child with a request-bound SSLObject observer."""
    from uvicorn.protocols.http import auto
    from uvicorn.protocols.http.h11_impl import H11Protocol

    env = os.environ
    if (env["APP_ENGINE_HOST"] != HOST or env["APP_ENGINE_TRANSPORT_PROFILE"] != "go-lab"
            or auto.AutoHTTPProtocol is not H11Protocol):
        raise ValueError("requires the isolated H11 lab")
    strict = env["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required"
    gateway = int(env["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"])
    gateway_leaf = ssl.PEM_cert_to_DER_cert(Path(env["APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE"]).read_text())
    authorities = {"edge": urlsplit(env["APP_ENGINE_PUBLIC_ORIGIN"]).netloc.encode("ascii"),
                   "gateway": urlsplit(env["APP_ENGINE_MCP_URL"]).hostname.encode("ascii")}
    target = Path(env["APP_ENGINE_STATE_DIR"]) / "tls-events.jsonl"
    count = 0

    def record(event):
        nonlocal count
        if count >= MAX_ROWS:
            raise ValueError("excessive private observations")
        count += 1
        with target.open("a", encoding="ascii") as out:
            out.write(json.dumps(event) + "\n")

    class ObservedH11(H11Protocol):
        def connection_made(self, transport):
            super().connection_made(transport)
            application = self.app

            async def observe(scope, receive, send):
                is_gateway = self.server[1] == gateway
                # Ignore the supervisor's readiness request and unrelated traffic.
                if not is_gateway and scope["query_string"] != b"tls-policy":
                    return await application(scope, receive, send)
                role = "gateway" if is_gateway else "edge"
                # Record entry first. A rejected observer or interrupted response
                # must never count as a successful no-dispatch negative control.
                record({"entered": role})
                expected = ("POST", "/api/mcp") if is_gateway else ("GET", "/api/engine")
                tls = transport.get_extra_info("ssl_object")
                hosts = [v for k, v in scope["headers"] if k == b"host"]
                if (self.client[0] != HOST or self.server[0] != HOST or scope["scheme"] != "https"
                        or (scope["method"], scope["path"]) != expected or scope["http_version"] not in {"1.0", "1.1"}
                        or hosts != [authorities[role]]
                        or is_gateway != (tls.getpeercert(binary_form=True) == gateway_leaf)):
                    raise ValueError("unexpected role or route")
                if not is_gateway:
                    subjects = [v for rdn in tls.getpeercert()["subject"] for k, v in rdn if k == "commonName"]
                    if len(subjects) != 1 or not re.fullmatch(r"App Engine lab edge [a-f0-9]{32}", subjects[0]):
                        raise ValueError("unexpected private edge role")
                row = negotiated(tls, role, strict=strict)

                async def capture(event):
                    if event["type"] == "http.response.start":
                        status = event["status"]
                        if status not in (200, 401):
                            raise ValueError("unexpected private response")
                        record(dict(row, http=scope["http_version"], status=status))
                    await send(event)

                await application(scope, receive, capture)

            self.app = observe

    # Only this verification subprocess imports the instrumented protocol.
    instrument_contexts(target.parent, strict)
    auto.AutoHTTPProtocol = ObservedH11
    runpy.run_path("engine.py", run_name="__main__")
