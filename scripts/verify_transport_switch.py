"""Offline-package Q-O01 rehearsal. All listeners and clients use IPv4 loopback."""
from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import json
import logging
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("engine.py", "launcher.html", "model-registry.json", "app.schema.json", "pyproject.toml",
         "requirements.txt", "uv.lock")
TREES = ("app_engine", "knowledge", "scripts")
LOCAL = "127.0.0.1"
MODES = ("default", "occupied", "tcp_only", "hidden_h3", "advertised", "rollback")
STEPS = ("trigger", "sent", "eof", "stopped", "released", "tcp_ready", "cached", "cleared", "fresh",
         "authorized", "retire", "removed")
SECOND = 1_000_000_000
STATIC = b"<!doctype html><title>Disposable legacy app</title>"
SAVE = {"note": "synthetic-switch-save"}


class CheckFailed(Exception):
    """Only the current fixed stage is exposed on failure."""


def require(ok):
    if not ok:
        raise CheckFailed


def unique(items):
    require(len(items) == len(dict(items)))
    return dict(items)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_manifest(options):
    source = options.source.resolve(strict=True)
    with options.manifest.open("rb") as stream:
        raw = stream.read(1024 * 1024)
    require(len(raw) < 1024 * 1024)
    data = json.loads(raw, object_pairs_hook=unique)
    require(set(data) == {"schema", "source", "edge_sha256", "curl_sha256", "files"}
            and data["schema"] == "app-engine.switch-inputs.v1" and re.fullmatch("[a-f0-9]{40}", data["source"]))
    for name in ("edge", "curl"):
        binary = getattr(options, name)
        require(binary.is_absolute() and binary.is_file() and os.access(binary, os.X_OK)
                and digest(binary) == data[name + "_sha256"])
    # Enumerate trusted roots. Never open a path provided by an input JSON field.
    for entry in source.iterdir():
        require(entry.name in FILES or entry.name in TREES
                or (entry.name == ".venv" and entry.is_dir() and not entry.is_symlink()))
    files = [source / name for name in FILES]
    for tree in TREES:
        folder = source / tree
        require(folder.is_dir() and not folder.is_symlink())
        for path in folder.rglob("*"):
            require(not path.is_symlink() and path.name != "__pycache__" and path.suffix != ".pyc")
            if not path.is_dir():
                files.append(path)
    require(all(path.is_file() and not path.is_symlink() for path in files))
    entries = {path.relative_to(source).as_posix(): digest(path) for path in files}
    require({"app_engine/__main__.py", "scripts/verify_transport_switch.py", "knowledge/tutors.json"} <= entries.keys()
            and entries == data["files"])
    return {"source": data["source"], "files_checked": len(entries), "manifest_sha256": hashlib.sha256(raw).hexdigest(),
            "edge_sha256": data["edge_sha256"], "curl_sha256": data["curl_sha256"]}


def preflight(options):
    require(sys.platform in ("darwin", "linux") and platform.machine() in ("arm64", "aarch64")
            and os.getuid() != 0 and sys.version_info[:3] == (3, 15, 2) and options.source.resolve() == ROOT)
    info = verify_manifest(options)
    options.nginx = Path(shutil.which("nginx")).resolve(strict=True)
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C"}
    output = subprocess.run([options.nginx, "-V"], check=True, capture_output=True, timeout=5, env=env).stderr
    nginx = re.search(rb"nginx/([0-9.]{1,24})\b", output)
    curl = subprocess.check_output([options.curl, "-q", "--version"], stderr=subprocess.DEVNULL, timeout=5, env=env)
    client = re.match(rb"curl ([0-9.]{1,24}) ", curl)
    require(client and nginx and b"--with-http_v2_module" in output and b"--with-http_ssl_module" in output
            and all(flag in curl.split() for flag in (b"HTTP2", b"HTTP3", b"alt-svc")))
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).set_groups("X25519MLKEM768")
    return {**info, "os": sys.platform, "arch": platform.machine(), "python": "3.15.2",
            "openssl": list(ssl.OPENSSL_VERSION_INFO), "nginx": nginx[1].decode(),
            "nginx_sha256": digest(options.nginx), "curl": client[1].decode()}


