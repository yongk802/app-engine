"""Exercise the isolated nginx benchmark over a real verified loopback connection."""

import hashlib
import json
import os
import shutil
import socket
import ssl
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from scripts.transport_benchmark_tls import tls_edge

pytestmark = [
    pytest.mark.skipif(not shutil.which("nginx"), reason="nginx is required for the live TLS edge"),
    pytest.mark.skipif(os.name != "posix", reason="nginx shutdown uses POSIX signals"),
]


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def do_GET(self):
        headers = ("Host", "X-Forwarded-Proto", "X-Forwarded-For", "X-Real-IP",
                   "X-Forwarded-Host", "X-Forwarded-Port", "Forwarded", "Early-Data")
        body = json.dumps({
            "http_version": self.request_version,
            **{name: self.headers.get_all(name) for name in headers},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture
def upstream_port():
    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_edge_negotiates_verified_http1_over_tls13(tmp_path, upstream_port):
    with tls_edge(tmp_path, upstream_port) as edge:
        assert edge.base_url == f"https://127.0.0.1:{edge.port}"
        assert edge.verify.verify_mode == ssl.CERT_REQUIRED
        assert edge.verify.check_hostname
        assert edge.metadata["nginx_version"].startswith("nginx/")
        edge.verify.set_alpn_protocols(["h3", "h2", "http/1.1"])
        with (
            socket.create_connection(("127.0.0.1", edge.port), timeout=2) as raw,
            edge.verify.wrap_socket(raw, server_hostname="127.0.0.1") as conn,
        ):
            assert conn.version() == "TLSv1.3"
            assert conn.selected_alpn_protocol() == "http/1.1"
            assert edge.metadata["tls_version"] == conn.version()
            assert edge.metadata["alpn"] == conn.selected_alpn_protocol()
            assert edge.metadata["certificate_sha256"] == hashlib.sha256(
                conn.getpeercert(binary_form=True)
            ).hexdigest()
            conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            with conn.makefile("rb") as response:
                assert response.readline().startswith(b"HTTP/1.1 200 ")
                response.read()
            session = conn.session
        # Some TLS 1.3 providers issue a stateful ticket even with the cache off.
        with (
            socket.create_connection(("127.0.0.1", edge.port), timeout=2) as raw,
            edge.verify.wrap_socket(raw, server_hostname="127.0.0.1", session=session) as conn,
        ):
            assert not conn.session_reused
        with (
            httpx.Client(trust_env=False, timeout=2) as client,
            pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
        ):
            client.get(edge.base_url)
        old_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        old_tls.load_verify_locations(cadata=edge.verify.get_ca_certs(binary_form=True)[0])
        old_tls.maximum_version = ssl.TLSVersion.TLSv1_2
        with (
            socket.create_connection(("127.0.0.1", edge.port), timeout=2) as raw,
            pytest.raises(ssl.SSLError, match="PROTOCOL_VERSION"),
        ):
            old_tls.wrap_socket(raw, server_hostname="127.0.0.1")


def test_edge_preserves_host_and_replaces_forwarding_headers(tmp_path, upstream_port):
    host = "transport-managed.localhost:43210"
    with (
        tls_edge(tmp_path, upstream_port) as edge,
        httpx.Client(verify=edge.verify, trust_env=False, timeout=2) as client,
    ):
        response = client.get(edge.base_url, headers={
            "Host": host,
            "X-Forwarded-Proto": "http",
            "X-Forwarded-For": "192.0.2.1",
            "X-Real-IP": "192.0.2.1",
            "X-Forwarded-Host": "spoofed.example",
            "X-Forwarded-Port": "80",
            "Forwarded": "for=192.0.2.1;proto=http",
            "Early-Data": "1",
        })
        assert response.http_version == "HTTP/1.1"
        assert response.status_code == 200
        assert response.json() == {
            "http_version": "HTTP/1.1",
            "Host": [host],
            "X-Forwarded-Proto": ["https"],
            "X-Forwarded-For": ["127.0.0.1"],
            "X-Real-IP": ["127.0.0.1"],
            "X-Forwarded-Host": [host],
            "X-Forwarded-Port": [str(edge.port)],
            "Forwarded": None,
            "Early-Data": None,
        }


def test_edge_keeps_one_tls_connection_for_a_full_warm_trial(tmp_path, upstream_port):
    connects = []

    def trace(event, _info):
        if event == "connection.connect_tcp.started":
            connects.append(event)

    with (
        tls_edge(tmp_path, upstream_port) as edge,
        httpx.Client(verify=edge.verify, trust_env=False, timeout=2) as client,
    ):
        # One warm-up request and 1,000 measured requests on the same connection.
        for _ in range(1001):
            response = client.get(edge.base_url, extensions={"trace": trace})
            assert response.status_code == 200 and response.http_version == "HTTP/1.1"
        assert len(connects) == 1


@pytest.mark.parametrize("body_raises", [False, True])
def test_edge_reaps_nginx_and_removes_private_files(tmp_path, upstream_port, body_raises):
    unrelated = tmp_path / "unrelated"
    unrelated.touch()
    expected = pytest.raises(ValueError, match="benchmark failed") if body_raises else nullcontext()
    with expected, tls_edge(tmp_path, upstream_port) as edge:
        os.kill(edge.pid, 0)
        assert not edge.graceful_shutdown
        assert set(tmp_path.iterdir()) != {unrelated}
        if body_raises:
            raise ValueError("benchmark failed")

    assert edge.graceful_shutdown
    assert set(tmp_path.iterdir()) == {unrelated}
    with pytest.raises(ProcessLookupError):
        os.kill(edge.pid, 0)
    with pytest.raises(ConnectionRefusedError), socket.create_connection(
        ("127.0.0.1", edge.port), timeout=2,
    ):
        pass
