"""Private Q-F01 launcher, managed session and save compatibility trial."""

from __future__ import annotations

import argparse
import base64
import errno
import hashlib
import importlib.util
import ipaddress
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

import benchmark_managed_transport as managed
import transport_benchmark_tls as tls
import verify_transport_drain as drain
import verify_transport_switch as switch
from http3_mcp_wire import BROWSER as HOST, LOCAL, MACHINE, PROTOCOLS, config_line
from verify_transport_switch import CheckFailed, require

APP = managed.APP
SAVE = f"/api/app-state/{APP}"
ROLES = ("owner", "player")
MODES = ("conventional", "go_h1", "go_h2", "go_h3")
VERSIONS = ("1.1", "1.1", "2", "3")
DOWNLOAD = bytes(range(256)) * 257 + b"\xfa"
UPLOAD = bytes(range(256)) * 4096
TOKEN = re.compile("[A-Za-z0-9_-]{43}")
HANDLE = re.compile("[0-9a-f]{32}")
PATHS = ("/", "/admin/sign-in", "/admin/players", "/api/apps", "/apps/legacy/", "/apps/legacy/data.bin",
         managed.OPEN, f"{managed.API}/apps/{APP}/preview", SAVE)
SCOPED = re.compile(r"/join/[A-Za-z0-9_-]{32}|/api/app-engine/plans/[0-9a-f]{64}/approve|"
                    r"/api/app-engine/sessions/[0-9a-f]{32}(?:/proxy/(?:health|short|upload))?")


def app_origin(app, port):
    require(app in ("", "legacy", APP) and 1024 <= port <= 65535)
    return "https://" + (app + "." if app else "") + f"{HOST}:{port}"


def payload(root, value):
    if value is None:
        return ""
    if value is UPLOAD:
        kind, data = "application/octet-stream", config_line("data-binary", "@" + str(root / "upload"))
    elif isinstance(value, dict):
        kind, data = "application/json", config_line("data-raw", json.dumps(value))
    else:
        kind, data = "application/x-www-form-urlencoded", config_line("data-raw", value)
    return config_line("header", "Content-Type: " + kind) + config_line("header", "Expect:") + data


class Client:
    """One curl invocation per observation. Only fixed options go in argv."""

    def __init__(self, root, curl, port, version, hidden):
        self.root, self.curl, self.port, self.version = root, curl, port, version
        self.origin, self.hidden, self.statuses = app_origin("", port), hidden, []

    def call(self, role, path, status=200, *, method="GET", app="", origin=None, headers=(), value=None, raw=False):
        require(role in ROLES and method in ("GET", "POST", "PUT", "DELETE")
                and (path in PATHS or SCOPED.fullmatch(path)))
        base = app_origin(app, self.port)
        jar = self.root / (role + ".cookies")
        login = status == 303
        recipe = (config_line("url", base + path) + config_line("request", method)
                  + config_line("resolve", base.removeprefix("https://") + ":" + LOCAL)
                  + config_line("cacert", str(self.root / "ca.pem"))
                  + config_line("cookie-jar" if login else "cookie", str(jar))
                  + config_line("header", "Origin: " + (origin or base))
                  + "".join(config_line("header", item) for item in headers) + payload(self.root, value))
        done = subprocess.run([
            self.curl, "-q", "--silent", "--ipv4", "--globoff", "--noproxy", "*", "--proto", "=https",
            "--tlsv1.3", "--tls-max", "1.3", "--max-time", "10", "--max-filesize", "1048576",
            PROTOCOLS[self.version], "--config", "-", "--write-out",
            "\\n%{response_code} %{http_version} %{ssl_verify_result} %{remote_ip} %{remote_port} %{size_download}",
        ], input=recipe.encode(), capture_output=True, timeout=12,
            env={"PATH": os.environ["PATH"], "HOME": str(self.root), "LC_ALL": "C"})
        require(done.returncode == 0)
        body, meta = done.stdout.rsplit(b"\n", 1)
        require(meta == f"{status} {self.version} 0 {LOCAL} {self.port} {len(body)}".encode())
        if login:
            cookie, = [line.split("\t") for line in jar.read_text().splitlines() if line.startswith("#HttpOnly_")]
            require(cookie[:4] == ["#HttpOnly_." + HOST, "TRUE", "/", "TRUE"] and cookie[5] == "app_engine_session"
                    and TOKEN.fullmatch(cookie[6]))
            self.hidden.append(cookie[6])
        self.statuses.append(status)
        return body if raw or not body else json.loads(body, object_pairs_hook=switch.unique)


