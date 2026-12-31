"""Private Linux server roles for the standalone mixed diagnostic. No client or shaping."""
from __future__ import annotations

import ctypes
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

import benchmark_managed_transport as managed
from benchmark_transport import PORT_LINE, engine_environment
from transport_benchmark_tls import LOOPBACK, _nginx_config

UID = 65534
GO_READY = re.compile(r"App Engine Go lab ready at https://127\.0\.0\.1:(\d+) "
                      r"\(backhaul https://127\.0\.0\.1:(\d+)\)")


def require(test, stage):
    if not test:
        raise RuntimeError(f"unverified private mixed server ({stage})")


def _guard(arm, source, root, binary, identity):
    require(arm in {"caddy_h3", "nginx_h2", "go_h3"} and sys.platform == "linux"
            and os.getuid() == os.geteuid() == UID and {d.name for d in Path("/sys/class/net").iterdir()} == {"lo"}
            and re.search(r"^CapEff:\s+0+$", Path("/proc/self/status").read_text(), re.M), "isolation")
    require(root.is_absolute() and root.resolve() == root and root.stat().st_uid == UID
            and root.stat().st_mode & 0o077 == 0 and not any(root.iterdir()), "scratch")
    require(source.is_absolute() and (source / "engine.py").is_file() and (source / "app_engine/__main__.py").is_file()
            and (arm != "go_h3" or (binary.is_absolute() and binary.is_file() and os.access(binary, os.X_OK))),
            "inputs")
    require(identity.is_absolute() and re.fullmatch(r"[/a-zA-Z0-9_.-]+", str(identity))
            and all((identity / name).is_file() for name in ("ca.pem", "server.pem", "server.key")), "identity")


def environment(arm, root, binary, identity):
    env = {**engine_environment(root), "APP_ENGINE_PROCESS_ISOLATION": "legacy",
           "APP_ENGINE_TRUST_PROXY": "0" if arm == "go_h3" else "1", "PYTHONNOUSERSITE": "1"}
    if arm == "go_h3":
        env.update(APP_ENGINE_TRANSPORT_PROFILE="go-lab", APP_ENGINE_NATIVE_HTTP3="1",
                   APP_ENGINE_HTTP3_EDGE_BINARY=str(binary), APP_ENGINE_HTTP3_TLS_PROFILE="compatibility",
                   APP_ENGINE_HTTP3_CERT_FILE=str(identity / "server.pem"),
                   APP_ENGINE_HTTP3_KEY_FILE=str(identity / "server.key"))
    return env


def control(arm, root, identity, port, backend):
    if arm == "nginx_h2":
        text = (_nginx_config(port, backend)
                .replace("        location / {", "        http2 on;\n        location / {")
                .replace("server.pem;", f"{identity}/server.pem;")
                .replace("server.key;", f"{identity}/server.key;"))
        require(text.count("http2 on;") == 1 and "master_process off;" in text, "nginx")
        (root / "nginx.conf").write_text(text)
        return ["nginx", "-p", f"{root}/", "-c", "nginx.conf", "-e", "stderr"]
    require(arm == "caddy_h3", "control")
    proxy = {"handler": "reverse_proxy", "upstreams": [{"dial": f"{LOOPBACK}:{backend}"}],
             "transport": {"protocol": "http", "versions": ["1.1"], "keep_alive": {"max_idle_conns_per_host": 32}}}
    http = {"listen": [f"{LOOPBACK}:{port}"], "protocols": ["h1", "h2", "h3"], "allow_0rtt": False,
            "automatic_https": {"disable": True}, "routes": [{"handle": [proxy]}],
            "tls_connection_policies": [{"protocol_min": "tls1.3", "protocol_max": "tls1.3"}]}
    pair = {"certificate": str(identity / "server.pem"), "key": str(identity / "server.key")}
    tls = {"session_tickets": {"disabled": True}, "certificates": {"load_files": [pair]}}
    # Apply only on teardown, after the client has closed its verified
    # sessions. Caddy otherwise waits indefinitely for connections to end.
    config = {"admin": {"disabled": True, "config": {"persist": False}},
              "apps": {"http": {"grace_period": "2s", "servers": {"benchmark": http}}, "tls": tls}}
    path = root / "caddy.json"
    path.write_text(json.dumps(config))
    return ["caddy", "run", "--config", str(path)]


