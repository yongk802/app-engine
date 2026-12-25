"""Tests for the private TLS and startup receipts of the standalone H3 lab."""

import asyncio
import json
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from cryptography.x509.oid import ExtendedKeyUsageOID

from app_engine.http3_lab import (
    _backhaul_credentials,
    _issue_role,
    _mcp_backhaul_context,
    _read_ready,
    _supervise,
    _write_private,
)
from app_engine.http3_lab_settings import MCPBackhaul


def _exchange(server_context, client_context):
    backend, peer = socket.socketpair()
    backend.settimeout(2)
    peer.settimeout(2)

    def receive():
        with server_context.wrap_socket(backend, server_side=True) as connection:
            connection.sendall(b"x")
            return connection.version()

    with backend, peer, ThreadPoolExecutor(max_workers=1) as workers:
        served = workers.submit(receive)
        client_error = None
        try:
            with client_context.wrap_socket(peer, server_hostname="127.0.0.1") as connection:
                assert connection.recv(1) == b"x"
                assert connection.version() == "TLSv1.3"
        except OSError as error:
            # TLS 1.3 certificate rejection can be raised during the first read.
            client_error = error
        version = served.result(3)
        if client_error is not None:
            raise client_error
        return version


def _client_context(tmp_path, trust, identity=None):
    context = ssl.create_default_context(cadata=trust.server_ca_pem)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if identity is not None:
        cert = tmp_path / "test-client.pem"
        key = tmp_path / "test-key.pem"
        _write_private(cert, identity.client_cert_pem)
        _write_private(key, identity.client_key_pem)
        try:
            if sys.platform != "win32":
                assert (key.stat().st_mode & 0o777) == 0o600
            context.load_cert_chain(cert, key)
        finally:
            cert.unlink()
            key.unlink()
    return context


def test_backhaul_authenticates_only_the_current_generation(tmp_path):
    trusted = tmp_path / "trusted"
    previous = tmp_path / "previous"
    trusted.mkdir(mode=0o700)
    previous.mkdir(mode=0o700)
    current = _backhaul_credentials(trusted, "a" * 32)
    retired = _backhaul_credentials(previous, "b" * 32)

    assert current.server_context.verify_mode == ssl.CERT_REQUIRED
    assert current.server_context.num_tickets == 0
    assert not list(trusted.iterdir())
    assert not list(previous.iterdir())
    assert _exchange(current.server_context, _client_context(tmp_path, current, current)) == "TLSv1.3"
    with pytest.raises(ssl.SSLError):
        _exchange(current.server_context, _client_context(tmp_path, current))
    with pytest.raises(ssl.SSLError):
        _exchange(current.server_context, _client_context(tmp_path, current, retired))
    with pytest.raises(ssl.SSLError):
        _exchange(current.server_context, _client_context(tmp_path, retired, current))


@pytest.mark.skipif(not hasattr(ssl.SSLContext, "set_groups"), reason="requires the CPython group API")
def test_backhaul_requires_hybrid_for_enrolled_clients(tmp_path):
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).set_groups("X25519MLKEM768")
    except (ValueError, ssl.SSLError, NotImplementedError):
        pytest.skip("the provider lacks X25519MLKEM768")

    strict = _backhaul_credentials(tmp_path, "a" * 32, tls_profile="hybrid-required")
    hybrid = _client_context(tmp_path, strict, strict)
    hybrid.set_groups("X25519MLKEM768")
    assert _exchange(strict.server_context, hybrid) == "TLSv1.3"

    classical = _client_context(tmp_path, strict, strict)
    classical.set_groups("X25519")
    with pytest.raises(ssl.SSLError, match="NO_SUITABLE_KEY_SHARE|NO_SHARED_GROUP"):
        _exchange(strict.server_context, classical)

    compatible = _backhaul_credentials(tmp_path, "b" * 32)
    client = _client_context(tmp_path, compatible, compatible)
    client.set_groups("X25519")
    assert _exchange(compatible.server_context, client) == "TLSv1.3"


@pytest.mark.parametrize("has_group_api", [False, True])
def test_required_hybrid_without_provider_support_fails_closed(tmp_path, monkeypatch, has_group_api):
    def unsupported(_context, _groups):
        raise ValueError("unsupported group")

    monkeypatch.setattr(ssl.SSLContext, "set_groups", unsupported if has_group_api else None, raising=False)
    with pytest.raises(SystemExit, match="Python/OpenSSL"):
        _backhaul_credentials(tmp_path, "a" * 32, tls_profile="hybrid-required")
    assert not list(tmp_path.iterdir())


