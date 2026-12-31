"""Run a single isolated static H3 block inside the pinned Linux guest."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import socket
import ssl
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, nullcontext
from importlib import metadata
from pathlib import Path

import http3_delivery_protocols as study
import http3_mixed_server as server
import http3_static_driver as driver
from benchmark_transport import seed_fixture
from http3_delivery_linux_cpu import Linux, cgroup, measure
from http3_static_cells import SIZE, decode, require

ROOT = Path("/tmp/study")
SOURCES = ROOT / "source"
KEYS = ROOT / "identity"


def emit(**row):
    print(json.dumps(row, allow_nan=False, separators=(",", ":")), flush=True)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runtime():
    require(sys.platform == "linux" and platform.machine() == "aarch64" and not sys.flags.optimize)
    require(os.getuid() == 65534 and os.getcwd() == str(ROOT))
    require(sys.version_info[:3] == (3, 15, 2) and ssl.OPENSSL_VERSION.startswith("OpenSSL 3.5.10 "))
    require(not os.environ.get("SSLKEYLOGFILE") and set(os.listdir("/sys/class/net")) == {"lo"})
    require(sha(Path(shutil.which("nginx"))) == study.NGINX and sha(ROOT / "caddy") == study.CADDY)
    require((ROOT / "caddy").samefile(shutil.which("caddy")))
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).set_groups("X25519MLKEM768")
    available = sorted(os.sched_getaffinity(0))
    require(len(available) >= 4)
    return {"python": platform.python_version(), "openssl": ssl.OPENSSL_VERSION,
            "uvicorn": metadata.version("uvicorn"), "fastapi": metadata.version("fastapi"),
            "starlette": metadata.version("starlette"), "arch": platform.machine(), "kernel": platform.release(),
            "server_cpus": available[:2], "driver_cpus": available[2:4],
            "quota": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
            "cert_sha256": sha(KEYS / "server.pem"), "client_sha256": sha(ROOT / "bin/driver")}


@contextmanager
def affinity(cores):
    previous = os.sched_getaffinity(0)
    require(len(set(cores)) == 2 and set(cores) <= previous)
    try:
        os.sched_setaffinity(0, cores)
        require(os.sched_getaffinity(0) == set(cores))
        yield
    finally:
        os.sched_setaffinity(0, previous)


def _start(stack, root, role, name, source, binary, *, single_caddy=False):
    require(not single_caddy or name == "caddy")
    go = name not in ("nginx", "caddy")
    env = server.environment(role, root, binary, KEYS)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if go:
        env["APP_ENGINE_HTTP3_TLS_PROFILE"] = "hybrid-required"
        if study.build_tags(name):
            env["APP_ENGINE_HTTP3_STATIC_LAB"] = "1"
        if name == study.WORKER:
            env["APP_ENGINE_HTTP3_STATIC_WORKER"] = "1"
    engine, log = server._spawn(stack, role if go else "uvicorn", [sys.executable, "-B", "-m", "app_engine"],
                                source, env, root)
    backend, port = server._ready(engine, log, go)
    require(1024 <= port <= 65535 and port != backend and server._listeners(engine.pid) == {("tcp", backend)})
    if go:
        edge, = server._children(engine.pid)
        require(server._owned(edge, engine.pid, engine.pid, binary))
    else:
        argv = server.control(role, root, KEYS, port, backend)
        env = {"HOME": str(root / "home"), "PATH": os.environ["PATH"], "TMPDIR": str(root), "LC_ALL": "C"}
        if single_caddy:
            env["GOMAXPROCS"] = "1"
        child, proxy_log = server._spawn(stack, role, argv, root, env, root)
        edge = child.pid
    expected = {("tcp", port)}
    if name != "nginx":
        expected.add(("udp", port))
    deadline = time.monotonic() + 8
    while server._listeners(edge) != expected:
        require(time.monotonic() < deadline and engine.poll() is None and (go or child.poll() is None))
        time.sleep(.02)
    return port, backend, {"engine": engine.pid, "edge": edge}, log, None if go else proxy_log


def _released(port, backend, quic):
    for value in (backend, port):
        with socket.socket() as probe:
            probe.settimeout(1)
            require(probe.connect_ex(("127.0.0.1", value)) == 111)  # Linux ECONNREFUSED
    if quic:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.bind(("127.0.0.1", port))


def _read(log, row, probe, *, scheduled=False):
    name = study.WORKER if scheduled else row["name"]
    prefix = b"app-engine edge resources "
    log.seek(0)
    require(os.fstat(log.fileno()).st_size < 8 << 20)
    line, = (s[len(prefix):] for s in log if s.startswith(prefix))
    row["counters"] = study.counters(line, probe, name)
    log.seek(0)
    prefix = b"app-engine file resources "
    files = [s[len(prefix):] for s in log if s.startswith(prefix)]
    require(len(files) == int(name == study.WORKER))
    if files:
        # Only a bounded set of nonnegative integer counts may leave this process.
        row["workers"] = study.worker_snapshot(decode(files[0], 1024))
    if scheduled:
        log.seek(0)
        prefix = b"app-engine edge scheduling "
        report, = (s[len(prefix):] for s in log if s.startswith(prefix))
        data = decode(report, 256)
        require(data.keys() == {"automatic", "selected", "final"})
        require(all(type(v) is int and v in (1, 2) for v in data.values()))
        row["parallelism"] = data


def launch(row, spec, clock, host, probe, root, *, window=None):
    label = row["name"]
    scheduled = spec.get("scheduling", False)
    if scheduled:
        require(window is not None and label in ("nginx", "caddy", "auto", "one"))
    name = study.WORKER if scheduled and label in ("auto", "one") else label
    go = name in study.builds(spec.get("design", study.BASE))
    source = SOURCES / ("candidate" if go else "reference")
    role = "go_h3" if go else "nginx_h2" if name == "nginx" else "caddy_h3"
    binary = ROOT / "bin" / label
    server._guard(role, source, root, binary, KEYS)
    seed_fixture(root, SIZE)
    with ExitStack() as files:
        with server._custody(root, binary), ExitStack() as processes:
            with affinity(host["server_cpus"]):
                port, backend, stack, log, proxy_log = _start(
                    processes, root, role, name, source, binary, single_caddy=scheduled and name == "caddy"
                )
                if go:
                    copy = files.enter_context(os.fdopen(os.dup(log.fileno()), "rb"))
            require(all(os.sched_getaffinity(pid) == set(host["server_cpus"]) for pid in stack.values()))
            bracket = nullcontext() if window is None else window(role, port, log, proxy_log, stack)
            with bracket, affinity(host["driver_cpus"]):
                for profile in study.expected(spec, label, row["mode"]):
                    args = driver.command(ROOT / "bin/driver", profile, spec["n"], port, KEYS / "ca.pem", allow_h3=True)
                    before = cgroup()
                    cell = driver.drive(args, profile, spec["n"], clock, stack, allow_h3=True, measure=measure)
                    cell["cgroup"] = {k: v - before[k] for k, v in cgroup().items()}
                    row["cells"].append(cell)
                    if window is not None and (cell["prime_errors"] or cell["errors"]):
                        break
            require(not server._children(stack["edge"]) and
                    server._children(stack["engine"]) == ({stack["edge"]} if go else set()))
        _released(port, backend, name != "nginx")
        if go:
            _read(copy, row, probe, scheduled=scheduled)
    row["released"] = True


def main():
    stage, row = "runtime", None
    try:
        mode, number, design = sys.argv[1:]
        spec = study.schedule(mode, design)[int(number) - 1]
        require(str(spec["number"]) == number)
        probe = mode == "probe"
        host, clock = runtime(), Linux()
        stage = "calibration"
        emit(event="ready", host=host, calibration=clock.calibrate())
        stage = "approval"
        require(sys.stdin.buffer.readline(16) == b"go\n")
        complete = True
        for name in spec["order"]:
            for case in spec["modes"]:
                row = {"name": name, "mode": case, "cells": [], "released": False}
                if design != study.BASE:
                    row["design"] = design
                stage = "server"
                with tempfile.TemporaryDirectory(dir=ROOT) as directory:
                    launch(row, spec, clock, host, probe, Path(directory))
                stage = "accounting"
                row["accounted"] = study.accounting(row, probe)
                emit(event="arm", row=row)
                complete &= row["accounted"]
                row = None
                require(complete or not probe)
        emit(event="end", status="PASS" if complete else "FAIL", stage="complete")
        return int(not complete)
    except Exception as failure:  # noqa: BLE001 - return a redacted failure and exit nonzero
        # Only trusted function names and line positions, never local variables,
        # backend exception text, addresses, certificates or process logs.
        tb = failure.__traceback__
        frames = []
        while tb is not None and len(frames) < 16:
            frames.append([tb.tb_frame.f_code.co_name, tb.tb_lineno])
            tb = tb.tb_next
        emit(event="end", status="FAIL", stage=stage, row=row, error=type(failure).__name__, frames=frames)
        raise SystemExit(1) from None
