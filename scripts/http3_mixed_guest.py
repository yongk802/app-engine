"""Unprivileged mixed-workload guest. Receives only two bounded control lines."""
from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
import re
import select
import sys
import time

import http3_mixed_diagnostic as client
from http3_mixed_diagnostic import require
import http3_mixed_server as server

MAX_LINE = 2 << 20
STRINGS = {
    "h2", "h3", "HTTP/2", "HTTP/3", "TLSv1.3", "stopped", "session_pool",
    "http3-mixed-diagnostic.v1", "PASS", "FAIL", "BLOCKED", "inputs", "probe", "approval",
    "prime", "clocks", "batch", "cleanup", "finished", "7.45.7", *client.LIBRARIES.values(), *client.ARMS,
}
FORBIDDEN = re.compile("secret|token|cookie|passwd|authorization|auth$|session_id|launch_id|header|"
                       "^pid$|password|bearer|credential|^key$|^body$|^path$|^payload$", re.I)


def sanitize(value, label=""):
    if isinstance(value, dict):
        require(len(value) <= 100)
        result = {}
        for key, item in value.items():
            require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key) and not FORBIDDEN.search(key))
            result[key] = sanitize(item, key)
        return result
    if isinstance(value, list):
        require(len(value) <= 1024)
        return [sanitize(item, label) for item in value]
    if isinstance(value, str):
        if label == "error":
            return value if value in ("timeout", "unverified") else "fixture_error"
        require(value in STRINGS or (label == "sha256" and re.fullmatch(r"[a-f0-9]{64}", value)))
        return value
    require(value is None or (type(value) in (int, float, bool) and math.isfinite(value)))
    return value


def guard():
    require(sys.platform == "linux" and sys.flags.isolated and not sys.flags.optimize and
            os.getuid() == os.geteuid() == 65534 and sys.version_info[:3] == (3, 12, 16))
    namespace = os.stat("/proc/self/ns/net").st_ino
    require(namespace > 0 and namespace != 4026531993 and Path("/.dockerenv").is_file())
    status = Path("/proc/self/status").read_text()
    require(re.search(r"^CapEff:\s+0+$", status, re.M) and re.search(r"^NoNewPrivs:\s+1$", status, re.M))
    require(os.statvfs("/").f_flag & os.ST_RDONLY and os.listdir("/sys/class/net") == ["lo"])
    require("SSLKEYLOGFILE" not in os.environ and os.environ.get("APP_ENGINE_MIXED_GUEST") == "1")
    return namespace


def emit(data):
    frame = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    require(len(frame) < MAX_LINE)
    print(frame, flush=True)


def wait(message):
    deadline = time.monotonic() + 40
    with open(os.dup(0), "rb", buffering=0) as stream:
        for byte in (message + "\n").encode():
            timeout = deadline - time.monotonic()
            require(timeout > 0 and select.select([stream], [], [], timeout)[0])
            require(stream.read(1) == bytes([byte]))


def trial(root, arm, full, *, study=False):
    end = {"event": "end", "released": False, "status": "BLOCKED", "stage": "guard"}
    try:
        namespace = guard()
        require(arm in client.ARMS and type(full) is bool)
        tools = client.runtime()
        scratch = root / "run"
        scratch.mkdir(mode=0o700)
        ca = root / "id" / "ca.pem"
        end["stage"] = "startup"
        options = {"counters": {}} if study else {}
        with server.serve(arm, root / "source", scratch, root / "edge", ca.parent, **options) as (port, pids):
            end["stage"] = "ready"
            emit({"event": "ready", "port": port, "netns": namespace, "arm": arm, "client": sanitize(tools)})
            wait("go")
            end.update(stage="client", status="FAIL")
            if full:
                data = asyncio.run(client.measure(arm, port, ca, pids))
            else:
                data = {"status": "PASS", "probe": client.probe(client.ARMS[arm], port, ca)}
            end["stage"] = "validation"
            emit({"event": "result", "workload": sanitize(data)})
            end["stage"] = "release"
            wait("stop")
        require(not any(scratch.iterdir()))
        if study:
            end["resources"] = sanitize(options["counters"])
        end.update(released=True, stage="finished", status=data["status"])
    except Exception:  # static-gate: allow-silent-fallback only bounded status and stage leave the guest
        end["error"] = "unverified"
    return end


def main():
    os.umask(0o077)
    arm, mode = sys.argv[1:]
    require(mode in ("probe", "mixed") or arm == "go_h3" and mode in ("reads-probe", "reads-mixed"))
    end = trial(Path("/tmp/lab"), arm, mode.endswith("mixed"), study=mode.startswith("reads-"))
    emit(end)
    return int(end["status"] != "PASS")