def _port():
    with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        tcp.bind((LOOPBACK, 0))
        port = tcp.getsockname()[1]
        udp.bind((LOOPBACK, port))
        return port


def _children(pid):
    # asyncio can spawn a child from a thread other than the leader.
    found = set()
    tasks = Path(f"/proc/{pid}/task")
    require((tasks / str(pid) / "children").is_file(), "process inventory")
    for entry in tasks.glob("*/children"):
        with suppress(FileNotFoundError):
            found.update(map(int, entry.read_bytes().split()))
    return found


def _owned(pid, parent, group, binary=None):
    proc = Path(f"/proc/{pid}")
    fields = (proc / "stat").read_bytes().rsplit(b")", 1)[1].split()
    return (pid > 1 and proc.stat().st_uid == UID and fields[0] not in (b"Z", b"X")
            and int(fields[1]) == parent and int(fields[2]) == int(fields[3]) == group
            and (binary is None or (proc / "exe").samefile(binary)))


def parse(protocol, rows, inodes):
    found = set()
    for row in rows:
        fields = row.split()
        if fields[9] not in inodes or fields[3] != ("0A" if protocol.startswith("tcp") else "07"):
            continue
        host, port = fields[1].split(":")
        require(host == "0100007F" and int(fields[7]) == UID, "non-loopback or foreign listener")
        found.add((protocol, int(port, 16)))
    return found


def _listeners(pid):
    inodes = set()
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        with suppress(FileNotFoundError):
            match = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(entry))
            if match:
                inodes.add(match[1])
    found = set()
    for protocol in ("tcp", "udp", "tcp6", "udp6"):
        table = Path("/proc/net") / protocol
        if protocol.endswith("6") and not table.exists():
            continue
        with table.open() as stream:
            next(stream)
            found.update(parse(protocol, stream, inodes))
    return found


