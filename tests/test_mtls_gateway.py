"""End-to-end nginx client certificate and app-engine bearer gate."""

import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _issue_server_leaf(directory, name):
    cert, key = directory / f"{name}.crt", directory / f"{name}.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1", "-subj", f"/CN={name}",
         "-keyout", str(key), "-out", str(cert), "-addext", "basicConstraints=critical,CA:FALSE",
         "-addext", "extendedKeyUsage=serverAuth", "-addext", f"subjectAltName=DNS:{name}"],
        check=True, capture_output=True,
    )
    return cert, key


def _issue_gateway_identities(bundle):
    ca, ca_key = bundle / "gateway-signing-ca.crt", bundle / "gateway-signing-ca.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1", "-subj", "/CN=Gateway Lab CA",
         "-keyout", str(ca_key), "-out", str(ca), "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
         "-addext", "keyUsage=critical,keyCertSign"],
        check=True, capture_output=True,
    )
    extensions = bundle / "lab-client.ext"
    extensions.write_text("basicConstraints=critical,CA:FALSE\nextendedKeyUsage=clientAuth\n")
    for role in ("gateway-backhaul", "unassigned-backhaul"):
        csr = bundle / f"{role}.csr"
        subprocess.run(
            ["openssl", "req", "-new", "-newkey", "rsa:2048", "-noenc", "-subj", f"/CN={role}",
             "-keyout", str(bundle / f"{role}.key"), "-out", str(csr)],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key),
             "-CAcreateserial", "-days", "1", "-extfile", str(extensions), "-out", str(bundle / f"{role}.crt")],
            check=True, capture_output=True,
        )
    return bundle / "gateway-backhaul.crt", bundle / "gateway-backhaul.key"


def _combined_settings(root, bundle, edge, *, tls_profile):
    browser_cert, browser_key = _issue_server_leaf(bundle, "play.localhost")
    backend_cert, backend_key = _issue_server_leaf(bundle, "mcp-backhaul.localhost")
    gateway_cert, gateway_key = _issue_gateway_identities(bundle)
    port = _free_port()
    snippet = (root / "scripts/http3-edge/nginx-mcp-backhaul.conf.example").read_text()
    for old, new in {
        "127.0.0.1:18771": f"127.0.0.1:{port}",
        "/absolute/lab/mcp-backend-trust.pem": str(backend_cert),
        "/absolute/lab/gateway-backhaul.crt": str(gateway_cert),
        "/absolute/lab/gateway-backhaul.key": str(gateway_key),
    }.items():
        snippet = snippet.replace(old, new)
    if tls_profile == "hybrid-required":
        snippet = snippet.replace("# proxy_ssl_conf_command", "proxy_ssl_conf_command")
    include = bundle / "backhaul.conf"
    include.write_text(snippet)
    return {
        "APP_ENGINE_TRANSPORT_PROFILE": "go-lab",
        "APP_ENGINE_NATIVE_HTTP3": "1",
        "APP_ENGINE_HTTP3_ADVERTISE": "1",
        "APP_ENGINE_HTTP3_TLS_PROFILE": tls_profile,
        "APP_ENGINE_HTTP3_EDGE_BINARY": edge,
        "APP_ENGINE_HTTP3_CERT_FILE": str(browser_cert),
        "APP_ENGINE_HTTP3_KEY_FILE": str(browser_key),
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT": str(port),
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE": str(backend_cert),
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE": str(backend_key),
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE": str(gateway_cert),
    }, include


