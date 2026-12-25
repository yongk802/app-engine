"""TLS interoperability on the documented Debian nginx/Certbot deployment stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from verify_http3_tls_parity import GROUP_NAMES, server_hello_group

HOST = "play.deployment.test"
MCP_HOST = "mcp.deployment.test"
WRONG_HOST = "wrong-name.deployment.test"
ROOT = Path(__file__).resolve().parents[1]
GROUP = "X25519MLKEM768"
MCP_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def command(*args, timeout=15):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in sockets]
    finally:
        for listener in sockets:
            listener.close()


@contextmanager
def service(argv, path, **kwargs):
    with path.open("w+") as log:
        process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        try:
            yield process
        except Exception:
            log.seek(0)
            print(log.read()[-3800:], file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)


def issue_browser_certificate(root, *, intermediate=False):
    ca, ca_key = root / "browser-ca.crt", root / "browser-ca.key"
    command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1",
            "-subj", "/CN=App Engine browser lab CA", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", ca_key, "-out", ca)
    issuer, issuer_key = ca, ca_key
    if intermediate:
        issuer, issuer_key = sign_lab_certificate(
            root, "browser-issuer", "App Engine browser lab intermediate", ca, ca_key,
            "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n",
        )
    leaf, key = sign_lab_certificate(
        root, "browser", HOST, issuer, issuer_key,
        f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage=serverAuth\nsubjectAltName=DNS:{HOST}\n",
    )
    command("openssl", "verify", "-x509_strict", "-verify_hostname", HOST, "-CAfile", ca,
            *(("-untrusted", issuer) if intermediate else ()), leaf)
    if intermediate:
        chain = root / "browser-chain.pem"
        chain.write_bytes(leaf.read_bytes() + issuer.read_bytes())
        return ca, chain, key
    return ca, leaf, key


def sign_lab_certificate(root, name, common_name, issuer, issuer_key, extensions):
    csr, cert, key = (root / f"{name}.{suffix}" for suffix in ("csr", "crt", "key"))
    command("openssl", "req", "-new", "-newkey", "rsa:2048", "-noenc", "-subj", f"/CN={common_name}",
            "-keyout", key, "-out", csr)
    ext = root / f"{name}.ext"
    ext.write_text(extensions)
    command("openssl", "x509", "-req", "-in", csr, "-CA", issuer, "-CAkey", issuer_key,
            "-CAcreateserial", "-days", "1", "-extfile", ext, "-out", cert)
    return cert, key


def provision(root, state, *, browser_intermediate=False):
    ca, cert, key = issue_browser_certificate(root, intermediate=browser_intermediate)
    bundle = root / "service-certs"
    command("bash", ROOT / "scripts/setup-mtls.sh", bundle, MCP_HOST, "store.localhost", timeout=90)
    for name, usage in (("mcp-backhaul.localhost", "serverAuth"), ("gateway-client", "clientAuth")):
        command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1",
                "-subj", f"/CN={name}", "-keyout", root / f"{name}.key", "-out", root / f"{name}.crt",
                "-addext", f"subjectAltName=DNS:{name}", "-addext", "basicConstraints=critical,CA:FALSE",
                "-addext", f"extendedKeyUsage={usage}")
    settings = state / ".assistant"
    settings.mkdir(parents=True)
    bearer = os.urandom(24).hex()
    settings.joinpath("settings.json").write_text(json.dumps({
        "chat_url": "", "key_hash": hashlib.sha256(bearer.encode()).hexdigest(),
    }))
    return (ca, cert, key), bundle, bearer


def write_nginx(root, ports, browser_cert, bundle, *, combined, strict):
    browser, mcp, engine, private = ports
    certbot = Path("/usr/lib/python3/dist-packages/certbot_nginx/_internal/tls_configs/options-ssl-nginx.conf")
    dhparams = Path("/usr/lib/python3/dist-packages/certbot/ssl-dhparams.pem")
    policy = certbot.read_text()
    template = (bundle / "mcp-gateway/nginx-app-engine-mcp.conf").read_text()
    mcp_upstream = f"proxy_pass http://127.0.0.1:{engine};"
    if combined:
        mcp_upstream = (ROOT / "scripts/http3-edge/nginx-mcp-backhaul.conf.example").read_text()
        substitutions = {
            "127.0.0.1:18771": f"127.0.0.1:{private}",
            "/absolute/lab/mcp-backend-trust.pem": str(root / "mcp-backhaul.localhost.crt"),
            "/absolute/lab/gateway-backhaul.crt": str(root / "gateway-client.crt"),
            "/absolute/lab/gateway-backhaul.key": str(root / "gateway-client.key"),
        }
        for old, new in substitutions.items():
            mcp_upstream = mcp_upstream.replace(old, new)
        if strict:
            mcp_upstream = mcp_upstream.replace("# proxy_ssl_conf_command", "proxy_ssl_conf_command")
    gateway = template.replace("listen 443 ssl;", f"listen 127.0.0.1:{mcp} ssl;").replace("listen [::]:443 ssl;", "")
    gateway = gateway.replace("proxy_pass http://127.0.0.1:8770;", mcp_upstream)
    _, cert, key = browser_cert
    vhost = "" if combined else f"""
    server {{
        listen 127.0.0.1:{browser} ssl;
        http2 on;
        server_name {HOST};
        ssl_certificate {cert};
        ssl_certificate_key {key};
        include {certbot};
        ssl_dhparam {dhparams};
        client_max_body_size 2m;
        location / {{
            proxy_pass http://127.0.0.1:{engine};
            proxy_http_version 1.1;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto https;
            proxy_set_header X-Forwarded-For $remote_addr;
            proxy_set_header X-App-Engine-MTLS-Proxy "";
            proxy_read_timeout 60s;
        }}
    }}
