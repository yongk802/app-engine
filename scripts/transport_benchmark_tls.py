"""Run the benchmark through an isolated nginx HTTPS/TCP listener."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

LOOPBACK = "127.0.0.1"
ALPN = "http/1.1"
TLS_VERSION = "TLSv1.3"
UPSTREAM_KEEPALIVE = 32
# The isolated fixture must keep one frontend connection through warm-up and a full trial.
FRONTEND_KEEPALIVE_REQUESTS = 4096
START_TIMEOUT = 5.0
STOP_TIMEOUT = 5.0
NGINX_ENV = {"LC_ALL": "C", "OPENSSL_CONF": os.devnull}


@dataclass
class TLSEdge:
    base_url: str
    port: int
    verify: ssl.SSLContext
    pid: int
    metadata: dict
    graceful_shutdown: bool = False


def _make_certificate(prefix: Path, address: str = LOOPBACK) -> tuple[ssl.SSLContext, dict]:
    ca_key = ec.generate_private_key(ec.SECP256R1())
    server_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Transport benchmark CA")])
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder()
                   .not_valid_before(now - timedelta(minutes=5))
                   .not_valid_after(now + timedelta(days=1))
                   .issuer_name(ca_name))
    ca_id = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_usage = x509.KeyUsage(
        digital_signature=False, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
        encipher_only=False, decipher_only=False,
    )
    ca = (certificate.subject_name(ca_name)
          .serial_number(x509.random_serial_number())
          .public_key(ca_key.public_key())
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(ca_usage, critical=True)
          .add_extension(ca_id, critical=False)
          .sign(ca_key, hashes.SHA256()))
    server = (certificate.subject_name(server_name)
              .serial_number(x509.random_serial_number())
              .public_key(server_key.public_key())
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]),
                             critical=False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_id),
                             critical=False)
              .sign(ca_key, hashes.SHA256()))
    (prefix / "server.pem").write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key_fd = os.open(prefix / "server.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(key_fd, "wb") as key_file:
        key_file.write(server_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))

    verify = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    verify.load_verify_locations(cadata=ca.public_bytes(serialization.Encoding.PEM).decode("ascii"))
    verify.minimum_version = ssl.TLSVersion.TLSv1_3
    verify.maximum_version = ssl.TLSVersion.TLSv1_3
    verify.set_alpn_protocols([ALPN])
    return verify, {
        "certificate_sha256": server.fingerprint(hashes.SHA256()).hex(),
        "ca_certificate_sha256": ca.fingerprint(hashes.SHA256()).hex(),
    }


def _nginx_config(port: int, upstream_port: int) -> str:
    return f"""daemon off;
master_process off;
pid nginx.pid;
lock_file nginx.lock;
error_log stderr warn;

events {{
    worker_connections 1024;
}}

