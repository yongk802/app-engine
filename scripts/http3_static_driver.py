"""Bracket the static client's measured phase with owned server CPU snapshots."""
from __future__ import annotations

import os
import select
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import http3_static_cells as cells
from http3_static_cells import integer, require
from http3_static_cpu import measurement


class Receiver:
    def __init__(self, source, seconds):
        self.fd = source.fileno()
        self.deadline = time.monotonic() + seconds
        self.buffer = bytearray()

    def read(self, size):
        wait = self.deadline - time.monotonic()
        if wait <= 0 or not select.select([self.fd], [], [], wait)[0]:
            raise TimeoutError("cell deadline")
        return os.read(self.fd, min(65536, size))

    def frame(self, limit):
        offset = 0
        while (end := self.buffer.find(b"\n", offset)) < 0:
            offset = len(self.buffer)
            require(offset < limit)
            chunk = self.read(limit - offset)
            require(chunk)
            self.buffer.extend(chunk)
        data = bytes(self.buffer[:end + 1])
        del self.buffer[:end + 1]
        return cells.decode(data, limit)

    def finish(self):
        require(not self.buffer and not self.read(1))


def command(binary, spec, n, port, ca, *, allow_h3=False):
    cells.check_profile(spec, n, allow_h3=allow_h3)
    require(integer(port, 1024) and port <= 65535 and Path(binary).is_absolute())
    require((ca is None) == (spec["protocol"] == "plain"))
    args = [str(binary), "--port", str(port), "--requests", str(n)]
    for key in ("protocol", "mode", "workload", "workers"):
        args.extend(("--" + key, str(spec[key])))
    if ca is not None:
        require(Path(ca).is_absolute())
        args.extend(("--ca", str(ca)))
    if spec["workload"] == "small_json":
        args.extend(("--version", cells.VERSION))
    return args


@contextmanager
def _driver(args):
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={"GOMAXPROCS": "4", "LANG": "C"}, bufsize=0, start_new_session=True) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)


def drive(args, spec, n, clock, servers, *, allow_h3=False, measure=measurement):
    cells.check_profile(spec, n, allow_h3=allow_h3)
    with _driver(args) as child:
        pipe = Receiver(child.stdout, 615)
        ready = pipe.frame(4096)
        require(ready.keys() == {"event", "errors", "primed"} and ready["event"] == "ready")
        require(integer(ready["primed"]) and integer(ready["errors"]))
        require(ready["primed"] + ready["errors"] == (spec["workers"] if spec["mode"] == "warm" else 0))
        extra = {}
        if not ready["errors"]:
            started = time.monotonic_ns()
            before = clock.snapshot(servers)
            left = time.monotonic_ns()
            require(child.stdin.write(b"go\n") == 3)
            end = pipe.frame(4096)
            right = time.monotonic_ns()
            after = clock.snapshot(servers)
            finished = time.monotonic_ns()
            require(end.keys() == {"event", "elapsed_ns", "successes", "errors"} and end["event"] == "end")
            require(all(integer(end[k]) for k in ("elapsed_ns", "successes", "errors")))
            require(0 < end["elapsed_ns"] <= right - left)
            extra.update(cpu=measure(before, after, clock.timebase), bracket_ns=right - left,
                         sampling_ns=left - started + finished - right)
        result = pipe.frame(6 << 20)
        pipe.finish()
        status = child.wait(timeout=5)
        record = cells.compact(spec, n, result, allow_h3=allow_h3)
        require(ready["errors"] == record["prime_errors"])
        if not ready["errors"]:
            require(all(end[k] == record[k] for k in ("successes", "errors", "elapsed_ns")))
        require(status == int(bool(ready["errors"] or record["errors"])))
        return {**record, **extra, "exit": status}