def launcher(client, role):
    page = client.call(role, "/", raw=True).decode()
    admin, = re.findall(r"'X-App-Engine-Admin':'([A-Za-z0-9_-]*)'", page)
    require(f"const ENGINE_ROLE='{role}'," in page and bool(admin) == (role == "owner"))
    client.hidden.append(admin)
    return ("X-App-Engine-Admin: " + admin,)


def enroll(client, secret):
    client.call("owner", "/admin/sign-in", 303, method="POST", value=urlencode({"secret": secret}))
    admin = launcher(client, "owner")
    created = client.call("owner", "/admin/players", 201, method="POST", headers=admin,
                          value={"username": "fixture-player", "apps": [APP]})
    invite = created["invite"].removeprefix(client.origin)
    require(created["invite"] == client.origin + invite and re.fullmatch(r"/join/[A-Za-z0-9_-]{32}", invite))
    password = secrets.token_urlsafe(24)
    client.hidden.extend([password, invite[6:]])
    client.call("player", invite, 303, method="POST", value=urlencode({"password": password, "confirm": password}))
    return admin


def approve(client, admin):
    refusal = client.call("owner", managed.OPEN, 409, method="POST", value={})["detail"]
    plan = client.call("owner", f"{managed.API}/apps/{APP}/preview", method="POST", headers=admin, value={})
    fingerprint = plan["fingerprint"]
    require(refusal["code"] == "approval_required" and refusal["fingerprint"] == fingerprint
            and re.fullmatch("[0-9a-f]{64}", fingerprint) and plan["approval_required"] is True
            and plan["scope"] == {"app_id": APP, "target_id": "web", "subject_id": None, "instance_id": None})
    client.hidden.append(fingerprint)
    path = f"{managed.API}/plans/{fingerprint}/approve"
    client.call("player", path, 404, method="POST", value={})
    client.call("owner", path, 204, method="POST", headers=admin)


def listing(client, role):
    rows = client.call(role, "/api/apps")
    apps = switch.unique([(row["id"], row) for row in rows])
    require(set(apps) == ({APP, "legacy"} if role == "owner" else {APP}))
    tokens = {}
    for name, row in apps.items():
        label, icon = ("Managed Transport Benchmark", "B") if name == APP else ("Legacy", "L")
        prefix = f"{app_origin(name, client.port)}/apps/{name}/#atrium_state_token="
        token = row["url"].removeprefix(prefix)
        require((row["label"], row["icon"]) == (label, icon) and row.get("engine_managed", False) is (name == APP)
                and row["url"] == prefix + token and TOKEN.fullmatch(token))
        tokens[name] = token
        client.hidden.append(token)
    require(len(set(tokens.values())) == len(tokens))
    return "X-App-State-Token: " + tokens[APP]


def open_session(client, role):
    session = client.call(role, managed.OPEN, method="POST", value={})
    require(session["app_id"] == APP and HANDLE.fullmatch(session["launch_id"])
            and HANDLE.fullmatch(session["session_id"]))
    client.hidden.extend([session["session_id"], session["launch_id"]])
    return session


