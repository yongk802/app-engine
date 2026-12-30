"""Pin and execute one conventional measurement block on the private reference host."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime
import gzip
import hashlib
from importlib import metadata, util
import json
import logging
import os
from pathlib import Path
import platform
import ssl
import subprocess
import sys
import tempfile
import time

import http3_static_cells as cells
from http3_static_cells import integer, require
from http3_static_cpu import Darwin
import http3_static_driver as driver
import http3_static_server as server
import stage_http3_artifacts as stage

SCHEMA = "app-engine.static-series.v1"
CLIENT = "d59a5740bda2eeb46237f9e8d81dc552dac130b9"
REQUESTS = 1024
CONTROL_BLOCKS = 2
REQUIRED = 20
NGINX = Path("/opt/homebrew/bin/nginx")
MAX_BYTES = 16 << 20
GATES = {
    "acceptance-gates.v1.json": "88305bdd44bf1203f89db013ebbea48ad2b1645f54d59d647cca3f9c92c9cf6e",
    "qualification-matrix.v1.json": "c19162fe487ad09afc3a9e2922acdd74b28901e71b7203c22c80ffab3f3e3975",
}


def packed(data):
    return (json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def digest(data):
    return hashlib.sha256(packed(data)).hexdigest()


def _unique(items):
    result = dict(items)
    require(len(items) == len(result))
    return result


def load(path):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_BYTES)
    with gzip.open(path, "rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    require(0 < len(data) <= MAX_BYTES)
    value = json.loads(data, object_pairs_hook=_unique)
    require(isinstance(value, dict))
    packed(value)  # also reject non-finite numbers
    return value


def save(path, data):
    raw = packed(data)
    require(len(raw) <= MAX_BYTES)
    compressed = gzip.compress(raw, compresslevel=4, mtime=0)
    with path.open("xb") as stream:
        stream.write(compressed)
    require(digest(load(path)) == digest(data))


def pinned(path, pin):
    require(path.is_absolute() and path.is_file() and not path.is_symlink() and stage.sha(path) == pin)


def registration(inputs):
    def sequence(is_control):
        return [{"number": n, "seed": 20261222 + n, "arms": cells.schedule(n, is_control)}
                for n in range(1, (CONTROL_BLOCKS if is_control else 24) + 1)]
    return {"schema": SCHEMA, "inputs": inputs, "requests": REQUESTS, "go_default": False, "release": "BLOCKED",
            "required": REQUIRED, "control_blocks": CONTROL_BLOCKS, "bootstrap": {"seed": 20261222, "samples": 10000},
            "schedule": {"control": sequence(True), "comparison": sequence(False)}}


def _client(options, proof):
    edge = options.edge
    pinned(edge, proof["edges"]["darwin-arm64"]["sha256"])
    stage.build_info(stage.run("go", "version", "-m", edge), server.CANDIDATE, "darwin", "arm64")
    pinned(options.client, options.client_sha256)
    lines = stage.run("go", "version", "-m", options.client).splitlines()
    require(lines[0].endswith(" go1.27.5") and lines[1].split() == ["path", "app-engine-http3-edge/cmd/cell-client"])
    fields = [row.split() for row in lines[2:]]
    for pair in ("CGO_ENABLED=0", "-trimpath=true", "GOARCH=arm64", "GOOS=darwin", "vcs=git",
                 "vcs.revision=" + CLIENT, "vcs.modified=false"):
        require(fields.count(["build", pair]) == 1)
    require(all(row[0] in ("build", "mod") for row in fields))
    require(os.access(edge, os.X_OK) and os.access(options.client, os.X_OK))
    return {"source": CLIENT, "sha256": options.client_sha256, "gomaxprocs": 4}


def _host():
    require(sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() != 0)
    require(sys.version_info[:3] == (3, 15, 2) and ssl.OPENSSL_VERSION.startswith("OpenSSL 4.1.0 ")
            and not sys.flags.optimize and not os.environ.get("SSLKEYLOGFILE"))
    cpu, ram, physical, logical = stage.run("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string", "hw.memsize",
                                            "hw.physicalcpu", "hw.logicalcpu").splitlines()
    require(cpu == "Apple M4 Max" and int(ram) == 64 << 30 and physical == logical == "16")
    deps = {name: metadata.version(name) for name in
            ("uvicorn", "fastapi", "starlette", "pydantic", "anyio", "h11", "cryptography")}
    require(deps["uvicorn"] == "0.54.0" and not any(util.find_spec(k) for k in ("uvloop", "httptools")))
    return {"cpu": cpu, "ram": int(ram), "cores": int(physical), "os": platform.mac_ver()[0],
            "arch": platform.machine(), "kernel": platform.release(), "python": platform.python_version(),
            "python_image_sha256": stage.sha(Path(os.fsdecode(Darwin().interpreter))), "openssl": ssl.OPENSSL_VERSION,
            "dependencies": deps, "uvicorn": {"http": "h11", "loop": "asyncio", "workers": 1}}


def inputs(options):
    runner = stage.identity()
    for name, pin in GATES.items():
        pinned(stage.ROOT / "docs/transport" / name, pin)
    for rev in server.CANDIDATE, server.REFERENCE, CLIENT:
        stage.run("git", "merge-base", "--is-ancestor", rev, runner)
    pinned(options.proof, options.proof_sha256)
    require(options.proof.stat().st_size <= 1 << 20)
    proof = json.loads(options.proof.read_bytes(), object_pairs_hook=_unique)
    require(proof["status"] == "PASS" and proof["stage"] == "complete" and proof["source"] == server.CANDIDATE
            and proof["tools"]["go"] == "go1.27.5" and proof["go_default"] is False)
    client = _client(options, proof)
    pinned(options.nginx, proof["nginx_sha256"])
    require(stage.libraries(options.nginx) == proof["libraries"]["nginx"])
    nginx = subprocess.run([options.nginx, "-V"], check=True, capture_output=True,
                           env={"LC_ALL": "C"}, timeout=5).stderr
    require(b"nginx/1.31.7" in nginx and b"--with-http_v2_module" in nginx and b"--with-http_ssl_module" in nginx)
    pins = {}
    with tempfile.TemporaryDirectory(dir=options.output) as folder:
        for rev in (server.REFERENCE, server.CANDIDATE):
            source = Path(folder) / rev
            stage.archive(source, rev, server.FILES)
            files = stage.collect(source, server.FILES)
            require(files["requirements.txt"] == proof["pins"]["requirements.txt"])
            pins[rev] = digest(files)
    return {"runner": runner, "runner_tree": stage.run("git", "rev-parse", "HEAD^{tree}"),
            "host": _host(), "client": client, "edge_sha256": proof["edges"]["darwin-arm64"]["sha256"],
            "edge_source": server.CANDIDATE, "reference": server.REFERENCE, "archives": pins,
            "nginx": {"version": "1.31.7", "sha256": proof["nginx_sha256"], "libraries": proof["libraries"]["nginx"]},
            "gates": GATES, "proof_sha256": options.proof_sha256, "go": proof["tools"]["go"],
            "go_servers": "default", "network": "loopback", "loss": 0, "client_cpu_excluded": True}


def history(root, pin, control):
    prefix = "control" if control else "comparison"
    paths = sorted(root.glob(prefix + "-*.json.gz"))
    # This coordinator has no automatic exception or replacement mechanism.
    # A stopped measurement is retained for review and prevents resumption.
    require(len(paths) <= (CONTROL_BLOCKS if control else REQUIRED))
    result = []
    for number, path in enumerate(paths, 1):
        require(path.name == f"{prefix}-{number:02d}.json.gz")
        row = load(path)
        require(row["status"] == "complete" and row["schema"] == SCHEMA and row["control"] is control
                and integer(row["number"]) and row["number"] == number and row["requests"] == REQUESTS
                and row["registration_sha256"] == pin)
        result.append(row)
    return result


def measure(options, block, journal):
    clock = Darwin()
    block["calibration"] = clock.calibrate()
    control = block["control"]
    number = block["number"]
    with tempfile.TemporaryDirectory(dir=options.output) as directory:
        root = Path(directory)
        context = server.identity(root)
        block["certificate_sha256"] = stage.sha(root / "server.pem")
        for rec in cells.schedule(number, control):
            name = rec["arm"]
            arm = {"arm": name, "cells": []}
            block["arms"].append(arm)
            source = root / ("src-" + name)
            rev = server.source_revision(name)
            stage.archive(source, rev, server.FILES)
            pins = stage.collect(source, server.FILES)
            require(digest(pins) == options.archives[rev])
            with server.serve(name, clock, source, root / name, options.edge, options.nginx, root, context, arm) as live:
                port, stack = live
                for spec in rec["cells"]:
                    args = driver.command(options.client, spec, REQUESTS, port,
                                          None if spec["protocol"] == "plain" else root / "ca.pem")
                    result = driver.drive(args, spec, REQUESTS, clock, stack)
                    result["arm"] = name
                    arm["cells"].append(result)
                    journal.write(packed(result))
                    journal.flush()
            require(arm["released"] and stage.collect(source, server.FILES) == pins)
            print(json.dumps({"arm": name, "number": number, "cells": len(arm["cells"]),
                              "successes": sum(row["successes"] for row in arm["cells"])}), flush=True)
    require(inputs(options) == options.frozen)


def capture(path, pin, number, control, options):
    start = time.monotonic_ns()
    block = {"schema": SCHEMA, "registration_sha256": pin, "number": number,
             "control": control, "status": "stopped", "requests": REQUESTS, "arms": [],
             "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    if path.exists() or path.is_symlink():
        raise FileExistsError()
    journal = path.with_suffix(".partial")
    with journal.open("xb") as stream:
        try:
            measure(options, block, stream)
            block["status"] = "complete"
        except Exception as exc:
            block["error"] = type(exc).__name__
            logging.error("static block %d stopped (%s)", number, block["error"])
        finally:
            block["wall_ns"] = time.monotonic_ns() - start
            save(path, block)
    if block["status"] == "complete":
        journal.unlink()  # this attempt's timings are now verified in the permanent block
        return True
    return False


@contextmanager
def locked(options):
    import fcntl

    path = options.output
    require(path.is_absolute() and not path.is_symlink() and not path.resolve().is_relative_to(stage.ROOT))
    if options.action == "plan":
        path.mkdir(mode=0o700)
    require(path.is_dir() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def exercise(options):
    root = options.output
    plan = root / "registration.json.gz"
    options.nginx = NGINX.resolve(strict=True)
    options.frozen = inputs(options)
    options.archives = options.frozen["archives"]
    registered = registration(options.frozen)
    if options.action == "plan":
        save(plan, registered)
        return {"status": "registered", "sha256": stage.sha(plan)}
    pin = options.registration_sha256
    pinned(plan, pin)
    require(load(plan) == registered and not list(root.glob("*.partial")))
    if options.action in ("repeatability", "grade"):
        return grade(root, pin, options.action == "repeatability")
    control = options.action == "control"
    if not control:
        prerequisite(root, pin, options.control_sha256)
    seen = history(root, pin, control)
    number = 1 + len(seen)
    require(number <= (CONTROL_BLOCKS if control else REQUIRED))
    path = root / f"{options.action}-{number:02d}.json.gz"
    ok = capture(path, pin, number, control, options)
    return {"number": number, "status": "complete" if ok else "stopped", "sha256": stage.sha(path)}


def _summary(root, pin, rows, control):
    import http3_static_verdict as verdict
    prefix = "control" if control else "comparison"
    hashes = [stage.sha(root / f"{prefix}-{row['number']:02d}.json.gz") for row in rows]
    result = verdict.summarize(rows, control=control)
    return {"registration_sha256": pin, "block_sha256": hashes, "summary": result}


def grade(root, pin, control):
    rows = history(root, pin, control)
    require(len(rows) == (CONTROL_BLOCKS if control else REQUIRED))
    record = _summary(root, pin, rows, control)
    path = root / ("repeatability.json.gz" if control else "verdict.json.gz")
    save(path, record)
    return {"status": "graded", "sha256": stage.sha(path)}


def prerequisite(root, pin, control_pin):
    """Require the saved same-source preflight before any measured comparison."""
    path = root / "repeatability.json.gz"
    pinned(path, control_pin)
    rows = history(root, pin, True)
    require(len(rows) == CONTROL_BLOCKS)
    record = load(path)
    summary = record["summary"]
    require(summary["control"] is True and summary["complete_blocks"] == CONTROL_BLOCKS)
    require(digest(record) == digest(_summary(root, pin, rows, True)))
    require(all(r["successes"] == REQUESTS and r["cpu"]["valid"]
                for b in rows for a in b["arms"] for r in a["cells"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "control", "repeatability", "comparison", "grade"])
    for name in ("edge", "proof", "client", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("client", "proof", "registration", "control"):
        parser.add_argument("--" + name + "-sha256", required=name in ("client", "proof"))
    options = parser.parse_args()
    os.umask(0o077)
    try:
        with locked(options):
            result = exercise(options)
    except Exception as exc:
        result = {"status": "stopped", "error": type(exc).__name__}
        logging.error("reference run stopped (%s)", result["error"])
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] == "stopped")


if __name__ == "__main__":
    raise SystemExit(main())
