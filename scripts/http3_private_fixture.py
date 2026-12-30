"""Temporary loopback-only Go + nginx + Uvicorn fixture for private TLS observations."""
from __future__ import annotations

import http.client
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import verify_http3_deployment_tls as deploy
from http3_private_observer import CIPHERS, HOST, MAX_ROWS


class Blocked(Exception):
    """Only fixed descriptions may be included in diagnostic output."""


def require(ok, message):
    if not ok:
        raise Blocked(message)


@dataclass
class Fixture:
    root: Path
    ports: list[int]
    ca: Path
    bundle: Path
    token: str
    env: dict[str, str]

    @property
    def controls(self):
        return {role: json.loads((self.root / "state" / f"{role}-controls.json").read_text())
                for role in ("edge", "gateway")}

    @property
    def events(self):
        path = self.root / "state/tls-events.jsonl"
        if not path.exists():
            return []
        require(path.stat().st_size <= MAX_ROWS * 512, "oversized private observation")
        rows = list(map(json.loads, path.read_bytes().splitlines()))
        # Serial probes require exactly one response for each listener entry.
        require(len(rows) <= MAX_ROWS and len(rows) % 2 == 0 and all(
            entry == {"entered": response["role"]} for entry, response in zip(rows[::2], rows[1::2])
        ), "incomplete private observation")
        return rows[1::2]


def browser_identity(root):
    # OpenSSL 4 no longer adds these key identifiers implicitly.
    ca, key = root / "browser-ca.crt", root / "browser-ca.key"
    deploy.command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1",
                   "-subj", "/CN=Browser lab CA", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                   "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash",
                   "-keyout", key, "-out", ca)
    cert, leaf_key = deploy.sign_lab_certificate(root, "browser", deploy.HOST, ca, key, (
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
        f"subjectAltName=DNS:{deploy.HOST}\nauthorityKeyIdentifier=keyid:always\nsubjectKeyIdentifier=hash\n"
    ))
    deploy.command("openssl", "verify", "-x509_strict", "-verify_hostname", deploy.HOST, "-CAfile", ca, cert)
    return ca, cert, leaf_key


def build(root, ports, edge, *, strict, udp):
    root.mkdir(mode=0o700)
    state = root / "state"
    certs, bundle, token = deploy.provision(root, state, browser_cert=browser_identity(root))
    env = deploy.engine_env(root, state, ports, certs, bundle, str(edge),
                            browser_host=deploy.HOST, combined=True, strict=strict)
    env.update(APP_ENGINE_PUBLIC_ORIGIN=f"https://{deploy.HOST}:{ports[0]}",
               APP_ENGINE_NATIVE_HTTP3=str(int(udp)), APP_ENGINE_HTTP3_ADVERTISE=str(int(udp)),
               TMPDIR=str(root), PYTHONNOUSERSITE="1")
    return Fixture(root, ports, certs[0], bundle, token, env)