def managed_access(client, witness, previous):
    sessions = {role: open_session(client, role) for role in ROLES}
    owner, player = sessions.values()
    require(owner["session_id"] != player["session_id"] and owner["launch_id"] == player["launch_id"])
    health = managed.session_path(owner, "health")
    identity = client.call("owner", health, app=APP)
    require(identity["ok"] is True and type(identity["pid"]) is int and identity["pid"] > 1)
    witness.active(identity["pid"])
    require(client.call("player", managed.session_path(player, "health"), app=APP) == identity)
    client.call("player", health, 404, app=APP)
    client.call("owner", health, 403, app=APP, origin=client.origin)
    if previous:
        require(owner["launch_id"] != previous["launch_id"])
        client.call("owner", managed.session_path(previous, "health"), 404, app=APP)
    else:
        nonce = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        client.hidden.append(nonce)
        upgrade = ("Connection: Upgrade", "Upgrade: websocket", "Sec-WebSocket-Version: 13",
                   "Sec-WebSocket-Key: " + nonce)
        refusal = client.call("owner", health, 400, app=APP, headers=upgrade)
        require(refusal["detail"]["code"] == "websocket_route_required")
    return sessions


def state(role, generation):
    return {} if generation < 0 else {"note": f"disposable-{role}-{generation}"}


def reopen(client, sessions, tokens, index):
    require(tokens["owner"] != tokens["player"])
    client.call("owner", SAVE, 403, app=APP)
    client.call("player", SAVE, 403, app=APP, headers=(tokens["owner"],))
    for role in ROLES:
        headers = (tokens[role],)
        require(client.call(role, SAVE, app=APP, headers=headers) == state(role, index - 1))
        saved = client.call(role, SAVE, method="PUT", value=state(role, index), app=APP, headers=headers)
        require(saved == {"ok": True})
    issued = {session["session_id"] for session in sessions.values()}
    for role in ROLES:
        closed = sessions[role]
        client.call(role, f"{managed.API}/sessions/{closed['session_id']}", 204, method="DELETE")
        if role == "owner":
            client.call(role, managed.session_path(closed, "short"), 404, app=APP)
        session = sessions[role] = open_session(client, role)
        require(session["session_id"] not in issued and session["launch_id"] == closed["launch_id"])
        issued.add(session["session_id"])
        require(client.call(role, managed.session_path(session, "short"), app=APP) == {"ok": True})
        require(client.call(role, SAVE, app=APP, headers=(tokens[role],)) == state(role, index))


def workflow(client, witness, index, previous, secret, cell):
    require((index == 0) == (previous is None))
    cell["phase"] = "launcher"
    admin = enroll(client, secret) if index == 0 else launcher(client, "owner")
    launcher(client, "player")
    tokens = {role: listing(client, role) for role in ROLES}
    cell["phase"] = "static"
    require(client.call("owner", "/apps/legacy/", app="legacy", raw=True) == switch.STATIC)
    require(client.call("owner", "/apps/legacy/data.bin", app="legacy", raw=True) == DOWNLOAD)
    client.call("owner", "/apps/legacy/", 403)
    client.call("player", "/apps/legacy/", 404, app="legacy")
    if index == 0:
        cell["phase"] = "approval"
        approve(client, admin)
    cell["phase"] = "sessions"
    sessions = managed_access(client, witness, previous)
    cell["phase"] = "saves"
    reopen(client, sessions, tokens, index)
    cell["phase"] = "uploads"
    for role in ROLES:
        reply = client.call(role, managed.session_path(sessions[role], "upload"), method="POST", app=APP, value=UPLOAD)
        require(reply == {"bytes": len(UPLOAD), "sha256": hashlib.sha256(UPLOAD).hexdigest()})
    return sessions["owner"]


def fixture(root):
    """Keep the switch fixture's single-child witness. Isolate the two TLS roles."""
    from app_engine.http3_lab import _issue_role, _write_private

    switch.seed(root)
    (root / "apps/legacy/data.bin").write_bytes(DOWNLOAD)
    (root / "upload").write_bytes(UPLOAD)
    (root / "server.pem").rename(root / "backhaul.pem")
    (root / "server.key").rename(root / "backhaul.key")
    # No gateway is run. The private backhaul requires a separate client leaf.
    _, client, _ = _issue_role(secrets.token_hex(8), "unused", ExtendedKeyUsageOID.CLIENT_AUTH)
    _write_private(root / "gateway.pem", client)
    return browser_identity(root)