def _verify_private_mcp_listener(bundle, env):
    port = int(env["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"])
    strict = env["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required"

    def exchange(identity=None, groups=None):
        client = ssl.create_default_context(cafile=str(bundle / "mcp-backhaul.localhost.crt"))
        if identity:
            client.load_cert_chain(*identity)
        if groups:
            client.set_groups(groups)
        with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
            with client.wrap_socket(sock, server_hostname="mcp-backhaul.localhost") as connection:
                connection.sendall(b"GET /api/engine HTTP/1.1\r\nHost: mcp.localhost\r\nConnection: close\r\n\r\n")
                response = bytearray()
                while data := connection.recv(8192):
                    response.extend(data)
                group = connection.group() if strict else None
                return connection.version(), group, bytes(response)

    # The pinned gateway leaf is valid on its listener. Its authority is
    # limited to MCP even if it sends an ordinary browser endpoint request.
    gateway = bundle / "gateway-backhaul.crt", bundle / "gateway-backhaul.key"
    version, group, response = exchange(gateway)
    assert version == "TLSv1.3"
    if strict:
        assert group == "X25519MLKEM768"
        with pytest.raises(ssl.SSLError):
            exchange(gateway, groups="X25519")
    assert response.startswith(b"HTTP/1.1 404 ")
    atrium = bundle / "atrium"
    unassigned = bundle / "unassigned-backhaul.crt", bundle / "unassigned-backhaul.key"
    for identity in (None, unassigned, (atrium / "atrium-client.crt", atrium / "atrium-client.key")):
        try:
            _, _, response = exchange(identity)
        except (ssl.SSLError, BrokenPipeError, ConnectionResetError):
            continue  # TLS rejection can arrive during the first read.
        assert not response


def _curl(url, port, cert, protocol, *args):
    curl = os.environ.get("APP_ENGINE_TEST_H3_CURL", "curl")
    result = subprocess.run(
        [curl, "--silent", "--show-error", "--noproxy", "*", "--max-time", "3", protocol,
         "--resolve", f"play.localhost:{port}:127.0.0.1", "--cacert", str(cert),
         "--write-out", "\n%{http_code} %{http_version}", *args, url],
        check=True, capture_output=True, text=True,
    )
    body, status = result.stdout.rsplit("\n", 1)
    return body, status


def _verify_shared_state(bundle, port, gateway, url, body, key, admin_secret):
    browser = f"https://play.localhost:{port}"
    cert = bundle / "play.localhost.crt"
    for option, version in (("--http1.1", "1.1"), ("--http2", "2"), ("--http3-only", "3")):
        payload, status = _curl(browser + "/api/engine", port, cert, option)
        assert status == f"200 {version}"
        assert json.loads(payload)["name"] == "app-engine"
    cookies = bundle / "browser-cookies.txt"

    def browser_call(path, *args):
        return _curl(browser + path, port, cert, "--http3-only", "-b", str(cookies), *args)

    _, status = browser_call("/admin/sign-in", "-c", str(cookies), "--data", f"secret={admin_secret}")
    assert status == "303 3"
    launcher, status = browser_call("/")
    assert status == "200 3"
    capability = re.search(r"X-App-Engine-Admin':'([A-Za-z0-9_-]+)'", launcher)
    assert capability is not None
    admin = ("-H", f"X-App-Engine-Admin: {capability[1]}")
    settings, status = browser_call("/api/assistant/settings", *admin)
    assert status == "200 3"
    assert json.loads(settings)["last_connected_at"]
    _, status = browser_call("/api/mcp", "-H", f"Authorization: Bearer {key}",
                             "-H", "Content-Type: application/json", "--data", json.dumps(body))
    assert status == "403 3"
    rotated, status = browser_call("/api/assistant/key", *admin, "-H", f"Origin: {browser}", "-X", "POST")
    assert status == "200 3", status
    with httpx.Client(verify=gateway, trust_env=False, timeout=2) as client:
        assert client.post(url, json=body, headers={"authorization": f"Bearer {key}"}).status_code == 401
        accepted = client.post(url, json=body, headers={"authorization": f"Bearer {json.loads(rotated)['key']}"})
        assert accepted.status_code == 200
        assert "tools" in accepted.json()["result"]
        assert client.get(url.replace("/api/mcp", "/api/engine")).status_code == 404


def _verify_atrium_transport(root, bundle, url, bearer, lane):
    python = os.environ.get("APP_ENGINE_TEST_ATRIUM_PYTHON")
    checkout = os.environ.get("APP_ENGINE_TEST_ATRIUM_CHECKOUT")
    if not (python or checkout):
        return
    assert python and checkout, "set both Atrium checkout and Python to run the actual client"
    home = bundle / "atrium-client-home"
    home.mkdir(mode=0o700)
    config = home / "probe.json"
    config.write_text(json.dumps({
        "url": url, "transport": "http", "headers": {"Authorization": f"Bearer {bearer}"},
        "tls_ca_file": str(bundle / "atrium" / "ca.crt"),
        "tls_cert_file": str(bundle / "atrium" / "atrium-client.crt"),
        "tls_key_file": str(bundle / "atrium" / "atrium-client.key"),
    }))
    config.chmod(0o600)
    result = subprocess.run(
        [python, str(root / "scripts/http3-edge/probe_atrium_mcp.py"), str(config)],
        cwd=home, env={"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONPATH": checkout,
                       "PYTHONDONTWRITEBYTECODE": "1"},
        check=True, text=True, capture_output=True, timeout=25,
    )
    print(json.dumps({"fixture": lane, **json.loads(result.stdout.strip().splitlines()[-1])}))


@pytest.mark.parametrize("asgi_adapter", ["0", "1", "combined"])
def test_mcp_gateway_requires_client_certificate_and_bearer(tmp_path, asgi_adapter):  # noqa: C901
    if not shutil.which("nginx") or not shutil.which("openssl"):
        pytest.skip("nginx and OpenSSL are required for the live mTLS gateway probe")
    combined = asgi_adapter == "combined"
    edge = os.environ.get("APP_ENGINE_TEST_HTTP3_EDGE_BINARY")
    if combined and not edge:
        pytest.skip("set APP_ENGINE_TEST_HTTP3_EDGE_BINARY to run the combined Go/nginx topology")
    root = Path(__file__).resolve().parents[1]
    bundle = tmp_path / "certs"
    subprocess.run(["bash", str(root / "scripts/setup-mtls.sh"), str(bundle),
                    "mcp.localhost", "store.localhost"], check=True, capture_output=True)
    assert not (bundle / "ca.key").exists()
    assert (tmp_path / "certs.ca-offline" / "ca.key").is_file()
    assert not (bundle / "engine" / "atrium-client.key").exists()
    assert not (bundle / "atrium" / "app-engine-client.key").exists()
    engine_port, proxy_port = _free_port(), _free_port()
    secret = (bundle / "engine" / "app-engine-mcp.env").read_text().strip().split("=", 1)[1]
    state = tmp_path / "state"
    (state / ".assistant").mkdir(parents=True)
    key = "ae_gateway_integration_probe"
    (state / ".assistant" / "settings.json").write_text(json.dumps({
        "chat_url": "", "key_hash": hashlib.sha256(key.encode()).hexdigest()}))
    admin_secret = "gateway-integration-admin-secret"
    lab_env, backhaul_include = _combined_settings(
        root, bundle, edge, tls_profile=os.environ.get("APP_ENGINE_TEST_HTTP3_TLS_PROFILE", "hybrid-required"),
    ) if combined else ({}, None)
    browser_origin = f"https://play.localhost:{engine_port}" if combined else "https://play.localhost"
    env = {**os.environ, **lab_env, "APP_ENGINE_STATE_DIR": str(state),
           "APP_ENGINE_APPS_DIR": str(tmp_path / "apps"),
           "APP_ENGINE_HOST": "127.0.0.1", "APP_ENGINE_PORT": str(engine_port),
           "APP_ENGINE_ASGI_ADAPTER": "0" if combined else asgi_adapter, "APP_ENGINE_TRUST_PROXY": "0",
           "APP_ENGINE_PUBLIC_ORIGIN": browser_origin,
           "APP_ENGINE_ADMIN_SECRET": admin_secret,
           "APP_ENGINE_MCP_PROXY_SECRET": secret,
           "APP_ENGINE_MCP_URL": f"https://mcp.localhost:{proxy_port}/api/mcp"}
    engine = subprocess.Popen([sys.executable, "engine.py"], cwd=root, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    snippet = (bundle / "mcp-gateway" / "nginx-app-engine-mcp.conf").read_text()
    assert "listen [::]:443 ssl;" in snippet
    snippet = snippet.replace("listen 443 ssl;", f"listen 127.0.0.1:{proxy_port} ssl;")
    snippet = snippet.replace("listen [::]:443 ssl;", "")
    upstream = (f"include {backhaul_include};" if combined else f"proxy_pass http://127.0.0.1:{engine_port};")
    snippet = snippet.replace("proxy_pass http://127.0.0.1:8770;", upstream)
    if combined:
        snippet = snippet.replace("ssl_verify_client on;", "ssl_protocols TLSv1.3;\n    ssl_verify_client on;")
    (bundle / "mcp-gateway" / "nginx-app-engine-mcp.conf").write_text(snippet)
    (bundle / "logs").mkdir()
    (bundle / "nginx.conf").write_text(
        f"pid {bundle}/logs/nginx.pid;\n"
        f"error_log {bundle}/logs/error.log;\n"
        f"events {{}}\nhttp {{ access_log {bundle}/logs/access.log; "
        f"include {bundle}/mcp-gateway/nginx-app-engine-mcp.conf; }}\n")
    proxy = None
    try:
        for _ in range(100):
            if engine.poll() is not None:
                raise AssertionError(f"app-engine exited: {engine.stderr.read().decode()}")
            try:
                if combined:
                    _, status = _curl(browser_origin + "/api/engine", engine_port, bundle / "play.localhost.crt",
                                      "--http1.1")
                    if status == "200 1.1":
                        break
                elif httpx.get(
                    f"http://127.0.0.1:{engine_port}/api/engine", timeout=0.2, trust_env=False,
                ).status_code == 200:
                    break
            except (httpx.HTTPError, subprocess.CalledProcessError):
                time.sleep(0.05)
        else:
            raise AssertionError("app-engine did not start")
        proxy = subprocess.Popen(["nginx", "-c", str(bundle / "nginx.conf"),
                                  "-p", str(bundle), "-g", "daemon off;"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        url = f"https://mcp.localhost:{proxy_port}/api/mcp"
        ca = str(bundle / "atrium" / "ca.crt")
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        context = ssl.create_default_context(cafile=ca)
        context.load_cert_chain(str(bundle / "atrium" / "atrium-client.crt"), str(bundle / "atrium" / "atrium-client.key"))
        for _ in range(100):
            if proxy.poll() is not None:
                raise AssertionError(f"nginx exited: {proxy.stderr.read().decode()}")
            try:
                with httpx.Client(verify=context, trust_env=False, timeout=0.5) as client:
                    assert client.post(url, json=body).status_code == 401
                    assert client.post(url, json=body,
                                       headers={"authorization": "Bearer wrong"}).status_code == 401
                    accepted = client.post(url, json=body, headers={"authorization": f"Bearer {key}"})
                    assert accepted.status_code == 200, accepted.text
                    assert "tools" in accepted.json()["result"]
                break
            except httpx.TransportError:
                time.sleep(0.05)
        else:
            raise AssertionError("nginx did not start")
        with httpx.Client(verify=ssl.create_default_context(cafile=ca),
                          trust_env=False, timeout=2) as client:
            try:
                unauthenticated = client.post(url, json=body,
                                               headers={"authorization": f"Bearer {key}"})
            except httpx.TransportError:
                pass  # TLS handshake was rejected before HTTP.
            else:
                assert unauthenticated.status_code != 200
        wrong_role = ssl.create_default_context(cafile=ca)
        wrong_role.load_cert_chain(str(bundle / "engine" / "app-engine-client.crt"),
                                   str(bundle / "engine" / "app-engine-client.key"))
        with httpx.Client(verify=wrong_role, trust_env=False, timeout=2) as client:
            assert client.post(url, json=body,
                               headers={"authorization": f"Bearer {key}"}).status_code == 403
        rogue = bundle / "rogue"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc",
                        "-days", "1", "-subj", "/CN=rogue", "-keyout", str(rogue) + ".key",
                        "-out", str(rogue) + ".crt"], check=True, capture_output=True)
        rogue_context = ssl.create_default_context(cafile=ca)
        rogue_context.load_cert_chain(str(rogue) + ".crt", str(rogue) + ".key")
        with httpx.Client(verify=rogue_context, trust_env=False, timeout=2) as client:
            try:
                rejected = client.post(url, json=body,
                                       headers={"authorization": f"Bearer {key}"})
            except httpx.TransportError:
                pass
            else:
                assert rejected.status_code != 200
        with httpx.Client(verify=ssl.create_default_context(cafile=str(rogue) + ".crt"),
                          trust_env=False, timeout=2) as client:
            with pytest.raises(httpx.TransportError):
                client.post(url, json=body)
        _verify_atrium_transport(root, bundle, url, key, asgi_adapter)
        if combined:
            _verify_private_mcp_listener(bundle, lab_env)
            _verify_shared_state(bundle, engine_port, context, url, body, key, admin_secret)
            events = [json.loads(line)["event"] for line in (state / "audit.log").read_text().splitlines()]
            assert events.count("engine.start") == 1
    finally:
        for process in (proxy, engine):
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    if combined:
        assert engine.returncode == 0
        for port in (engine_port, int(lab_env["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"])):
            with socket.socket() as sock:
                assert sock.connect_ex(("127.0.0.1", port)) != 0