http {{
    access_log off;
    client_body_temp_path client_body_temp;
    proxy_temp_path proxy_temp;
    fastcgi_temp_path fastcgi_temp;
    uwsgi_temp_path uwsgi_temp;
    scgi_temp_path scgi_temp;
    client_max_body_size 0;
    keepalive_timeout 30s;

    upstream benchmark {{
        server {LOOPBACK}:{upstream_port};
        keepalive {UPSTREAM_KEEPALIVE};
        keepalive_timeout 30s;
    }}

    server {{
        listen {LOOPBACK}:{port} ssl;
        keepalive_requests {FRONTEND_KEEPALIVE_REQUESTS};
        ssl_certificate server.pem;
        ssl_certificate_key server.key;
        ssl_protocols TLSv1.3;
        ssl_early_data off;
        ssl_session_cache off;
        ssl_session_tickets off;

        location / {{
            proxy_pass http://benchmark;
            proxy_http_version 1.1;
            proxy_set_header Connection "";
            proxy_set_header Host $http_host;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header X-Forwarded-For $remote_addr;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Host $http_host;
            proxy_set_header X-Forwarded-Port $server_port;
            proxy_set_header Forwarded "";
            proxy_set_header Early-Data "";
            proxy_request_buffering off;
            proxy_buffering off;
            proxy_ignore_headers X-Accel-Buffering;
            proxy_next_upstream off;
            proxy_redirect off;
        }}
    }}
}}
"""


def _nginx_versions(nginx: str, prefix: Path) -> dict:
    result = subprocess.run(
        [nginx, "-V"], cwd=prefix, env=NGINX_ENV,
        capture_output=True, text=True, check=True, timeout=START_TIMEOUT,
    )
    lines = result.stderr.splitlines()
    version = next(line.removeprefix("nginx version: ") for line in lines
                   if line.startswith("nginx version: "))
    tls_library = next((line.removeprefix("built with ") for line in lines
                        if line.startswith("built with ")), None)
    return {"nginx_version": version, "nginx_tls_library": tls_library}


def _wait_for_tls(
    process: subprocess.Popen, log_path: Path, port: int, verify: ssl.SSLContext,
) -> dict:
    deadline = time.monotonic() + START_TIMEOUT
    last_error = None
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with (
                socket.create_connection((LOOPBACK, port), timeout=0.25) as raw,
                verify.wrap_socket(raw, server_hostname=LOOPBACK) as connection,
            ):
                tls_version = connection.version()
                alpn = connection.selected_alpn_protocol()
                if tls_version != TLS_VERSION or alpn != ALPN or connection.session_reused:
                    raise RuntimeError("nginx did not negotiate fresh TLS 1.3 with HTTP/1.1")
                return {"tls_version": tls_version, "alpn": alpn, "cipher": connection.cipher()[0]}
        except (ConnectionRefusedError, TimeoutError) as error:
            last_error = error
            time.sleep(0.02)
    with log_path.open("rb") as log:
        startup_log = log.read(4096).decode("utf-8", errors="replace").strip()
    raise RuntimeError(f"nginx TLS listener did not start (exit {process.poll()}): {startup_log}") from last_error


def _stop_nginx(process: subprocess.Popen) -> bool:
    if process.poll() is not None:
        return False
    process.send_signal(signal.SIGQUIT)
    try:
        return process.wait(timeout=STOP_TIMEOUT) == 0
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=STOP_TIMEOUT)
        return False


@contextmanager
def tls_edge(root: Path, upstream_port: int) -> Iterator[TLSEdge]:
    """Serve HTTPS until the caller closes its clients, then signal and reap nginx.

    A clean single-process SIGQUIT assumes the caller has finished active requests.
    """
    nginx = shutil.which("nginx")
    if nginx is None:
        raise RuntimeError("nginx is required for the HTTPS/TCP benchmark")
    if not 1 <= upstream_port <= 65_535:
        raise ValueError("upstream_port must be a valid TCP port")

    with tempfile.TemporaryDirectory(prefix="tls-edge-", dir=root) as directory:
        prefix = Path(directory).resolve()
        nginx = str(Path(nginx).resolve())
        verify, cert_metadata = _make_certificate(prefix)
        versions = _nginx_versions(nginx, prefix)
        with socket.socket() as reservation:
            reservation.bind((LOOPBACK, 0))
            port = reservation.getsockname()[1]
        config = _nginx_config(port, upstream_port).encode()
        (prefix / "nginx.conf").write_bytes(config)
        log_path = prefix / "nginx.stderr.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [nginx, "-p", f"{prefix}/", "-c", "nginx.conf", "-e", "stderr"],
                cwd=prefix, env=NGINX_ENV, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )
        edge = None
        try:
            negotiated = _wait_for_tls(process, log_path, port, verify)
            edge = TLSEdge(f"https://{LOOPBACK}:{port}", port, verify, process.pid, {
                **versions,
                **cert_metadata,
                **negotiated,
                "client_openssl_version": ssl.OPENSSL_VERSION,
                "config_sha256": hashlib.sha256(config).hexdigest(),
                "process_model": "foreground_single_process",
                "shutdown_scope": "quiescent_sigquit_reap",
                "frontend_transport": "HTTPS/TCP",
                "frontend_http_version": "HTTP/1.1",
                "frontend_keepalive_requests": FRONTEND_KEEPALIVE_REQUESTS,
                "upstream_http_version": "HTTP/1.1",
                "http3": False,
                "tls_early_data": False,
                "tls_session_resumption": False,
                "request_buffering": False,
                "response_buffering": False,
                "upstream_keepalive_connections": UPSTREAM_KEEPALIVE,
            })
            yield edge
        finally:
            clean_exit = _stop_nginx(process)
            if edge is not None:
                edge.graceful_shutdown = clean_exit