def browser_identity(root):
    issuer = ec.generate_private_key(ec.SECP256R1())
    leaf = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Private launcher CA")])
    now = datetime.now(timezone.utc)
    base = (x509.CertificateBuilder().issuer_name(name)
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1)))
    key_id = x509.SubjectKeyIdentifier.from_public_key(issuer.public_key())
    ca = (base.subject_name(name).public_key(issuer.public_key()).serial_number(x509.random_serial_number())
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
          .add_extension(key_id, critical=False).sign(issuer, hashes.SHA256()))
    names = [x509.DNSName(host) for host in (HOST, "legacy." + HOST, APP + "." + HOST)]
    names.append(x509.IPAddress(ipaddress.IPv4Address(LOCAL)))
    server = (base.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
              .public_key(leaf.public_key()).serial_number(x509.random_serial_number())
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.SubjectAlternativeName(names), critical=False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=True)
              .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(key_id), critical=False)
              .sign(issuer, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (root / "ca.pem").write_bytes(ca.public_bytes(pem))
    (root / "server.pem").write_bytes(server.public_bytes(pem))
    (root / "server.key").write_bytes(leaf.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(root / "ca.pem"))
    context.set_alpn_protocols(["http/1.1"])
    return context


def conventional_config(port, backend):
    config = tls._nginx_config(port, backend).replace(
        "http {", "http {\n    map $http_upgrade $connection_upgrade { default upgrade; '' ''; }"
    ).replace("        location / {", "        location = /api/mcp { return 404; }\n        location / {").replace(
        'proxy_set_header Connection "";', 'proxy_set_header X-App-Engine-MTLS-Proxy "";\n'
        '            proxy_set_header Upgrade $http_upgrade;\n'
        '            proxy_set_header Connection $connection_upgrade;')
    require(re.findall(r"\blisten\s+([^;]+);", config) == [f"{LOCAL}:{port} ssl"]
            and f"server {LOCAL}:{backend};" in config and "proxy_set_header Host $http_host;" in config
            and 'proxy_set_header X-App-Engine-MTLS-Proxy "";' in config and "location = /api/mcp" in config)
    return config


def combined_port(log, port, private):
    output = drain.bounded_log(log, [])
    match = re.search(rb"App Engine Go lab ready at https://127\.0\.0\.1:(\d+) "
                      rb"\(backhaul https://127\.0\.0\.1:(\d+), MCP backhaul https://127\.0\.0\.1:(\d+)\)", output)
    if match:
        backend = int(match[2])
        require(int(match[1]) == port and int(match[3]) == private and 1024 <= backend <= 65535)
        return backend
    return None


def ready(owner, log, port, private):
    until = time.monotonic() + 15
    while owner.poll() is None and time.monotonic() < until:
        if backend := combined_port(log, port, private):
            return backend
        time.sleep(.025)
    raise CheckFailed


def retired(ports):
    """Observe all recorded listeners even when an earlier check failed."""
    tcp = []
    for port in ports:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
                check.settimeout(.25)
                result = check.connect_ex((LOCAL, port))
            tcp.append({errno.ECONNREFUSED: "refused", 0: "listening"}.get(result, "error"))
        except OSError:
            tcp.append("error")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.bind((LOCAL, ports[0]))
    except OSError:
        return tcp, "error"
    return tcp, "rebound"


def release_ports(ports, go, log, child_log, cell):
    cell["ports_released"] = False
    try:
        try:
            if go and len(ports) == 2 and log.exists() and (backend := combined_port(log, *ports)):
                ports.append(backend)
        finally:
            if child_log.exists():
                for port in drain.BIND.findall(drain.bounded_log(child_log, [])):
                    require(1024 <= int(port) <= 65535)
                    ports.append(int(port))
    finally:
        tcp, udp = retired(ports)
        cell.update(tcp_release=tcp, udp_release=udp, tcp_released=tcp.count("refused"))
    cell["ports_released"] = (len(set(ports)) == len(ports) == len(tcp) == cell["tcp_released"] == 3 + int(go)
                              and udp == "rebound")


def audit(engine, edge, version, statuses):
    # probeUpstream calls the authenticated engine before the frontend
    # handler exists. Its count remains after 32 user rows evict its trace.
    go = edge is not None
    ingress = "edge" if go else "direct"
    probes = engine["by_route"].get("/api/engine", 0)
    completed = engine["reports"]["completed"]
    traces = engine["traces"]
    require(probes == int(go) and completed == len(statuses) + probes
            and engine["by_ingress"] == {ingress: completed} and engine["by_http"] == {"1.1": completed}
            and engine["reports"]["limited"] == engine["reports"]["reaped"] == 0
            and engine["cleanup"] == {"recovery_attempts": 0, "incomplete_launches": 0}
            and [row["status"] for row in traces] == statuses[-32:]
            and all(row["outcome"] == "terminal_send_returned" and row["ingress"] == ingress
                    and row["asgi_http"] == "1.1" and row["route"] != "/api/engine" for row in traces)
            and sum(row["request_bytes"] == len(UPLOAD) and row["route"] == "/api/app-engine/*"
                    and row["status"] == 200 for row in traces) == 2)
    launches = [r for r in engine["executions"] if r["event"] in ("ready", "failed", "stopping", "stopped")]
    require([r["event"] for r in launches] == ["ready", "stopping", "stopped"]
            and len({r["execution"] for r in launches}) == 1 and launches[0]["execution"])
    proof = {"engine_completed": completed, "private_readiness": probes,
             "paired_strict_exchanges": 0, "private_alpn": None}
    if go:
        routes = Counter(row["route"] for row in traces)
        routes["/api/engine"] += 1
        require(engine["by_route"] == routes and len(statuses) == 32)
        proof.update(join_edge(traces, edge, version))
    return proof


def join_edge(traces, edge, version):
    pairs = drain.diagnostics.edge_pairs(edge)
    require(edge["completed"] == len(pairs) == len(traces) == 32
            and set(pairs) == {row["request_id"] for row in traces})
    private = {"http/1.1": 0, "missing": 0}
    for row in traces:
        pair = pairs[row["request_id"]]
        require(pair["outcome"] == ("rejected" if row["status"] >= 400 else "ok")
                and pair["protocol"] == pair["frontend"]["alpn"] == drain.ALPN[version])
        # The Go diagnostic reports "none" for an empty NegotiatedProtocol.
        # The ASGI HTTP version cannot substitute for an observed TLS ALPN.
        observed = pair["backhaul"]["alpn"]
        private["missing" if observed == "none" else observed] += 1
    return {"paired_strict_exchanges": len(pairs), "private_alpn": private}


def shutdown(log, owner, child_log, child, client, go):
    require(owner.returncode in ((0,) if go else (0, -signal.SIGTERM)))
    data = drain.bounded_log(log, client.hidden)
    # Combined Go has two Uvicorn servers and exactly one application lifespan.
    starts = f"Started server process [{owner.pid}]".encode()
    stops = f"Finished server process [{owner.pid}]".encode()
    require(data.count(starts) == data.count(stops) == 1 + int(go)
            and data.count(b"Application startup complete.") == data.count(b"Application shutdown complete.") == 1
            and data.index(starts) < data.index(b"Application startup complete.") <
            data.index(b"Application shutdown complete.") < data.rindex(stops) and b"ERROR:" not in data)
    drain.uvicorn_exit(drain.bounded_log(child_log, client.hidden), child)
    engine, edge = drain.diagnostics.parse(log, edge=go)
    proof = audit(engine, edge, client.version, client.statuses)
    child_log.unlink()
    return proof


class Lab:
    def __init__(self, root, tools, ports):
        require(len(set(ports)) == len(ports) == 3 and all(1024 <= port <= 65535 for port in ports))
        self.root, self.tools = root, tools
        self.port, self.backend, self.private = ports
        self.secret, self.assertion = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.hidden = [self.secret, self.assertion]

    def environment(self, go):
        env = switch.environment(self.root, self.tools.edge, "hidden_h3" if go else "rollback")
        env.update(APP_ENGINE_PUBLIC_ORIGIN=app_origin("", self.port), APP_ENGINE_APP_ORIGINS="subdomain",
                   APP_ENGINE_PUBLIC_APPS=f"legacy,{APP}", APP_ENGINE_ADMIN_SECRET=self.secret,
                   APP_ENGINE_PORT=str(self.port if go else self.backend))
        if go:
            env.update(APP_ENGINE_TRUST_PROXY="0", APP_ENGINE_MCP_PROXY_SECRET=self.assertion,
                       APP_ENGINE_MCP_URL=f"https://{MACHINE}:{self.backend}/api/mcp",
                       APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT=str(self.private),
                       APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE=str(self.root / "backhaul.pem"),
                       APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE=str(self.root / "backhaul.key"),
                       APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE=str(self.root / "gateway.pem"))
        return env

    @contextmanager
    def conventional(self):
        (self.root / "nginx.conf").write_text(conventional_config(self.port, self.backend))
        argv = [self.tools.nginx, "-p", f"{self.root}/", "-c", "nginx.conf", "-e", "stderr"]
        log = self.root / "nginx.log"
        with switch.owned(argv, tls.NGINX_ENV, log, self.hidden) as nginx:
            tls._wait_for_tls(nginx, log, self.port, self.context)
            yield
            require(nginx.poll() is None)
        require(nginx.returncode == 0)

    def generation(self, index, previous, cell):
        go = index != 0
        client = Client(self.root, self.tools.curl, self.port, VERSIONS[index], self.hidden)
        ports = [self.port, self.private if go else self.backend]
        log, child_log = self.root / (MODES[index] + ".log"), self.root / "child.log"
        cell.update(phase="startup", ports_released=False)
        try:
            with switch.watched_engine(self.root, self.environment(go), log, self.hidden, cell) as (owner, witness):
                if go:
                    ports.append(ready(owner, log, self.port, self.private))
                else:
                    drain.ready(owner, log, self.backend, False)
                with nullcontext() if go else self.conventional():
                    session = workflow(client, witness, index, previous, self.secret, cell)
                    require(owner.poll() is None)
                    cell["phase"] = "cleanup"
                    started = time.monotonic_ns()
        finally:
            with drain.defer_interrupts():
                release_ports(ports, go, log, child_log, cell)
        require(cell.get("managed_child_released") is True and cell["ports_released"])
        cell.update(shutdown(log, owner, child_log, witness.observed, client, go))
        elapsed = time.monotonic_ns() - started
        require(0 < elapsed <= drain.CLEANUP)
        cell.update(phase="complete", status="PASS", http=client.version, requests=len(client.statuses),
                    frontend_alpn=drain.ALPN[client.version], tls="1.3", shared_child=True,
                    standing_approval=go, origin_denied=403, principal_denied=404, save_capability_denied=403,
                    verified_uploads=2,
                    launcher_roles=2, isolated_saves=2, stale_after_restart=404 if go else None,
                    cleanup_ns=elapsed)
        return session


def inputs(options):
    from importlib.metadata import version

    require(sys.platform in ("darwin", "linux") and platform.machine() in ("arm64", "aarch64")
            and os.geteuid() != 0 and sys.version_info[:3] == (3, 15, 2)
            and all(path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
                    for path in (options.edge, options.curl, options.nginx))
            and not any(importlib.util.find_spec(name) for name in ("websockets", "wsproto", "httptools")))
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).set_groups("X25519MLKEM768")
    if options.manifest:
        record = switch.verify_manifest(options)
    else:
        checked = drain.inputs(options)
        record = {"source": checked["source"], "edge_sha256": checked["edge"]["sha256"],
                  "curl_sha256": checked["curl_sha256"]}
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C"}
    nginx = subprocess.run([options.nginx, "-V"], env=env, capture_output=True, timeout=5, check=True).stderr
    curl = subprocess.check_output([options.curl, "-q", "--version"], env=env, timeout=5, stderr=subprocess.DEVNULL)
    server = re.search(rb"nginx/([0-9.]{1,24})\b", nginx)
    client = re.match(rb"curl ([0-9.]{1,24}) ", curl)
    require(server and client and b"--with-http_ssl_module" in nginx
            and b"HTTP2" in curl.split() and b"HTTP3" in curl.split())
    pins = {"uv_lock": "uv.lock", "requirements": "requirements.txt", "project": "pyproject.toml",
            "go_mod": "scripts/http3-edge/go.mod", "go_sum": "scripts/http3-edge/go.sum"}
    packages = {k: version(k) for k in ("uvicorn", "fastapi", "starlette", "httpx", "h11", "cryptography")}
    requirements = (drain.ROOT / "requirements.txt").read_text().splitlines()
    for name, installed in packages.items():
        require(re.fullmatch("[0-9.]{1,24}", installed)
                and any(row.startswith(f"{name}=={installed} ") and "python_full_version < '3.11'" not in row
                        for row in requirements))
    return {**record, "os": sys.platform, "arch": platform.machine(), "python": "3.15.2",
            "python_sha256": switch.digest(Path(sys.executable)), "openssl": list(ssl.OPENSSL_VERSION_INFO),
            "curl": client[1].decode(), "nginx": server[1].decode(), "nginx_sha256": switch.digest(options.nginx),
            "locks_sha256": {key: switch.digest(drain.ROOT / name) for key, name in pins.items()}, "packages": packages}