def test_mcp_backhaul_pins_one_client_leaf(tmp_path):
    generation = "a" * 32
    server_ca, server_cert, server_key = _issue_role(generation, "server", ExtendedKeyUsageOID.SERVER_AUTH)
    client_ca, client_cert, client_key = _issue_role(generation, "gateway", ExtendedKeyUsageOID.CLIENT_AUTH)
    settings = MCPBackhaul(
        host="mcp.localhost", port=18771, cert=tmp_path / "server.crt", key=tmp_path / "server.key",
        client_cert=tmp_path / "gateway.crt",
    )
    _write_private(settings.cert, server_cert)
    _write_private(settings.key, server_key)
    for unusable_pin in (client_ca, client_cert + client_ca, server_cert):
        settings.client_cert.write_text(unusable_pin)
        with pytest.raises(SystemExit, match="invalid MCP backhaul TLS"):
            _mcp_backhaul_context(settings, "compatibility")
    settings.client_cert.write_text(client_cert)
    context = _mcp_backhaul_context(settings, "compatibility")
    identity = SimpleNamespace(client_cert_pem=client_cert, client_key_pem=client_key)
    trust = SimpleNamespace(server_ca_pem=server_ca)
    assert _exchange(context, _client_context(tmp_path, trust, identity)) == "TLSv1.3"


def test_strict_readiness_requires_matching_profile():
    generation = "a" * 32
    ready = {"version": 1, "generation": generation, "state": "ready", "port": 2345, "udp": True}
    for value in ({}, {"tls_profile": "compatibility"}, {"tls_profile": "unknown"}):
        with pytest.raises(RuntimeError, match="readiness"):
            _read_ready((json.dumps({**ready, **value}) + "\n").encode(), generation, 0, True,
                        tls_profile="hybrid-required")
    ready["tls_profile"] = "hybrid-required"
    assert _read_ready((json.dumps(ready) + "\n").encode(), generation, 0, True,
                       tls_profile="hybrid-required") == 2345


def test_readiness_is_bound_to_generation_port_and_udp():
    generation = "a" * 32
    ready = {"version": 1, "generation": generation, "state": "ready", "port": 2345, "udp": True}

    def encoded(changes):
        return json.dumps({**ready, **changes}).encode() + b"\n"

    assert _read_ready(encoded({}), generation, 0, True) == 2345
    for change in (
        {"version": True}, {"state": "starting"}, {"generation": "b" * 32},
        {"port": False}, {"port": 0}, {"port": 65536}, {"udp": False}, {"other": "value"},
    ):
        with pytest.raises(RuntimeError, match="readiness"):
            _read_ready(encoded(change), generation, 0, True)
    with pytest.raises(RuntimeError, match="readiness"):
        _read_ready(encoded({}), generation, 2346, True)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="fake lab edge uses a POSIX executable script")
async def test_child_observes_eof_before_backend_shutdown(tmp_path, capsys):
    observed = tmp_path / "child-eof"
    child = tmp_path / "fake-edge"
    await asyncio.to_thread(
        child.write_text,
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "config = json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'version': 1, 'generation': config['generation'], "
        "'state': 'ready', 'port': 2345, 'udp': True}), flush=True)\n"
        f"if sys.stdin.read() == '': pathlib.Path({str(observed)!r}).touch()\n"
    )
    await asyncio.to_thread(child.chmod, 0o700)

    class Backend:
        started = False
        should_exit = False

        async def serve(self, sockets):
            assert len(sockets) == 1
            self.started = True
            while not self.should_exit:
                await asyncio.sleep(.01)
            assert await asyncio.to_thread(observed.is_file)

    stop = asyncio.Event()
    bootstrap = {"version": 1, "generation": "a" * 32, "udp": True}
    address = SimpleNamespace(getsockname=lambda: ("127.0.0.1", 2346))
    work = asyncio.create_task(_supervise(Backend(), address, child, bootstrap, 0, stop, 1))

    async def wait_ready():
        while "App Engine Go lab ready" not in capsys.readouterr().out:
            await asyncio.sleep(.01)

    try:
        await asyncio.wait_for(wait_ready(), timeout=3)
    finally:
        stop.set()
        await asyncio.wait_for(work, timeout=3)


@pytest.mark.asyncio
async def test_signal_during_backend_startup_allows_lifespan_shutdown(tmp_path, monkeypatch):
    monkeypatch.setattr("app_engine.http3_lab._STARTUP_SECONDS", 0.1)
    entered = asyncio.Event()
    complete_startup = asyncio.Event()
    stop = asyncio.Event()
    closed = asyncio.Event()

    class Backend:
        started = False
        should_exit = False

        async def serve(self, sockets):
            entered.set()
            try:
                await complete_startup.wait()
                self.started = True
                assert self.should_exit
                await asyncio.sleep(.15)
                closed.set()
            except asyncio.CancelledError:
                raise AssertionError("ordinary lifespan shutdown was cancelled") from None

    server = Backend()
    launch = asyncio.create_task(_supervise(server, object(), tmp_path / "unused-edge", {}, 0, stop, 1))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        stop.set()
        async def wait_for_shutdown_request():
            while not server.should_exit:
                await asyncio.sleep(.01)

        await asyncio.wait_for(wait_for_shutdown_request(), timeout=3)
        assert not launch.done()
    finally:
        complete_startup.set()
        await asyncio.wait_for(launch, timeout=3)

    assert closed.is_set()
