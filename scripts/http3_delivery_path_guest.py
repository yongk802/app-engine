"""Bounded traffic in an unprivileged Linux delivery guest. No network administration."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile
import time

import http3_delivery_guest as guest
import http3_delivery_protocols as study
from http3_static_cells import require

ARMS = ("nginx", "caddy", "stock", study.WORKER)
ROLES = {"nginx": "nginx_h2", "caddy": "caddy_h3", "stock": "go_h3", study.WORKER: "go_h3"}
SEEDS = (20261222, 20261224)
BLOCKS = 16


def schedule(mode):
    require(mode in ("probe", "timing"))
    probe = mode == "probe"
    output = []
    for i in range(2 if probe else BLOCKS):
        seed = SEEDS[(i + i // 4) % 2]
        order = [ARMS[(i + offset) % 4] for offset in (0, 1, 3, 2)]
        workloads = ["file_download", "small_json"]
        if (i + i // 8) % 2:
            workloads.reverse()
        output.append(dict(number=i + 1, n=32 if probe else 200, seed=seed,
                           order=order, workloads=workloads, modes=["warm"]))
    return output


def main():
    stage = "inputs"
    row = None
    try:
        mode, number, name = sys.argv[1:]
        spec = schedule(mode)[int(number) - 1]
        require(str(spec["number"]) == number and name in spec["order"])
        stage = "runtime"
        host, clock = guest.runtime(), guest.Linux()
        inode = os.stat("/proc/self/ns/net").st_ino
        require(0 < inode < 2**64 and inode != 4026531993)
        calibration = clock.calibrate()
        row = {"name": name, "mode": "warm", "cells": [], "released": False}

        @contextmanager
        def window(role, port):
            nonlocal stage
            stage = "shape"
            require(role == ROLES[name])
            guest.emit(event="ready", arm=role, name=name, port=port, netns=inode,
                       host=host, calibration=calibration)
            require(sys.stdin.buffer.readline(16) == b"go\n")
            stage = "driver"
            started = time.monotonic_ns()
            yield
            row["driver_ns"] = time.monotonic_ns() - started
            stage = "restore"
            guest.emit(event="result", cells=row["cells"])
            require(sys.stdin.buffer.readline(16) == b"stop\n")
            stage = "cleanup"

        stage = "launch"
        design = study.WORKER if name == study.WORKER else study.BASE
        with tempfile.TemporaryDirectory(dir=guest.ROOT) as directory:
            guest.launch(row, spec | {"design": design}, clock, host, False, Path(directory), window=window)
        del row["cells"]
        guest.emit(event="end", status="PASS", stage="finished", row=row)
        return 0
    except Exception as error:
        frames = []
        tb = error.__traceback__
        while tb is not None and len(frames) < 16:
            frames.append([tb.tb_frame.f_code.co_name, tb.tb_lineno])
            tb = tb.tb_next
        guest.emit(event="end", status="FAIL", stage=stage, row=row, error=type(error).__name__, frames=frames)
        raise SystemExit(1) from None