"""
    config = root / "nginx.conf"
    config.write_text(f"""pid {root}/nginx.pid;
error_log stderr;
events {{}}
http {{
    log_format negotiated '$server_port $ssl_protocol $ssl_cipher $ssl_curve $server_protocol $status';
    access_log {root}/tls.log negotiated;
    client_body_temp_path {root}/body;
    proxy_temp_path {root}/proxy;
    {vhost}
    {gateway}
}}
""")
    return config, next(line for line in policy.splitlines() if line.lstrip().startswith("ssl_protocols ")).strip()


def engine_env(root, state, ports, browser_cert, bundle, edge, *, combined, strict):
    browser, mcp, engine, private = ports
    env = {
        "PATH": os.environ["PATH"], "HOME": str(root), "PYTHONDONTWRITEBYTECODE": "1",
        "APP_ENGINE_HOST": "127.0.0.1", "APP_ENGINE_PORT": str(browser if combined else engine),
        "APP_ENGINE_PUBLIC_ORIGIN": f"https://{HOST}",
        "APP_ENGINE_TRUST_PROXY": "0" if combined else "1",
        "APP_ENGINE_PUBLIC_APPS": "tls-fixture",
        "APP_ENGINE_APPS_DIR": str(root / "apps"), "APP_ENGINE_STATE_DIR": str(state),
        "APP_ENGINE_ADMIN_SECRET": os.urandom(24).hex(),
        "APP_ENGINE_MCP_URL": f"https://{MCP_HOST}:{mcp}/api/mcp",
        "APP_ENGINE_MCP_PROXY_SECRET": (bundle / "engine/app-engine-mcp.env").read_text().split("=", 1)[1].strip(),
    }
    if combined:
        _, cert, key = browser_cert
        env.update({
            "APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_NATIVE_HTTP3": "1",
            "APP_ENGINE_HTTP3_ADVERTISE": "1", "APP_ENGINE_HTTP3_EDGE_BINARY": str(edge),
            "APP_ENGINE_HTTP3_CERT_FILE": str(cert), "APP_ENGINE_HTTP3_KEY_FILE": str(key),
            "APP_ENGINE_HTTP3_TLS_PROFILE": "hybrid-required" if strict else "compatibility",
            "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT": str(private),
            "APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE": str(root / "mcp-backhaul.localhost.crt"),
            "APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE": str(root / "mcp-backhaul.localhost.key"),
            "APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE": str(root / "gateway-client.crt"),
        })
    return env


def ready(port, ca, process):
    endpoint = f"https://{HOST}/api/engine"
    last = "no response"
    with httpx.Client(verify=tls_context(ca), trust_env=False, timeout=0.5) as client:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and process.poll() is None:
            try:
                response = client.get(endpoint)
                if response.status_code == 200 and response.json()["name"] == "app-engine":
                    return endpoint
                last = f"HTTP {response.status_code}"
            except httpx.TransportError as error:
                last = str(error)
            time.sleep(.1)
    raise RuntimeError(f"engine did not reach certificate-verified readiness ({last})")


def tls_context(ca, identity=None):
    import ssl

    context = ssl.create_default_context(cafile=str(ca))
    if identity is not None:
        context.load_cert_chain(*identity)
    return context


def openssl_probe(host, port, ca, *policy):
    quic = "-quic" in policy
    result = subprocess.run(
        ["openssl", "s_client", "-brief", "-connect", f"127.0.0.1:{port}", "-servername", host,
         "-verify_hostname", host, "-verify_return_error", "-CAfile", ca, *policy, *(("-trace",) if quic else ())],
        input="", stdout=subprocess.PIPE if quic else subprocess.DEVNULL,
        stderr=subprocess.PIPE, text=True, errors="replace", timeout=6,
    )
    fields = dict(line.split(": ", 1) for line in result.stderr.splitlines() if ": " in line)
    verified = result.returncode == 0 and fields.get("Verification") == "OK"
    failure = None
    if not verified:
        diagnostics = result.stderr.lower()
        failure = next((label for marker, label in (
            ("hostname mismatch", "hostname_mismatch"),
            ("alert protocol version", "protocol_version_alert"),
            ("alert handshake failure", "handshake_failure_alert"),
            ("error_code=0x128", "handshake_failure_alert"),
            ("unexpected eof while reading", "peer_closed_during_handshake"),
        ) if marker in diagnostics), None)
        if failure is None:
            raise RuntimeError(f"OpenSSL returned an unexpected failure for {host}: {result.stderr[-600:]}")
    group = fields.get("Negotiated TLS1.3 group") or fields.get("Peer Temp Key", "").split(",")[0] or None
    if quic:
        group = GROUP_NAMES.get(server_hello_group(result.stdout), group)
    return {
        "verified": verified, "failure": failure, "tls": fields.get("Protocol version"),
        "cipher": fields.get("Ciphersuite"), "group": group,
    }


def check_gateway(port, bundle, bearer):
    import ssl

    url = f"https://{MCP_HOST}:{port}/api/mcp"
    ca = bundle / "atrium/ca.crt"
    correct = bundle / "atrium/atrium-client.crt", bundle / "atrium/atrium-client.key"
    other = bundle / "engine/app-engine-client.crt", bundle / "engine/app-engine-client.key"
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    auth = {"Authorization": f"Bearer {bearer}", "Accept": "application/json, text/event-stream"}
    results = {}
    with httpx.Client(verify=tls_context(ca, correct), trust_env=False, timeout=5) as client:
        for version in MCP_VERSIONS:
            response = client.post(url, headers=auth, json={
                **rpc, "method": "initialize", "params": {
                    "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "parity-lab", "version": "1"},
                },
            })
            assert response.json()["result"]["protocolVersion"] == version
            listed = client.post(url, headers={**auth, "MCP-Protocol-Version": version}, json=rpc)
            assert listed.status_code == 200 and "tools" in listed.json()["result"]
            results[version] = listed.http_version
        response = client.post(url, json=rpc)
        assert response.status_code == 401
    with httpx.Client(verify=tls_context(ca, other), trust_env=False, timeout=5) as client:
        assert client.post(url, headers=auth, json=rpc).status_code == 403
    with httpx.Client(verify=tls_context(ca), trust_env=False, timeout=5) as client:
        try:
            response = client.post(url, headers=auth, json=rpc)
        except httpx.TransportError:
            pass
        else:
            assert response.status_code in (400, 403)
    return {"protocol_versions": results, "client_provider": ssl.OPENSSL_VERSION, "expected_role_and_bearer": True}


def check_private_mcp(root, port, *, strict):
    ca = root / "mcp-backhaul.localhost.crt"
    identity = ("-cert", root / "gateway-client.crt", "-key", root / "gateway-client.key")
    result = {}
    for group in (GROUP, "X25519"):
        connection = openssl_probe("mcp-backhaul.localhost", port, ca, *identity, "-tls1_3", "-groups", group)
        expected = group == GROUP or not strict
        assert connection["verified"] == expected
        if expected:
            assert connection["group"] == group
        else:
            assert connection["failure"] in ("handshake_failure_alert", "peer_closed_during_handshake")
        result[group] = connection
    return result


def stock_strict_refusal(argv, env, ports):
    result = subprocess.run(argv, env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode != 0 and "SSLContext.set_groups and X25519MLKEM768" in result.stderr
    for port in (ports[0], ports[3]):
        with socket.socket() as client:
            assert client.connect_ex(("127.0.0.1", port)) != 0
    return {"refused_before_binding": True, "reason": "CPython 3.13 lacks SSLContext.set_groups"}


def observe(args, mode, root):
    combined, strict = mode != "conventional", mode == "hybrid-required"
    python = args.hybrid_python if strict else sys.executable
    ports = [443, *free_ports(3)]
    state = root / "state"
    browser_cert, bundle, bearer = provision(root, state, browser_intermediate=args.private_ca_browser_quic)
    ca = browser_cert[0]
    env = engine_env(root, state, ports, browser_cert, bundle, args.edge, combined=combined, strict=strict)
    start = [python, str(ROOT / "engine.py")]
    result = {}
    if strict:
        result["stock_strict"] = stock_strict_refusal([sys.executable, start[1]], env, ports)
    result["engine_provider"] = command(python, "-c", "import platform,ssl; print(platform.python_version(),ssl.OPENSSL_VERSION)")
    config, protocol_policy = write_nginx(root, ports, browser_cert, bundle, combined=combined, strict=strict)
    result["certbot_protocols"] = protocol_policy if not combined else None
    nginx = ["nginx", "-p", str(root), "-c", str(config), "-g", "daemon off;"]
    subprocess.run(("nginx", "-t", "-p", root, "-c", config), check=True, timeout=10)
    browser_port = ports[0]
    with service(start, root / "engine.log", env=env) as engine, service(nginx, root / "nginx.log"):
        url = ready(browser_port, ca, engine)
        result["mcp"] = check_gateway(ports[1], bundle, bearer)
        if combined:
            result["private_mcp"] = check_private_mcp(root, ports[3], strict=strict)
        result["openssl"] = probes(browser_port, ca, combined=combined, strict=strict)
        result["debian_curl"] = [command(
            "curl", "-fsS", "--noproxy", "*", "--max-time", "5", "--cacert", ca,
            option, "--output", "/dev/null", "--write-out", "%{http_code} %{http_version}", url,
        ) for option in ("--http1.1", "--http2")]
        assert result["debian_curl"] == ["200 1.1", "200 2"]
        if args.providers_only:
            result["browsers"] = {"status": "NOT TESTED"}
        else:
            from deployment_tls_browsers import browser_probe, probe_private_ca_quic

            result["browsers"] = browser_probe(root, url, ca, h3=combined)
            if args.private_ca_browser_quic and combined:
                result["private_ca_browser_quic"] = probe_private_ca_quic(root / "private-ca-quic", url, ca, WRONG_HOST)
        observations = [line.split(" ", 1) for line in (root / "tls.log").read_text().splitlines()]
        result["nginx_tls"] = {
            role: sorted({record for listener, record in observations if listener == str(port)})
            for role, port in (("browser", browser_port), ("mcp", ports[1]))
        }
    return result


def probes(port, ca, *, combined, strict):
    values = {}
    for name, args in {
        "default": ("-tls1_3",), "hybrid_only": ("-tls1_3", "-groups", GROUP),
        "x25519_only": ("-tls1_3", "-groups", "X25519"), "tls12_only": ("-tls1_2",),
        "wrong_name": ("-tls1_3", "-verify_hostname", "wrong.localhost"),
    }.items():
        values[name] = openssl_probe(HOST, port, ca, *args)
    assert values["default"]["verified"]
    assert values["hybrid_only"]["verified"] and values["hybrid_only"]["group"] == GROUP
    if strict:
        assert values["x25519_only"]["failure"] == "handshake_failure_alert"
    else:
        assert values["x25519_only"]["verified"] and values["x25519_only"]["group"] == "X25519"
    if combined:
        assert values["tls12_only"]["failure"] == "protocol_version_alert"
    else:
        assert values["tls12_only"]["verified"] and values["tls12_only"]["tls"] == "TLSv1.2"
    assert values["wrong_name"]["failure"] == "hostname_mismatch"
    if combined:
        values["quic"] = openssl_probe(HOST, port, ca, "-quic", "-alpn", "h3")
        assert values["quic"]["verified"] and values["quic"]["group"] == GROUP
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", type=Path, required=True)
    parser.add_argument("--hybrid-python", default="/opt/hybrid-python/bin/python")
    parser.add_argument("--providers-only", action="store_true", help="Omit desktop browsers on an unsupported host")
    parser.add_argument("--private-ca-browser-quic", action="store_true",
                        help="Test HTTP/3 with a trusted private chain in disposable browser profiles")
    args = parser.parse_args()
    if args.providers_only and args.private_ca_browser_quic:
        parser.error("--private-ca-browser-quic requires desktop browsers")
    hosts = (HOST, MCP_HOST, WRONG_HOST) if args.private_ca_browser_quic else (HOST, MCP_HOST)
    for host in hosts:
        addresses = {result[4][0] for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if addresses != {"127.0.0.1"}:
            parser.error(f"{host} must resolve only to lab loopback")
    packages = ("nginx", "openssl", "python3", "python3-certbot-nginx", "chromium", "firefox-esr")
    with args.edge.open("rb") as edge:
        edge_digest = hashlib.file_digest(edge, "sha256").hexdigest()
    result = {
        "architecture": platform.machine(), "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "browser_certificate": {
            "served_certificates": 2 if args.private_ca_browser_quic else 1,
            "trust": "fresh lab root installed only in disposable browser profiles",
        },
        "package_versions": dict(line.split(maxsplit=1) for line in command(
            "dpkg-query", "-W", "-f=${Package} ${Version}\\n", *packages,
        ).splitlines()),
        "nginx_build": subprocess.run(("nginx", "-V"), check=True, capture_output=True, text=True).stderr.splitlines()[:3],
        "edge_sha256": edge_digest,
        "lanes": {},
    }
    for mode in ("conventional", "compatibility", "hybrid-required"):
        with tempfile.TemporaryDirectory(prefix=f"deployment-{mode}-") as directory:
            result["lanes"][mode] = observe(args, mode, Path(directory))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