def configure_gateway(lab, identity):
    source = (lab.bundle / "mcp-gateway/nginx-app-engine-mcp.conf").read_text()
    private = (deploy.ROOT / "scripts/http3-edge/nginx-mcp-backhaul.conf.example").read_text()
    for before, after in (
        ("127.0.0.1:18771", f"127.0.0.1:{lab.ports[3]}"),
        ("/absolute/lab/mcp-backend-trust.pem", lab.root / "mcp-backhaul.localhost.crt"),
        ("/absolute/lab/gateway-backhaul.crt", identity.root / "gateway-client.crt"),
        ("/absolute/lab/gateway-backhaul.key", identity.root / "gateway-client.key"),
    ):
        private = private.replace(before, str(after))
    if lab.env["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required":
        private = private.replace("# proxy_ssl_conf_command", "proxy_ssl_conf_command")
    listen = f"127.0.0.1:{lab.ports[1]} ssl"
    source = source.replace("listen 443 ssl;", f"listen {listen};").replace("listen [::]:443 ssl;", "")
    source = source.replace("proxy_pass http://127.0.0.1:8770;", private)
    require(re.findall(r"\blisten\s+([^;]+);", source) == [listen]
            and re.findall(r"\bproxy_pass\s+([^;]+);", source) == [f"https://127.0.0.1:{lab.ports[3]}"]
            and "ssl_verify_client on;" in source and "proxy_ssl_verify on;" in source,
            "expected isolated mTLS gateway")
    (lab.root / "nginx.conf").write_text(
        "pid nginx.pid; error_log stderr crit; daemon off; master_process off;\n"
        "events {}\nhttp { access_log off; ssl_protocols TLSv1.3; client_body_temp_path body;\n"
        "proxy_temp_path proxy; fastcgi_temp_path fastcgi; uwsgi_temp_path uwsgi; scgi_temp_path scgi;\n"
        + source + "\n}\n"
    )


def scan(data, lab):
    fields = (lab.token, lab.env["APP_ENGINE_ADMIN_SECRET"], lab.env["APP_ENGINE_MCP_PROXY_SECRET"],
              "lab-invalid-bearer", "PRIVATE KEY-----", "CLIENT_HANDSHAKE_TRAFFIC_SECRET", "CLIENT_RANDOM ")
    require(len(data) <= 65536 and not any(value.encode() in data for value in fields),
            "unexpected diagnostic content")


@contextmanager
def service(lab, *, gateway=None, retired=None):
    if gateway is None:
        argv = [sys.executable, "-B", "-c", "from scripts.http3_private_observer import run; run()"]
        env = lab.env
        port = lab.ports[0]
    else:
        configure_gateway(lab, gateway)
        argv = ["nginx", "-p", f"{lab.root}/", "-c", str(lab.root / "nginx.conf"), "-e", "stderr"]
        env = {"PATH": os.environ["PATH"], "HOME": str(lab.root)}
        port = lab.ports[1]
    with subprocess.Popen(argv, env=env, cwd=deploy.ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            deadline = time.monotonic() + 12
            while process.poll() is None and time.monotonic() < deadline:
                with socket.socket() as sock:
                    sock.settimeout(0.2)
                    if sock.connect_ex((HOST, port)) == 0:
                        break
                time.sleep(0.04)
            else:
                raise Blocked("gateway did not start" if gateway else "edge did not start")
            yield
            require(process.poll() is None, "lab service stopped early")
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                output, _ = process.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=3)
                raise Blocked("lab service exceeded shutdown deadline") from None
            scan(output, lab)
            if retired is not None:
                scan(output, retired)
        require(process.returncode == 0, "unclean lab shutdown")


def listing(lab, *, expected, token=None, machine=None):
    """Use the authorized synthetic machine role through the real nginx site. No DNS."""
    ca = lab.bundle / "atrium"
    identity = (machine or lab).bundle / "atrium"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=ca / "ca.crt")
    context.load_cert_chain(identity / "atrium-client.crt", identity / "atrium-client.key")
    context.set_alpn_protocols(["http/1.1"])
    # The public MCP role has its own compatibility policy.
    context.set_groups("X25519")
    token = token or ("lab-invalid-bearer" if expected == 401 else lab.token)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    connection = http.client.HTTPConnection(HOST, lab.ports[1], timeout=3)
    try:
        connection.connect()
        connection.sock = context.wrap_socket(connection.sock, server_hostname=deploy.MCP_HOST)
        tls = connection.sock
        require(tls.version() == "TLSv1.3" and tls.group() in {"X25519", "x25519"} and tls.getpeercert()
                and tls.selected_alpn_protocol() in {None, "http/1.1"} and tls.cipher()[0] in CIPHERS
                and tls.client_sigalg() == tls.server_sigalg() == "rsa_pss_rsae_sha256"
                and not tls.session_reused, "unexpected machine TLS policy")
        outer = {"tls": tls.version(), "group": "X25519", "alpn": tls.selected_alpn_protocol(),
                 "cipher": tls.cipher()[0], "authentication": tls.server_sigalg(),
                 "client_cert_presented": True}
        connection.request("POST", "/api/mcp", body, {
            "Host": deploy.MCP_HOST, "Authorization": f"Bearer {token}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": deploy.MCP_VERSIONS[0],
        })
        response = connection.getresponse()
        raw = response.read(1 << 20)
        require(response.status == expected, "unexpected machine request outcome")
        outer["machine_accepted"] = response.status != 400
        if expected == 200:
            require("tools" in json.loads(raw)["result"], "invalid MCP listing")
        return outer
    finally:
        connection.close()