def environment(root, edge, mode):
    from benchmark_transport import engine_environment

    require(mode in MODES)
    env = engine_environment(root)
    env.update(APP_ENGINE_PROCESS_ISOLATION="legacy", APP_ENGINE_TRANSPORT_DIAGNOSTICS="1",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    if mode == "rollback":
        # Only this conventional backend sits behind the private HTTPS proxy.
        env["APP_ENGINE_TRUST_PROXY"] = "1"
    if mode not in ("default", "rollback"):
        env.update(APP_ENGINE_TRANSPORT_PROFILE="go-lab", APP_ENGINE_HTTP3_TLS_PROFILE="hybrid-required",
                   APP_ENGINE_HTTP3_EDGE_BINARY=str(edge), APP_ENGINE_HTTP3_CERT_FILE=str(root / "server.pem"),
                   APP_ENGINE_HTTP3_KEY_FILE=str(root / "server.key"))
        if mode != "tcp_only":
            env["APP_ENGINE_NATIVE_HTTP3"] = "1"
        if mode == "advertised":
            env["APP_ENGINE_HTTP3_ADVERTISE"] = "1"
    return env


def check_cache(path, port, active, *, now=None):
    with path.open("rb") as stream:
        data = stream.read(4096)
    require(len(data) < 4096)
    rows = [row for row in data.decode("ascii").splitlines() if row and not row.startswith("#")]
    if not active:
        require(not rows)
        return
    require(len(rows) == 1 and rows[0].split()[:6] == ["h2", LOCAL, str(port), "h3", LOCAL, str(port)])
    match = re.search(r' "(\d{8} \d{2}:\d{2}:\d{2})" \d+ \d+$', rows[0])
    require(match)
    expires = datetime.strptime(match[1], "%Y%m%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    require(0 < expires - (time.time() if now is None else now) <= 60)


def check_response(raw, http, advertisement, port):
    require(len(raw) < 16384)
    message, metadata = raw.rsplit(b"\n", 1)
    headers, body = message.split(b"\r\n\r\n", 1)
    first, *fields = headers.split(b"\r\n")
    alts = [v.strip() for field in fields for k, _, v in [field.partition(b":")] if k.lower() == b"alt-svc"]
    expected = {"none": [], "clear": [b"clear"], "h3": [f'h3=":{port}"; ma=60'.encode()]}
    require(metadata == f"{http} 200 0".encode() and first.split()[:2] == [f"HTTP/{http}".encode(), b"200"]
            and alts == expected[advertisement] and json.loads(body, object_pairs_hook=unique)["name"] == "app-engine")
    return {"http": http, "status": 200, "tls_verified": True, "advertisement": advertisement}


def probe(options, root, port, http, advertisement, cache=None, *, automatic=False):
    # A forced --http2 would suppress the cached HTTP/3 attempt on some clients.
    flags = [] if automatic else [{"1.1": "--http1.1", "2": "--http2", "3": "--http3-only"}[http]]
    if cache:
        flags.extend(["--alt-svc", cache])
    done = subprocess.run([options.curl, "-q", "--noproxy", "*", "--silent", "--include", "--max-time", "3",
                           "--max-filesize", "4096", "--tlsv1.3", "--tls-max", "1.3", "--cacert", root / "ca.pem",
                           *flags, "--write-out", "\n%{http_version} %{response_code} %{ssl_verify_result}",
                           f"https://{LOCAL}:{port}/api/engine"], capture_output=True, timeout=5,
                          env={"PATH": os.environ["PATH"], "HOME": str(root)})
    if advertisement == "timeout":
        require(done.returncode == 28 and done.stdout.startswith(b"\n0 000 "))
        return {"exit": 28, "status": 0}
    require(done.returncode == 0)
    return check_response(done.stdout, http, advertisement, port)


@contextmanager
def udp_reservation(port):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sink:
        sink.bind((LOCAL, port))
        yield sink


def attempts(sink, expected):
    from verify_http3_private_policy import attempted_udp

    return attempted_udp(sink, "cached" if expected else "no_cache")


def check_times(times):
    require(set(times) == set(STEPS) and all(type(v) is int and v > 0 for v in times.values())
            and all(times[a] < times[b] for a, b in zip(STEPS, STEPS[1:])))
    rollback = times["authorized"] - times["trigger"]
    before, after = times["released"] - times["trigger"], times["removed"] - times["retire"]
    require(rollback <= 120 * SECOND and times["stopped"] - times["trigger"] <= 5 * SECOND
            and max(before, after) <= 10 * SECOND)
    return {"rollback_ns": rollback, "native_release_ns": before, "restored_release_ns": after}


def measure(options):
    report = {"schema": "app-engine.switch.v1", "test_id": "Q-O01", "scope": "staged-loopback-legacy",
              "go_default": False, "release": "BLOCKED", "status": "BLOCKED", "stage": "preflight",
              "modes": {name: {"status": "NOT TESTED"} for name in MODES}}
    try:
        report["inputs"] = preflight(options)
        exercise(options, report)
        report["stage"] = "integrity"
        require(preflight(options) == report["inputs"])
        report.update(status="PASS", stage="complete")
    except (Exception, KeyboardInterrupt, SystemExit, asyncio.CancelledError) as error:
        logging.error("Switch verification incomplete")
        report["reason"] = "unverified" if isinstance(error, Exception) else "interrupted"
        if report["stage"] != "preflight":
            report["status"] = "FAIL"
            if report["stage"] in MODES:
                report["modes"][report["stage"]]["status"] = "FAIL"
    return report


@contextmanager
def owned(argv, env, log, hidden):
    import verify_transport_drain as drain

    with log.open("xb") as out:
        child = None
        try:
            with drain.defer_interrupts():
                child = subprocess.Popen(argv, cwd=ROOT, env=env, start_new_session=True,
                                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            yield child
        finally:
            if child is not None:
                with drain.defer_interrupts():
                    try:
                        drain.reap_owner(child)
                    finally:
                        require(drain.join_groups(child, [child.pid]))
                    drain.bounded_log(log, hidden)


class ChildWitness:
    """Observe the separately supervised, single-process managed fixture without signalling it."""

    def __init__(self, gate, owner, cell):
        self.gate, self.owner, self.cell = gate, owner, cell
        self.root = Path(gate.name).parent
        self.ledger = self.observed = None

    def identity(self):
        raw = os.pread(self.gate.fileno(), 32, 0)
        if not raw:
            return None
        require(re.fullmatch(rb"[1-9][0-9]{0,9}", raw) and int(raw) > 1 and int(raw) != self.owner.pid)
        return int(raw)

    def free(self):
        import fcntl

        try:
            # Once acquired, keep the lock through retirement to exclude a late launch.
            fcntl.flock(self.gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def active(self, pid):
        import verify_transport_drain as drain

        self.ledger = drain.diagnostics.owned_ledger(self.root, self.owner.pid)
        if self.ledger is not None:
            require(set(json.loads(self.ledger[1])["groups"]) == {str(pid)})
        require(self.identity() == pid and not self.free() and os.getpgid(pid) == pid)
        self.observed = pid

    def join(self, deadline):
        while True:
            if self.free():
                pid = self.identity()
                require(self.observed is None or pid == self.observed)
                if pid is None:
                    require(time.monotonic_ns() <= deadline)
                    return
                try:
                    os.getpgid(pid)
                except ProcessLookupError:
                    require(time.monotonic_ns() <= deadline)
                    self.cell["managed_child_released"] = True
                    return
            require(time.monotonic_ns() < deadline)
            time.sleep(.01)

    def retire(self):
        import verify_transport_drain as drain

        remaining = None
        confirmed = False
        try:
            try:
                remaining = drain.diagnostics.owned_ledger(self.root, self.owner.pid)
            finally:
                self.join(time.monotonic_ns() + 4 * SECOND)
            require(self.owner.poll() is not None and remaining is None)
            confirmed = True
        finally:
            if not confirmed:
                self.cell.setdefault("managed_child_released", False)
                if remaining or self.ledger:
                    path, content = remaining or self.ledger
                    hold = Path(tempfile.mkdtemp(prefix="app-engine-incomplete-"))
                    with (hold / path.name).open("xb") as sink:
                        sink.write(content)
                    self.cell["ledger_preserved"] = True


@contextmanager
def watched_engine(root, env, log, hidden, cell):
    import verify_transport_drain as drain

    path = root / "child.live"
    with path.open("x+b") as gate:
        watch = None
        try:
            with owned([sys.executable, "-B", "-m", "app_engine"], env, log, hidden) as engine:
                watch = ChildWitness(gate, engine, cell)
                yield engine, watch
        finally:
            with drain.defer_interrupts():
                if watch is not None:
                    watch.retire()
                path.unlink()


def wait_ready(owner, log, go):
    import verify_transport_drain as drain

    deadline = time.monotonic() + 15
    while owner.poll() is None and time.monotonic() < deadline:
        output = drain.bounded_log(log, [])
        ready = drain.READY.search(output.decode(errors="replace"))
        if go and ready:
            return [int(ready[1]), int(ready[2])]
        if not go and (match := drain.BIND.search(output)):
            require(not ready)
            return [int(match[1])]
        time.sleep(0.025)
    raise CheckFailed


def seed(root):
    import benchmark_managed_transport as managed
    from transport_benchmark_tls import _make_certificate

    managed.seed_fixture(root)
    # The copied server is unchanged. An orphaned disposable Python child can
    # only exit itself. Never signal a PID discovered from an API or ledger.
    script = root / "apps" / managed.APP / "start.sh"
    launcher = script.read_text()
    require(launcher.endswith(" server.py\n"))
    guard = """import fcntl, os, runpy, threading, time
owner = os.getppid()
gate = os.open("../../child.live", os.O_RDWR | os.O_NOFOLLOW)
fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
if os.fstat(gate).st_nlink != 1 or os.fstat(gate).st_size:
    os._exit(71)
os.write(gate, str(os.getpid()).encode("ascii"))
def watch():
    until = time.monotonic() + 60
    while owner > 1 and os.getppid() == owner and time.monotonic() < until:
        time.sleep(.1)
    os._exit(70)
threading.Thread(target=watch, daemon=True).start()
runpy.run_path("server.py", run_name="__main__")
"""
    script.write_text(launcher.removesuffix(" server.py\n") + " -B -c " + shlex.quote(guard) + " 2>../../child.log\n")
    app = root / "apps/legacy"
    app.mkdir()
    (app / "app.json").write_text(json.dumps({"id": "legacy", "label": "Legacy", "icon": "L"}))
    (app / "index.html").write_bytes(STATIC)
    tls, _ = _make_certificate(root)
    ca, = tls.get_ca_certs(binary_form=True)
    (root / "ca.pem").write_text(ssl.DER_cert_to_PEM_cert(ca))
    return tls


def app_token(rows, scheme, port):
    import benchmark_managed_transport as managed

    tokens = {}
    for app in ("legacy", managed.APP):
        urls = [row["url"] for row in rows if row["id"] == app]
        require(len(urls) == 1)
        prefix = f"{scheme}://{app}.localhost:{port}/apps/{app}/#atrium_state_token="
        require(urls[0].startswith(prefix) and re.fullmatch("[A-Za-z0-9_-]+", urls[0][len(prefix):]))
        tokens[app] = urls[0][len(prefix):]
    return tokens[managed.APP]


async def browser_headers(suite, scheme, port):
    origin = f"{scheme}://{LOCAL}:{port}"
    wrong = "http" if scheme == "https" else "https"
    for denied in (f"{wrong}://{LOCAL}:{port}", f"{scheme}://{LOCAL}:{port - 1}"):
        suite.checked(await suite.client.get("/api/apps", headers={"Origin": denied}), 403, "launcher origin")
    listing = await suite.client.get("/api/apps", headers={"Origin": origin})
    token = app_token(suite.checked(listing, 200, "launcher listing").json(), scheme, port)
    suite.app_headers["Origin"] = f"{scheme}://{suite.app_headers['Host']}"
    return {**suite.app_headers, "X-App-State-Token": token}


def check_host_headers(headers):
    require(len(headers.get_list("date")) == 1 and len(headers.get_list("server")) <= 1)


async def applications(root, port, tls, mode, options, owner, key, hidden, stream, witness):
    import benchmark_managed_transport as managed
    import httpx
    import verify_transport_drain as drain
    from verify_http3_lab import SAVE_PATH

    scheme = "https" if tls else "http"
    base = f"{scheme}://{LOCAL}:{port}"
    async with httpx.AsyncClient(base_url=base, verify=tls or True, trust_env=False, timeout=8) as client:
        suite = managed.ManagedBenchmark(client, port, argparse.Namespace())
        response = suite.checked(await client.get("/api/engine"), 200, "identity")
        require(response.json()["name"] == "app-engine" and (mode != "default" or "alt-svc" not in response.headers))
        host = f"legacy.localhost:{port}"
        legacy = await client.get("/apps/legacy/", headers={"Host": host, "Origin": f"{scheme}://{host}"})
        require(suite.checked(legacy, 200, "legacy").content == STATIC)
        suite.checked(await client.get("/apps/legacy/"), 403, "legacy origin")
        await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        headers = await browser_headers(suite, scheme, port)
        hidden.append(headers["X-App-State-Token"])
        suite.checked(await client.get(SAVE_PATH, headers=suite.app_headers), 403, "missing capability")
        state = suite.checked(await client.get(SAVE_PATH, headers=headers), 200, "read state")
        require(state.json() == ({} if mode == "default" else SAVE))
        if mode == "default":
            saved = await client.put(SAVE_PATH, headers=headers, json=SAVE)
            require(suite.checked(saved, 200, "save").json() == {"ok": True})
            result = await client.post(managed.KEYS, headers=suite.admin_headers,
                                       json={"name": "switch", "apps": [managed.APP], "tools": [managed.TOOL]})
            key = suite.checked(result, 200, "issue grant").json()
            hidden.extend([key["id"], key["key"]])
        suite.mcp_headers = {"Authorization": "Bearer " + key["key"], "Accept": "application/json, text/event-stream"}
        await suite.setup_mcp({})
        await suite.mcp_discovery()
        session, _ = await suite.open_session()
        hidden.extend([session["session_id"], session["launch_id"]])
        trigger = None
        try:
            health = await client.get(managed.session_path(session, "health"), headers=suite.app_headers)
            payload = suite.checked(health, 200, "read fixture health").json()
            require(payload["ok"] and type(payload["pid"]) is int and payload["pid"] > 1)
            check_host_headers(health.headers)
            pid = payload["pid"]
            witness.active(pid)
            require(f"Started server process [{pid}]".encode() in drain.bounded_log(root / "child.log", hidden))
            wrong_origin = {**suite.app_headers, "Origin": base}
            denied = await client.get(managed.session_path(session, "health"), headers=wrong_origin)
            suite.checked(denied, 403, "managed browser origin")
            await suite.short_request(session)
            await suite.mcp_invocation()
            if mode == "advertised":
                trigger = await drain.stream(root, owner, options.curl, suite, session, port, root / "ca.pem", "3",
                                             hidden, stream)
            else:
                await suite.stream(session, 4, 25)
        finally:
            if mode != "advertised":
                # None keeps the helper on the authenticated status endpoint, without a PID signal probe.
                release = await suite.release_sessions([session], None)
                require(0 < release["idle_cleanup_ms"] <= 10_000)
        if mode == "rollback":
            suite.checked(await client.delete(f"{managed.KEYS}/{key['id']}", headers=suite.admin_headers),
                          204, "revoke grant")
            await suite.rpc("tools/list", expected_status=401)
    return key, pid, trigger


def check_exit(mode, engine, edge, resources):
    require(engine["cleanup"] == {"recovery_attempts": 0, "incomplete_launches": 0}
            and all(engine["reports"][name] == 0 for name in ("active", "failures", "reaped", "limited")))
    if mode in ("default", "rollback"):
        require(edge is None and not resources)
        return
    require(edge and len(resources) == 1)
    protocols, outcomes = edge["protocols"], edge["outcomes"]
    require(set(protocols) == {"http/1.1", "h2", "h3", "unknown"} and protocols["unknown"] == 0
            and protocols["http/1.1"] > 0 and protocols["h2"] > 0
            and (protocols["h3"] > 0) == (mode != "tcp_only")
            and edge["completed"] == sum(protocols.values()) == sum(outcomes.values())
            and outcomes["ok"] + outcomes.get("rejected", 0) == edge["completed"])
    stats = resources[0]
    for name in ("connections", "exchanges"):
        require(edge["pressure"][name] == stats[name] and stats[name]["active"] == stats[name]["refused"] == 0)
    require(stats["response_buffers_allocated"] == stats["response_buffers_idle"] > 0)


def released(root, mode, log, owner, child, ports, hidden):
    import verify_transport_drain as drain

    data = drain.bounded_log(log, hidden)
    require(drain.diagnostics.owned_ledger(root, owner.pid) is None)
    if mode == "occupied":
        require(owner.returncode != 0 and b"UDP listener unavailable" in data
                and b"App Engine Go lab ready" not in data and b"Application shutdown complete." in data)
    else:
        go = mode not in ("default", "rollback")
        require(owner.returncode in ((0,) if go else (0, -signal.SIGTERM)))
        drain.uvicorn_exit(data, owner.pid)
        engine, edge = drain.diagnostics.parse(log, edge=go)
        prefix = b"app-engine edge resources "
        resources = [json.loads(line.removeprefix(prefix)) for line in data.splitlines() if line.startswith(prefix)]
        check_exit(mode, engine, edge, resources)
        if child is not None:
            launches = [r for r in engine["executions"] if r["event"] in ("ready", "failed", "stopping", "stopped")]
            require([r["event"] for r in launches] == ["ready", "stopping", "stopped"]
                    and len({r["execution"] for r in launches}) == 1 and launches[0]["execution"])
            child_log = drain.bounded_log(root / "child.log", hidden)
            drain.uvicorn_exit(child_log, child)
            port, = drain.BIND.findall(child_log)
            ports.append(int(port))
            (root / "child.log").rename(root / (mode + ".child.log"))
        if mode == "advertised":
            stream, = [row for row in engine["traces"] if row["route"] == "/api/app-engine/*"
                       and row["response_bytes"] == drain.BODY_SIZE]
            match = drain.diagnostics.edge_pairs(edge)[stream["request_id"]]
            require(stream["outcome"] == "terminal_send_returned" and stream["status"] == 200
                    and match["protocol"] == "h3" and match["outcome"] == "ok")
    require(len(set(ports)) == len(ports))
    for port in ports:
        with socket.socket() as tcp:
            tcp.settimeout(0.2)
            require(tcp.connect_ex((LOCAL, port)) == errno.ECONNREFUSED)
    with udp_reservation(ports[0]):
        pass


def go_clients(options, root, mode, port, cell):
    advertisement = "h3" if mode == "advertised" else "none"
    cache = root / "alternatives" if mode == "advertised" else None
    cell["h1"] = probe(options, root, port, "1.1", advertisement)
    cell["h2"] = probe(options, root, port, "2", advertisement, cache)
    if mode == "tcp_only":
        # A private sink proves that UDP was free and observes only datagram counts.
        with udp_reservation(port) as sink:
            cell["h3"] = probe(options, root, port, "3", "timeout")
            cell["udp_attempts"] = attempts(sink, True)
    else:
        cell["h3"] = probe(options, root, port, "3", advertisement)
    if cache:
        check_cache(cache, port, True)
        clone = shutil.copyfile(cache, root / "cache-control")
        cell["cached"] = probe(options, root, port, "3", "h3", clone, automatic=True)
        cell["advertisement_seconds"] = 60


@contextmanager
def restored(options, root, backend, port, tls, hidden, cell, mark):
    from transport_benchmark_tls import NGINX_ENV, _nginx_config, _wait_for_tls

    require(backend != port)
    config = _nginx_config(port, backend).replace(
        "        location / {", "        http2 on;\n        add_header Alt-Svc clear always;\n        location / {")
    require(re.findall(r"\blisten\s+([^;]+);", config) == [f"{LOCAL}:{port} ssl"])
    require("proxy_set_header Host $http_host;" in config and "proxy_set_header X-Forwarded-Proto $scheme;" in config
            and "proxy_set_header X-Forwarded-For $remote_addr;" in config)
    (root / "nginx.conf").write_text(config)
    argv = [options.nginx, "-p", f"{root}/", "-c", "nginx.conf", "-e", "stderr"]
    log = root / "nginx.log"
    with udp_reservation(port) as sink, owned(argv, NGINX_ENV, log, hidden) as nginx:
        _wait_for_tls(nginx, log, port, tls)
        mark("tcp_ready")
        cache = root / "alternatives"
        check_cache(cache, port, True)
        cell["cached"] = probe(options, root, port, "2", "clear", cache, automatic=True)
        cell["prior_udp_attempts"] = attempts(sink, True)
        mark("cached")
        check_cache(cache, port, False)
        cell["after_clear"] = probe(options, root, port, "2", "clear", cache, automatic=True)
        check_cache(cache, port, False)
        cell["after_clear_udp_attempts"] = attempts(sink, False)
        mark("cleared")
        cell["fresh"] = probe(options, root, port, "1.1", "clear")
        cell["fresh_udp_attempts"] = attempts(sink, False)
        mark("fresh")
        yield
        require(nginx.poll() is None)
    require(nginx.returncode == 0)


def finish_mode(mode, cell, ports, stop, active, mark):
    import verify_transport_drain as drain

    elapsed = time.monotonic_ns() - stop
    require(0 < elapsed <= drain.CLEANUP)
    require((cell.get("managed_child_released") is True) == (mode in ("default", "advertised", "rollback")))
    if mode == "occupied":
        cell["bind_failed_closed"] = True
    else:
        cell["active_exchanges"] = 0
    if mode == "advertised":
        active["cleanup_ns"] = elapsed
        drain.check_times(active)
        mark("released", stop + elapsed)
        cell.update(events=active["events"], bytes_verified=active["bytes"],
                    events_at_probe=active["emitted_when_probed"], drain_ns=active["drain_ns"],
                    save_verified=True)
    cell.update(status="PASS", checkpoint="complete", release_ns=elapsed, tcp_closed=len(ports),
                groups_released=True, managed_ledger_empty=True)


def exercise(options, report):
    import verify_transport_drain as drain
    from http3_mcp_lab import clean_output

    start = time.monotonic_ns()
    times = report["timeline_ns"] = {}

    def mark(name, when=None):
        times[name] = (time.monotonic_ns() if when is None else when) - start

    report["stage"] = "fixture"
    hidden = [SAVE["note"]]
    key = authority = None
    with tempfile.TemporaryDirectory(prefix="transport-switch-") as folder:
        root = Path(folder).resolve()
        tls = seed(root)
        for mode in MODES:
            report["stage"] = mode
            cell = report["modes"][mode]
            cell["checkpoint"] = "startup"
            log = root / (mode + ".log")
            env = environment(root, options.edge, mode)
            child = None
            active = {}
            with udp_reservation(0) if mode == "occupied" else nullcontext() as reserved:
                if reserved:
                    ports = [reserved.getsockname()[1]]
                    env["APP_ENGINE_PORT"] = str(ports[0])
                    stop = time.monotonic_ns()
                with watched_engine(root, env, log, hidden, cell) as (engine, witness):
                    if reserved:
                        engine.wait(timeout=10)
                    else:
                        ports = wait_ready(engine, log, mode not in ("default", "rollback"))
                        port = ports[0]
                        if mode in ("tcp_only", "hidden_h3", "advertised"):
                            cell["checkpoint"] = "clients"
                            go_clients(options, root, mode, port, cell)
                        if mode == "default":
                            with udp_reservation(port):
                                cell["udp_available"] = True
                        if mode == "advertised":
                            authority = port
                        if mode == "rollback":
                            cell["checkpoint"] = "cached_fallback"
                            ports.insert(0, authority)
                            port = authority
                        ingress = (restored(options, root, ports[1], port, tls, hidden, cell, mark)
                                   if mode == "rollback" else nullcontext())
                        with ingress:
                            if mode in ("default", "advertised", "rollback"):
                                cell["checkpoint"] = "applications"
                                work = applications(root, port, None if mode == "default" else tls,
                                                    mode, options, engine, key, hidden, active, witness)
                                key, child, trigger = asyncio.run(asyncio.wait_for(work, timeout=35))
                                cell.update(legacy_static=True, origin_denied=True, browser_origin_verified=True,
                                            managed_echo=True, single_host_headers=True,
                                            scoped_grant=True, capability_checked=True, approved_after_preview=True)
                                if mode == "default":
                                    cell.update(http="1.1", advertisement="none", save_written=True)
                                if mode == "rollback":
                                    cell.update(save_verified=True, grant_revoked=True, same_authority=True)
                                    mark("authorized")
                            if mode == "advertised":
                                cell["checkpoint"] = "drain"
                                mark("trigger", trigger)
                                mark("sent", trigger + active["sent_ns"])
                                mark("eof", trigger + active["client_eof_ns"])
                                drain.await_exits(engine, [engine.pid], trigger, True)
                                witness.join(trigger + drain.DRAIN)
                                active["drain_ns"] = time.monotonic_ns() - trigger
                                mark("stopped", trigger + active["drain_ns"])
                                stop = trigger
                            else:
                                require(engine.poll() is None)
                                stop = time.monotonic_ns()
                                if mode == "rollback":
                                    mark("retire", stop)
            cell["checkpoint"] = "release"
            released(root, mode, log, engine, child, ports, hidden)
            finish_mode(mode, cell, ports, stop, active, mark)
    require(not root.exists())
    mark("removed")
    report.update(check_times(times))
    require(all(cell["status"] == "PASS" for cell in report["modes"].values()))
    clean_output(json.dumps(report).encode(), hidden)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    for name in ("manifest", "edge", "curl"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = parser.parse_args()
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)

    def interrupt(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, interrupt)
    report = measure(options)
    data = json.dumps(report, indent=2, sort_keys=True)
    if len(data) >= 16384:
        print(json.dumps({"schema": report["schema"], "status": "FAIL", "release": "BLOCKED", "go_default": False}))
        return 1
    print(data)
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
