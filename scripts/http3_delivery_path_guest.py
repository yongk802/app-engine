"""Bounded traffic in an unprivileged Linux delivery guest. No network administration."""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import http3_delivery_guest as guest
import http3_delivery_protocols as study
from http3_static_cells import require

ARMS = ("nginx", "caddy", "stock", study.WORKER)
SCHEDULED = ("nginx", "caddy", "auto", "one")
ROLES = {"nginx": "nginx_h2", "caddy": "caddy_h3", "stock": "go_h3", study.WORKER: "go_h3",
         "auto": "go_h3", "one": "go_h3"}
SEEDS = (20261222, 20261224)
BLOCKS = 16


# Count fixed literals only. Never forward log text, matches, identifiers or paths.
LIMIT = 8 << 20
ENGINE = {
    "asgi": b"Exception in ASGI application",
    "traceback": b"Traceback (most recent call last)",
    "invalid_request": b"Invalid HTTP request received",
    "protocol_error": b"LocalProtocolError",
    "error": b"ERROR:",
    "exception": b"Exception in callback",
    "status_5xx": b'HTTP/1.1" 5',
}
PROXY = {
    "error": b"[error]",
    "critical": b"[crit]",
    "alert": b"[alert]",
    "emergency": b"[emerg]",
    "caddy_error": b'"level":"error"',
    "early_close": b"upstream prematurely closed connection",
    "reset": b"Connection reset by peer",
    "recv": b"recv() failed",
    "connect": b"connect() failed",
    "timeout": b"upstream timed out",
    "invalid": b"upstream sent invalid",
    "too_big": b"upstream sent too big header",
    "duplicate": b"upstream sent duplicate",
    "excess": b"upstream sent more data",
    "pipe": b"Broken pipe",
    "during_headers": b"while reading response header from upstream",
    "during_send": b"while sending request to upstream",
    "metadata": b'request: "GET /api/engine ',
}


def bounded_log(log):
    size = os.fstat(log.fileno()).st_size
    require(0 <= size < LIMIT)
    data = os.pread(log.fileno(), size, 0)
    require(len(data) == size)
    return data


def counts(log, patterns):
    data = bounded_log(log)
    return {key: data.count(needle) for key, needle in patterns.items()}


def caddy_limit(log):
    row, = (line for line in bounded_log(log).splitlines() if b"maxprocs:" in line)
    require(json.loads(row)["msg"] == 'maxprocs: Honoring GOMAXPROCS="1" as set in environment')
    return 1