def exercise(options, report):
    with tempfile.TemporaryDirectory(prefix="legacy-transport-") as folder:
        root = Path(folder).resolve()
        lab = Lab(root, options, drain.diagnostics.deploy.free_ports(3))
        lab.context = fixture(root)
        previous = None
        for index, mode in enumerate(MODES):
            report["phase"] = mode
            cell = report["cases"][mode] = {"status": "FAIL"}
            previous = lab.generation(index, previous, cell)
        report["phase"] = "removal"
    require(not root.exists())
    report.update(removed=True, websocket_refusal=400, strict_group="X25519MLKEM768",
                  approval={"unapproved_open": 409, "player": 404, "owner": 204},
                  static_sha256=hashlib.sha256(switch.STATIC).hexdigest(),
                  download_sha256=hashlib.sha256(DOWNLOAD).hexdigest(), upload_bytes=len(UPLOAD),
                  upload_sha256=hashlib.sha256(UPLOAD).hexdigest())
    drain.clean_output(json.dumps(report).encode(), lab.hidden)


def measure(options):
    report = {"schema": "app-engine.transport-legacy.v1", "test": "Q-F01", "go_default": False,
              "release": "BLOCKED", "browser": "separate", "phase": "preflight", "status": "BLOCKED", "cases": {}}
    try:
        report["inputs"] = inputs(options)
        report["phase"] = "fixture"
        exercise(options, report)
        report["phase"] = "postflight"
        require(inputs(options) == report["inputs"] and list(report["cases"]) == list(MODES)
                and all(cell["status"] == "PASS" for cell in report["cases"].values()) and report["removed"])
        report.update(phase="complete", status="PASS")
    except (Exception, KeyboardInterrupt, SystemExit):
        report["status"] = "BLOCKED" if report["phase"] == "preflight" else "FAIL"
        logging.error("Q-F01 trial %s", report["status"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("edge", "curl"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    options = parser.parse_args()
    options.source = drain.ROOT
    options.nginx = Path(shutil.which("nginx") or "")
    sys.path.insert(0, str(drain.ROOT))
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    os.environ.update(GOTOOLCHAIN="local", GOPROXY="off")
    signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    report = measure(options)
    data = json.dumps(report, sort_keys=True)
    if len(data) > 8192:
        report = {"status": "FAIL", "release": "BLOCKED", "go_default": False}
        data = json.dumps(report)
    print(data)
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
