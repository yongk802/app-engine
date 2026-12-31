"""Supervise the opt-in Go HTTP/3 lab edge and its authenticated local backend."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import os
import secrets
import signal
import socket
import ssl
import tempfile
from collections.abc import AsyncIterator, Generator
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from starlette.types import ASGIApp

from .http3_lab_settings import COMPATIBILITY, HYBRID_REQUIRED, MCPBackhaul
from .http3_private_tcp import PrivateListener

_LOOPBACK = "127.0.0.1"
_CONTROL_MAX = 65_536
_READY_MAX = 1_024
_STARTUP_SECONDS = 10
_STOP_SECONDS = 1


@dataclass(frozen=True)
class _Backhaul:
    server_context: ssl.SSLContext
    server_ca_pem: str
    client_cert_pem: str
    client_key_pem: str


def _issue_role(generation: str, role: str, usage: x509.ObjectIdentifier) -> tuple[str, str, str]:
    """Issue one leaf from a role-specific CA scoped to this launch."""
    issuer_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"App Engine lab {role} CA {generation}")])
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"App Engine lab {role} {generation}")])
    now = datetime.now(timezone.utc)
    common = (
        x509.CertificateBuilder()
        .issuer_name(issuer)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
    )
    issuer_id = x509.SubjectKeyIdentifier.from_public_key(issuer_key.public_key())
    ca = (
        common.subject_name(issuer)
        .public_key(issuer_key.public_key())
        .serial_number(x509.random_serial_number())
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(issuer_id, critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=False, encipher_only=None, decipher_only=None,
            ),
            critical=True,
        )
        .sign(issuer_key, hashes.SHA256())
    )
    leaf = (
        common.subject_name(subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(issuer_id), critical=False)
        .add_extension(x509.ExtendedKeyUsage([usage]), critical=True)
    )
    if usage == ExtendedKeyUsageOID.SERVER_AUTH:
        leaf = leaf.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address(_LOOPBACK))]),
            critical=False,
        )
    encoding = serialization.Encoding.PEM
    key_pem = leaf_key.private_bytes(
        encoding, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    return (
        ca.public_bytes(encoding).decode("ascii"),
        leaf.sign(issuer_key, hashes.SHA256()).public_bytes(encoding).decode("ascii"),
        key_pem.decode("ascii"),
    )


def _write_private(path: Path, value: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as target:
        target.write(value)


def _backhaul_context(tls_profile: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    if tls_profile == HYBRID_REQUIRED:
        set_groups = getattr(context, "set_groups", None)
        message = "app-engine: hybrid-required needs Python/OpenSSL with SSLContext.set_groups and X25519MLKEM768"
        if not callable(set_groups):
            raise SystemExit(message)
        try:
            set_groups("X25519MLKEM768")
        except (ValueError, ssl.SSLError, NotImplementedError):
            raise SystemExit(message) from None
    elif tls_profile != COMPATIBILITY:
        raise ValueError("invalid Go lab TLS profile")
    context.verify_mode = ssl.CERT_REQUIRED
    context.options |= ssl.OP_NO_TICKET
    context.num_tickets = 0
    context.set_alpn_protocols(["http/1.1"])
    return context


def _backhaul_credentials(
    directory: Path, generation: str, *, tls_profile: str = COMPATIBILITY,
) -> _Backhaul:
    context = _backhaul_context(tls_profile)
    server_ca, server_cert, server_key = _issue_role(generation, "backend", ExtendedKeyUsageOID.SERVER_AUTH)
    client_ca, client_cert, client_key = _issue_role(generation, "edge", ExtendedKeyUsageOID.CLIENT_AUTH)
    server_chain_path, server_key_path = directory / "backend.pem", directory / "backend.key"
    _write_private(server_chain_path, server_cert)
    _write_private(server_key_path, server_key)
    context.load_verify_locations(cadata=client_ca)
    context.load_cert_chain(server_chain_path, server_key_path)
    server_chain_path.unlink()
    server_key_path.unlink()
    return _Backhaul(context, server_ca, client_cert, client_key)


def _mcp_backhaul_context(settings: MCPBackhaul, tls_profile: str) -> ssl.SSLContext:
    context = _backhaul_context(tls_profile)
    try:
        pem = settings.client_cert.read_text(encoding="ascii")
        (leaf,) = x509.load_pem_x509_certificates(pem.encode("ascii"))
        constraints = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value
        usages = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if constraints.ca or list(usages) != [ExtendedKeyUsageOID.CLIENT_AUTH]:
            raise ValueError("the pinned certificate must be a dedicated client leaf")
        # Trust this one leaf as the chain endpoint, including when it was
        # issued by a CA. The issuer itself is never loaded on this listener.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        context.load_verify_locations(cadata=leaf.public_bytes(serialization.Encoding.PEM).decode("ascii"))
        context.load_cert_chain(settings.cert, settings.key, password="")
    except (OSError, ValueError, x509.ExtensionNotFound):
        raise SystemExit("app-engine: invalid MCP backhaul TLS files or gateway client leaf") from None
    return context


def _read_ready(
    raw: bytes, generation: str, port: int, udp: bool, *, tls_profile: str = COMPATIBILITY,
) -> int:
    error = "Go lab edge readiness record was refused"
    if not raw.endswith(b"\n") or len(raw) > _READY_MAX:
        raise RuntimeError(error)
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RuntimeError(error) from None
    fields = {"version", "generation", "state", "port", "udp"}
    if tls_profile == HYBRID_REQUIRED:
        fields.add("tls_profile")
    if not isinstance(record, dict) or set(record) != fields:
        raise RuntimeError(error)
    if tls_profile == HYBRID_REQUIRED and record["tls_profile"] != HYBRID_REQUIRED:
        raise RuntimeError("Go lab edge readiness did not confirm the hybrid-required TLS profile")
    bound = record["port"]
    if (
        type(record["version"]) is not int or record["version"] != 1
        or record["generation"] != generation or record["state"] != "ready"
        or record["udp"] is not udp or type(bound) is not int
        or not 0 < bound <= 65535 or port not in {0, bound}
    ):
        raise RuntimeError(error)
    return bound


class _LabServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        # The supervisor handles signals so the child can drain while ASGI is alive.
        yield


class _MCPServer(_LabServer):
    def __init__(self, config: uvicorn.Config, owner: _LabServer):
        super().__init__(config)
        self.owner = owner

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        # Both protocols copy state yielded by the owner's single lifespan.
        self.lifespan.state = self.owner.lifespan.state
        await super().startup(sockets=sockets)


@contextmanager
def _shutdown_signals(stopped: asyncio.Event) -> Generator[None, None, None]:
    loop = asyncio.get_running_loop()
    previous = {}

    def stop(_signum: int, _frame: object) -> None:
        loop.call_soon_threadsafe(stopped.set)

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


async def _wait_for_backend(
    server: uvicorn.Server, task: asyncio.Task, stopped: asyncio.Event,
) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _STARTUP_SECONDS
    while not stopped.is_set():
        if task.done():
            await task
            raise RuntimeError("Go lab backhaul exited before readiness")
        if server.started:
            return True
        if loop.time() >= deadline:
            raise RuntimeError("Go lab backhaul readiness timed out")
        await asyncio.sleep(0.01)
    return False


async def _bootstrap_edge(edge: asyncio.subprocess.Process, payload: dict, port: int) -> int:
    assert edge.stdin is not None and edge.stdout is not None
    frame = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(frame) > _CONTROL_MAX:
        raise RuntimeError("Go lab startup record exceeded the control size limit")
    try:
        edge.stdin.write(frame)
        await edge.stdin.drain()
        reply = await edge.stdout.readline()
    except (OSError, ValueError):
        raise RuntimeError("Go lab edge readiness channel failed") from None
    return _read_ready(reply, payload["generation"], port, payload["udp"],
                       tls_profile=payload.get("tls_profile", COMPATIBILITY))


async def _stop_edge(edge: asyncio.subprocess.Process, graceful_seconds: int) -> None:
    if edge.stdin is not None:
        edge.stdin.close()
    try:
        await asyncio.wait_for(edge.wait(), timeout=graceful_seconds + _STOP_SECONDS)
    except asyncio.TimeoutError:
        with suppress(ProcessLookupError):
            edge.terminate()
        try:
            await asyncio.wait_for(edge.wait(), timeout=_STOP_SECONDS)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                edge.kill()
            await edge.wait()


@asynccontextmanager
async def _serving_backend(
    server: uvicorn.Server, listener: socket.socket, stopped: asyncio.Event,
) -> AsyncIterator[asyncio.Task | None]:
    backend = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        yield backend if await _wait_for_backend(server, backend, stopped) else None
    finally:
        server.should_exit = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STARTUP_SECONDS
        while not server.started and not backend.done():
            if loop.time() >= deadline:
                backend.cancel()
                await asyncio.gather(backend, return_exceptions=True)
                raise RuntimeError("Go lab stopped while backend startup was stalled")
            await asyncio.sleep(0.01)
        # The startup deadline ends when Uvicorn starts. Its request drain
        # and separate application lifespan cleanup then run normally.
        await backend


async def _serve_edge(
    backends: set[asyncio.Task],
    edge_binary: Path,
    bootstrap: dict,
    port: int,
    stopped: asyncio.Event,
    graceful_seconds: int,
    backend_port: int,
    mcp_port: int | None,
) -> None:
    done_signal = asyncio.create_task(stopped.wait())
    edge = None
    ready = None
    exited = None
    try:
        # Route and TLS material are supplied over stdin, without inheriting
        # launcher credentials, proxy configuration, or other application env.
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
        edge = await asyncio.create_subprocess_exec(
            str(edge_binary), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env=env, limit=_READY_MAX,
        )
        ready = asyncio.create_task(_bootstrap_edge(edge, bootstrap, port))
        done, _ = await asyncio.wait(
            (ready, done_signal, *backends), timeout=_STARTUP_SECONDS, return_when=asyncio.FIRST_COMPLETED,
        )
        if stopped.is_set():
            return
        if ended := backends.intersection(done):
            await asyncio.gather(*ended)
            raise RuntimeError("Go lab backhaul exited before edge readiness")
        if ready not in done:
            raise RuntimeError("Go lab edge readiness timed out")
        edge_port = ready.result()
        exited = asyncio.create_task(edge.wait())
        if edge.returncode is not None:
            raise RuntimeError("Go lab edge exited during startup")
        private_endpoints = f"backhaul https://{_LOOPBACK}:{backend_port}"
        if mcp_port is not None:
            private_endpoints += f", MCP backhaul https://{_LOOPBACK}:{mcp_port}"
        print(f"App Engine Go lab ready at https://{_LOOPBACK}:{edge_port} ({private_endpoints})", flush=True)
        done, _ = await asyncio.wait(
            (exited, done_signal, *backends), return_when=asyncio.FIRST_COMPLETED,
        )
        if not stopped.is_set():
            if ended := backends.intersection(done):
                await asyncio.gather(*ended)
                raise RuntimeError("Go lab backhaul exited before shutdown")
            raise RuntimeError(f"Go lab edge exited before shutdown (status {exited.result()})")
    finally:
        try:
            if edge is not None:
                await _stop_edge(edge, graceful_seconds)
        finally:
            auxiliaries = [task for task in (ready, exited, done_signal) if task is not None]
            for task in auxiliaries:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*auxiliaries, return_exceptions=True)


async def _supervise(
    server: uvicorn.Server,
    listener: socket.socket,
    edge_binary: Path,
    bootstrap: dict,
    port: int,
    stopped: asyncio.Event,
    graceful_seconds: int,
    mcp: tuple[uvicorn.Server, socket.socket] | None = None,
) -> None:
    async with _serving_backend(server, listener, stopped) as backend:
        if backend is None:
            return
        backend_port = listener.getsockname()[1]
        args = (edge_binary, bootstrap, port, stopped, graceful_seconds, backend_port)
        if mcp is None:
            await _serve_edge({backend}, *args, mcp_port=None)
            return
        mcp_server, mcp_listener = mcp
        async with _serving_backend(mcp_server, mcp_listener, stopped) as mcp_backend:
            if mcp_backend is not None:
                await _serve_edge({backend, mcp_backend}, *args, mcp_port=mcp_listener.getsockname()[1])


def _bind(stack: ExitStack, port: int, *, nodelay: bool = True) -> socket.socket:
    listener = stack.enter_context(PrivateListener(nodelay=nodelay))
    listener.bind((_LOOPBACK, port))
    return listener


def _uvicorn_config(
    app: ASGIApp, port: int, context: ssl.SSLContext, graceful_seconds: int, *, lifespan: str,
) -> uvicorn.Config:
    def tls_context(_config, _default):
        return context

    return uvicorn.Config(
        app, host=_LOOPBACK, port=port, ssl_context_factory=tls_context,
        proxy_headers=False, access_log=False, lifespan=lifespan,
        timeout_graceful_shutdown=graceful_seconds,
    )


def _file_workers(resources: ExitStack, enabled: bool):
    if not enabled:
        return None
    from .http3_file_worker import FileWorkers

    return resources.enter_context(FileWorkers())


@asynccontextmanager
async def _drain_workers(files):
    try:
        yield
    finally:
        if files is not None:
            await files.drain()


def run_lab(
    app: ASGIApp,
    *,
    listen_host: str,
    port: int,
    udp: bool,
    advertise: bool,
    edge_binary: Path,
    edge_cert: Path,
    edge_key: Path,
    tls_profile: str = COMPATIBILITY,
    timeout_graceful_shutdown: int = 3,
    mcp_backhaul: MCPBackhaul | None = None,
    credit_directory: Path | None = None,
    private_nodelay: bool = True,
    static_lab: bool = False,
    file_worker: bool = False,
    diagnostics=None,
) -> None:
    """Run the explicitly selected loopback lab from the standalone launcher."""
    from .http3_lab_asgi import authenticated_lab_app, authenticated_mcp_app

    if listen_host != _LOOPBACK or not 0 <= port <= 65535:
        raise ValueError("Go lab requires an IPv4 loopback listener and a valid port")
    if advertise and not udp:
        raise ValueError("Go lab advertisement requires HTTP/3")
    if file_worker and not static_lab:
        raise ValueError("file worker requires the isolated static lab")
    if static_lab and (tls_profile != HYBRID_REQUIRED or credit_directory is not None or mcp_backhaul is not None):
        raise ValueError("static lab requires isolated hybrid-required ingress without credit mode")
    if "ssl_context_factory" not in inspect.signature(uvicorn.Config).parameters:
        raise SystemExit("app-engine: go-lab requires Uvicorn with ssl_context_factory (tested with 0.54.0)")
    if mcp_backhaul and (not 0 < mcp_backhaul.port <= 65535 or mcp_backhaul.port == port):
        raise ValueError("MCP backhaul requires a distinct, fixed loopback port")
    edge_binary = edge_binary.resolve()
    generation = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="app-engine-http3-lab-") as directory:
        credentials = _backhaul_credentials(Path(directory), generation, tls_profile=tls_profile)
    mcp_context = _mcp_backhaul_context(mcp_backhaul, tls_profile) if mcp_backhaul else None
    with ExitStack() as listeners:
        files = _file_workers(listeners, file_worker)
        file_response = getattr(files, "response", None)
        mcp_listener = _bind(listeners, mcp_backhaul.port, nodelay=private_nodelay) if mcp_backhaul else None
        listener = _bind(listeners, 0, nodelay=private_nodelay)
        backend_port = listener.getsockname()[1]
        browser_app = diagnostics.wrap(app, "edge") if diagnostics is not None else app
        browser_config = _uvicorn_config(
            authenticated_lab_app(browser_app, generation, allow_static=static_lab, file_response=file_response),
            backend_port, credentials.server_context,
            timeout_graceful_shutdown, lifespan="auto",
        )
        if credit_directory is not None:
            from .http3_backpressure import BoundedHTTP, configure_socket

            if tls_profile != HYBRID_REQUIRED:
                raise ValueError("the credit lab requires the strict TLS profile")
            configure_socket(listener)
            browser_config.http = BoundedHTTP
        server = _LabServer(browser_config)
        mcp = None
        if mcp_backhaul and mcp_context and mcp_listener:
            mcp_app = diagnostics.wrap(app, "gateway") if diagnostics is not None else app
            mcp_config = _uvicorn_config(
                authenticated_mcp_app(mcp_app, mcp_backhaul.host), mcp_backhaul.port, mcp_context,
                timeout_graceful_shutdown, lifespan="off",
            )
            mcp = (_MCPServer(mcp_config, server), mcp_listener)

        bootstrap = {
            "version": 1,
            "generation": generation,
            "listen": f"{_LOOPBACK}:{port}",
            "udp": udp,
            "advertise": advertise,
            "upstream": f"https://{_LOOPBACK}:{backend_port}",
            "server_ca_pem": credentials.server_ca_pem,
            "client_cert_pem": credentials.client_cert_pem,
            "client_key_pem": credentials.client_key_pem,
            "edge_cert_pem": edge_cert.read_text(encoding="ascii"),
            "edge_key_pem": edge_key.read_text(encoding="ascii"),
        }

        if credit_directory is not None:
            bootstrap["credit_directory"] = str(credit_directory)
        if diagnostics is not None:
            bootstrap["diagnostics"] = True
        if tls_profile == HYBRID_REQUIRED:
            bootstrap["tls_profile"] = tls_profile
        if static_lab:
            bootstrap["static_lab"] = True

        async def serve() -> None:
            stopped = asyncio.Event()
            with _shutdown_signals(stopped):
                async with _drain_workers(files):
                    await _supervise(
                        server, listener, edge_binary, bootstrap, port,
                        stopped, timeout_graceful_shutdown, mcp,
                    )

        asyncio.run(serve())