def schedule(mode, *, scheduling=False):
    require(type(scheduling) is bool)
    arms = SCHEDULED if scheduling else ARMS
    require(mode in ("probe", "timing"))
    probe = mode == "probe"
    output = []
    for i in range(2 if probe else BLOCKS):
        seed = SEEDS[(i + i // 4) % 2]
        order = [arms[(i + offset) % 4] for offset in (0, 1, 3, 2)]
        workloads = ["file_download", "small_json"]
        if (i + i // 8) % 2:
            workloads.reverse()
        output.append({"number": i + 1, "n": 32 if probe else 200, "seed": seed,
                       "order": order, "workloads": workloads, "modes": ["warm"]})
        if scheduling:
            output[-1]["scheduling"] = True
    return output


PLACEMENT = ("shared", "first", "second")


def masks(mode, cpus):
    require(mode in PLACEMENT and len(cpus) == len(set(cpus)) == 2)
    require(all(type(v) is int and v >= 0 for v in cpus) and cpus == sorted(cpus))
    if mode == "shared":
        return {"edge": cpus, "engine": cpus}
    edge = int(mode == "second")
    return {"edge": [cpus[edge]], "engine": [cpus[1 - edge]]}


def thread_masks(stack, wanted, *, narrow=False):
    # These are the two children already identified by the guest. Never
    # take a PID or arbitrary CPU set from the command line or payload.
    require(os.getuid() == 65534 and Path.cwd() == guest.ROOT)
    require(set(stack) == set(wanted) == {"edge", "engine"} and len(set(stack.values())) == 2)
    require(guest.server._children(stack["engine"]) == {stack["edge"]})
    results = {}
    for name, pid in stack.items():
        tasks = list((Path("/proc") / str(pid) / "task").iterdir())
        require(0 < len(tasks) <= 128 and str(pid) in {t.name for t in tasks})
        cpus = set(wanted[name])
        for task in tasks:
            tid = int(task.name)
            current = os.sched_getaffinity(tid)
            if narrow:
                require(len(cpus) == 1 and cpus <= current and task.is_dir())
                os.sched_setaffinity(tid, cpus)
                current = os.sched_getaffinity(tid)
            require(current == cpus)
        results[name] = {"cpus": sorted(cpus), "threads": len(tasks)}
    return results


def place(stack, cpus, mode):
    shared = masks("shared", cpus)
    target = masks(mode, cpus)
    before = thread_masks(stack, shared)
    if mode != "shared":
        thread_masks(stack, target, narrow=True)
    return {"mode": mode, "original": before, "start": thread_masks(stack, target)}


def private_meter():
    # Only synthetic CPU profiles or numeric segmentation counts. No log
    # contents, addresses, environment or other files leave the guest.
    path = guest.ROOT / "edge.meter"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 65534)
        require(info.st_mode & 0o777 == 0o600 and 0 < info.st_size <= 4 << 20)
        data = stream.read(info.st_size + 1)
        require(len(data) == info.st_size)
    path.unlink()
    guest.emit(event="meter", data=base64.b64encode(data).decode("ascii"))


def main():
    stage = "inputs"
    row = None
    try:
        mode, number, name = sys.argv[1:]
        mode, marker, placement = mode.partition("-place-")
        require(not marker or placement in PLACEMENT)
        metered = mode.endswith("-meter")
        mode = mode.removesuffix("-meter")
        scheduling = mode.endswith("-scheduler")
        require(not metered or (scheduling and name == "one"))
        require(not placement or (not metered and scheduling and name == "one"))
        spec = schedule(mode.removesuffix("-scheduler"), scheduling=scheduling)[int(number) - 1]
        require(str(spec["number"]) == number and name in spec["order"])
        stage = "runtime"
        host, clock = guest.runtime(), guest.Linux()
        inode = os.stat("/proc/self/ns/net").st_ino
        require(0 < inode < 2**64 and inode != 4026531993)
        calibration = clock.calibrate()
        row = {"name": name, "mode": "warm", "cells": [], "released": False}

        @contextmanager
        def window(role, port, engine_log, proxy_log, stack=None):
            nonlocal stage
            stage = "shape"
            require(role == ROLES[name])
            if placement:
                require(stack is not None)
                row["placement"] = place(stack, host["server_cpus"], placement)
            guest.emit(event="ready", arm=role, name=name, port=port, netns=inode,
                       host=host, calibration=calibration)
            require(sys.stdin.buffer.readline(16) == b"go\n")
            stage = "driver"
            started = time.monotonic_ns()
            yield
            row["driver_ns"] = time.monotonic_ns() - started
            if placement:
                row["placement"]["end"] = thread_masks(stack, masks(placement, host["server_cpus"]))
            stage = "restore"
            guest.emit(event="result", cells=row["cells"])
            require(sys.stdin.buffer.readline(16) == b"stop\n")
            stage = "diagnostics"
            row["engine_errors"] = counts(engine_log, ENGINE)
            if proxy_log is not None:
                row["proxy_errors"] = counts(proxy_log, PROXY)
                if scheduling and name == "caddy":
                    row["parallelism"] = caddy_limit(proxy_log)
            stage = "cleanup"

        stage = "launch"
        design = study.WORKER if name in (study.WORKER, "auto", "one") else study.BASE
        with tempfile.TemporaryDirectory(dir=guest.ROOT) as directory:
            guest.launch(row, spec | {"design": design}, clock, host, False, Path(directory), window=window)
        if metered:
            stage = "profile"
            private_meter()
        del row["cells"]
        guest.emit(event="end", status="PASS", stage="finished", row=row)
        return 0
    except Exception as error:  # noqa: BLE001 - return a redacted failure and exit nonzero
        frames = []
        tb = error.__traceback__
        while tb is not None and len(frames) < 16:
            frames.append([tb.tb_frame.f_code.co_name, tb.tb_lineno])
            tb = tb.tb_next
        guest.emit(event="end", status="FAIL", stage=stage, row=row, error=type(error).__name__, frames=frames)
        raise SystemExit(1) from None