@contextmanager
def _deferred():
    pending = []

    def hold(signum, _frame):
        pending[:] = [signum]

    prior = {s: signal.signal(s, hold) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for signum, old in prior.items():
            signal.signal(signum, old)
    if pending:
        raise InterruptedError("mixed server interrupted")


def _adopted(pid, root, binary):
    # The managed process owns a separate session. The supervised Go child
    # stays in its engine's session. Only direct, unreaped children qualify.
    proc = Path(f"/proc/{pid}")
    if proc.stat().st_uid != UID:
        return False
    if os.getsid(pid) == pid:
        return (proc / "cwd").samefile(root / "apps" / managed.APP)
    return (proc / "exe").samefile(binary)


def _retire(root, binary):
    start = time.monotonic()
    sent = {}
    orphaned = False
    while pids := _children(os.getpid()):
        orphaned = True
        elapsed = time.monotonic() - start
        require(elapsed < 4, "orphan timeout")
        for pid in pids:
            # waitpid proves direct-child ownership. This process is the sole
            # waiter, so a PID cannot be reused between that check and signal.
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                continue
            with suppress(ProcessLookupError, FileNotFoundError):
                require(_adopted(pid, root, binary), "unknown child")
                action = signal.SIGTERM if elapsed < 2 else signal.SIGKILL
                if sent.get(pid) != action:
                    os.kill(pid, action)
                    sent[pid] = action
        time.sleep(.02)
    require(not orphaned, "unexpected adopted child")


@contextmanager
def _custody(root, binary):
    require(not _children(os.getpid()) and signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL, "sole waiter")
    def interrupt(_signum, _frame):
        raise InterruptedError("mixed server interrupted")

    handler = signal.getsignal(signal.SIGTERM)
    # PID 1 already receives orphans. For a guest with an init wrapper, use
    # the unprivileged Linux PR_{GET,SET}_CHILD_SUBREAPER operations.
    change = os.getpid() != 1
    if change:
        previous = ctypes.c_int()
        prctl = ctypes.CDLL(None).prctl
        require(prctl(37, ctypes.byref(previous), 0, 0, 0) == 0, "subreaper probe")
    try:
        if handler == signal.SIG_DFL:
            signal.signal(signal.SIGTERM, interrupt)
        if change:
            require(prctl(36, 1, 0, 0, 0) == 0, "subreaper")
        yield
    finally:
        try:
            with _deferred():
                try:
                    _retire(root, binary)
                finally:
                    if change:
                        require(prctl(36, previous.value, 0, 0, 0) == 0, "subreaper restore")
        finally:
            signal.signal(signal.SIGTERM, handler)


def _stop(process, role):
    require(process.poll() is None, "early exit")
    try:
        process.send_signal(signal.SIGQUIT if role == "nginx_h2" else signal.SIGTERM)
    finally:
        try:
            code = process.wait(timeout=8 if role in {"go_h3", "uvicorn"} else 5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            finally:
                process.wait(timeout=2)
            raise RuntimeError("mixed server shutdown escalated") from None
    require(code in ((0, -signal.SIGTERM) if role == "uvicorn" else (0,)), "shutdown")


def _read_counters(log, result):
    # After a normal stop and before closing the private log. Only integer
    # counts from a single resources record may leave this process.
    log.seek(0)
    data = log.read(512 << 10)
    require(len(data) < 512 << 10, "log bound")
    prefix = b"app-engine edge resources "
    line, = (line[len(prefix):] for line in data.splitlines() if line.startswith(prefix))
    row = json.loads(line)
    for key in ("connections", "exchanges"):
        group = row[key]
        require(set(group) == {"active", "peak", "limit", "refused"}, "counts")
        result[key] = group
    if "private_reads" in row:
        counts = row["private_reads"]
        require(set(counts) == {"dials", "hits", "peak_idle", "idle", "active", "idle_limit", "remaining_sockets"},
                "lease summary")
        result["private_reads"] = counts
    require(all(type(n) is int and 0 <= n < 1 << 31 for g in result.values() for n in g.values()), "numeric")


def _spawn(stack, role, argv, cwd, env, root, counters=None):
    log = stack.enter_context(tempfile.TemporaryFile(dir=root))
    with _deferred():
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        if counters is not None:
            stack.callback(_read_counters, log, counters)
        stack.callback(_stop, process, role)
    require(_owned(process.pid, os.getpid(), process.pid), "process owner")
    return process, log


def _ready(engine, log, go):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and engine.poll() is None:
        text = os.pread(log.fileno(), 65536, 0).decode("utf-8", errors="replace")
        match = (GO_READY if go else PORT_LINE).search(text)
        if match:
            return (int(match[2]), int(match[1])) if go else (int(match[1]), _port())
        time.sleep(.025)
    raise RuntimeError("private engine startup incomplete")


def _start(stack, arm, source, root, binary, identity, counters=None):
    go = arm == "go_h3"
    engine, log = _spawn(stack, arm if go else "uvicorn", [sys.executable, "-B", "-m", "app_engine"],
                         source, environment(arm, root, binary, identity), root, counters)
    backend, port = _ready(engine, log, go)
    require(1024 <= port <= 65535 and port != backend and _listeners(engine.pid) == {("tcp", backend)}, "backend")
    if go:
        children = _children(engine.pid)
        require(len(children) == 1, "go child")
        edge = children.pop()
        require(_owned(edge, engine.pid, engine.pid, binary), "go owner")
    else:
        env = {"HOME": str(root / "home"), "PATH": os.environ["PATH"], "TMPDIR": str(root), "LC_ALL": "C"}
        control_process, _ = _spawn(stack, arm, control(arm, root, identity, port, backend), root, env, root)
        edge = control_process.pid
    expected = {("tcp", port)}
    if arm != "nginx_h2":
        expected.add(("udp", port))
    deadline = time.monotonic() + 6
    while _listeners(edge) != expected:
        require(time.monotonic() < deadline and engine.poll() is None
                and (go or control_process.poll() is None), "frontend")
        time.sleep(.02)
    require(engine.poll() is None and (go or control_process.poll() is None), "server")
    return port, {"engine": engine.pid, "edge": edge}


@contextmanager
def serve(arm, source, root, binary, identity, *, counters=None):
    """Stage one owned disposable arm on a loopback-only Linux guest, then fully retire it."""
    _guard(arm, source, root, binary, identity)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        scratch = Path(directory)
        managed.seed_fixture(scratch, shell=("/bin/busybox", "sh"))
        with _custody(scratch, binary):
            stack = ExitStack()
            try:
                yield _start(stack, arm, source, scratch, binary, identity, counters)
            finally:
                with _deferred():
                    stack.close()
