"""Opt-in delivery diagnostics on the offline conventional reference host."""
from __future__ import annotations

import argparse
import datetime
from itertools import product
from pathlib import Path
import tempfile
import time

import http3_static_cells as cells
from http3_static_cells import integer, require
from http3_static_cpu import Darwin
import http3_static_driver as driver
import http3_static_server as server
import run_http3_static_reference as ref
import stage_http3_artifacts as stage

CLIENT_SHA = "c774b5610fc2b5b39d85247d0467a914fb5fab8a594041aa2439fca43c914b20"
SCHEMA = "app-engine.delivery.v1"
ATTEMPTS = {"assigned_new", "dial_with_reuse", "request_writes", "request_errors"}
BATCH = "appengine_staticbatch"
LEASE = "appengine_staticlease"
BUILDS = {"stock": (), "batch": (BATCH,), "lease": (LEASE,), "both": (BATCH, LEASE)}
PRIVATE = {"dials", "hits", "peak_idle", "idle", "active", "idle_limit", "remaining_sockets"}
STATIC = {"static_probes", "static_confirmed", "static_batched"}
PROFILE = "appengine_deliveryprofile"
METER = set(("transfers responses response_errors verified_hybrid transport_reuse dials dial_errors "
             "tls_starts tls_ok tls_ns tls_errors reads read_bytes reads_le_4096 read_errors writes "
             "write_bytes writes_le_4096 write_errors flushes flush_errors").split())
SIZES = {"receive_window_per_connection_bytes": 384 << 10, "receive_window_per_stream_bytes": 128 << 10,
         "max_request_streams_per_connection": 16, "upload_chunk_bytes": 32768, "response_copy_chunk_bytes": 32768}
LIMITS = {"connections": 32, "exchanges": 64}
LOANS = {"response_buffers_idle", "response_buffers_allocated"}


def specs(modes=("warm", "fresh"), workers=4):
    return [{"protocol": proto, "workload": task, "mode": mode, "workers": workers}
            for mode, proto, task in product(modes, ("h1", "h2"), cells.WORKLOADS)]


def environment(client):
    revision = stage.identity()
    ref.pinned(client, CLIENT_SHA)
    for name, pin in ref.GATES.items():
        ref.pinned(stage.ROOT / "docs/transport" / name, pin)
    for src in ref.CLIENT, server.REFERENCE:
        stage.run("git", "merge-base", "--is-ancestor", src, revision)
    require(stage.run("go", "mod", "verify", cwd=stage.ROOT / "scripts/http3-edge") == "all modules verified")
    return {"source": revision, "tree": stage.run("git", "rev-parse", "HEAD^{tree}"),
            "host": ref._host(), "toolchain": "go1.27.5", "quic_go": stage.QUIC[2],
            "client": {"source": ref.CLIENT, "sha256": CLIENT_SHA, "gomaxprocs": 4, "cpu_included": False},
            "go_default": False, "tls": "hybrid-required", "network": "loopback", "loss": 0, "gates": ref.GATES}


def build(binary, revision, name, instrumented):
    tags = list(BUILDS[name]) + ([PROFILE] if instrumented else [])
    args = ["-tags=" + ",".join(tags)] if tags else []
    require(not binary.exists() and binary.is_absolute())
    stage.run("go", "build", "-p", "1", "-mod=readonly", "-trimpath", *args, "-o", binary, ".",
              cwd=stage.ROOT / "scripts/http3-edge")
    info = stage.run("go", "version", "-m", binary)
    stage.build_info(info, revision, "darwin", "arm64")
    fields = [line.split()[1] for line in info.splitlines()[1:] if line.split()[0] == "build"]
    require("-trimpath=true" in fields and [s for s in fields if s.startswith("-tags=")] == args)
    return {"tags": tags, "sha256": stage.sha(binary)}


def counters(path, instrumented, treatment="stock"):
    """Never persist the raw log, arbitrary dimensions, strings or exception text."""
    prefix = b"app-engine edge resources "
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 32 << 20)
    with path.open("rb") as stream:
        line, = (s[len(prefix):] for s in stream if s.startswith(prefix))
    row = cells.decode(line, 16384)
    groups = {k: {"active", "limit", "peak", "refused"} for k in LIMITS}
    if instrumented:
        groups["delivery"] = METER | ATTEMPTS | (STATIC if BUILDS[treatment] else set())
    if LEASE in BUILDS[treatment]:
        groups["private_reads"] = PRIVATE
    scalars = LOANS | SIZES.keys()
    require(row.keys() == groups.keys() | scalars and all(integer(row[k]) for k in scalars))
    for key, fields in groups.items():
        require(type(row[key]) is dict and row[key].keys() == fields and all(integer(n) for n in row[key].values()))
    return row


def clean(row):
    if "private_reads" in row:
        reads = row["private_reads"]
        if (reads["idle_limit"] != 16 or reads["peak_idle"] > 16 or
                reads["idle"] or reads["active"] or reads["remaining_sockets"]):
            return False
    for key, limit in LIMITS.items():
        counts = row[key]
        if counts["limit"] != limit or counts["active"] or counts["refused"] or not 0 < counts["peak"] <= limit:
            return False
    return (all(row[k] == v for k, v in SIZES.items()) and
            0 < row["response_buffers_allocated"] == row["response_buffers_idle"] <= LIMITS["exchanges"])


def complete(cell):
    return (cell["issued"] == cell["successes"] == cell["n"] and not cell["prime_errors"] and
            not cell["errors"] and cell["exit"] == 0 and cell["cpu"]["valid"])


def assignments(m, leased, metadata):
    n = m["transfers"]
    if not m.keys() & ATTEMPTS:
        # Preserve the original result for earlier, already pinned evidence.
        return m["transport_reuse"] + m["dials"] + leased["hits"] == n
    if not ATTEMPTS <= m.keys() or m["request_errors"] or m["request_writes"] != n:
        return False
    # GotConn is reported on Transport dispatch. Direct ClientConn requests
    # instead have an explicit checkout. Count new assignments, not dials.
    races = m["dial_with_reuse"]
    return (races <= m["transport_reuse"] and (metadata or not m["transport_reuse"]) and
            m["assigned_new"] + m["transport_reuse"] + leased["hits"] + leased["dials"] == n and
            m["assigned_new"] + leased["dials"] + races == m["dials"])


def accounted(counter, result, treatment="stock"):
    if not clean(counter) or not complete(result):
        return False
    m = counter["delivery"]
    n = result["n"] + len(result["primes"])
    reads = {"hits": 0, "dials": 0}
    if BUILDS[treatment]:
        expected = 0 if result["workload"] == "small_json" else n
        if (m["static_probes"] != expected or m["static_confirmed"] != expected or
                m["static_batched"] != expected * int(BATCH in BUILDS[treatment])):
            return False
        if LEASE in BUILDS[treatment]:
            reads = counter["private_reads"]
            hits = reads["hits"]
            if hits + reads["dials"] != expected or (result["mode"] == "fresh" and hits):
                return False
            if expected and (reads["dials"] != m["dials"] or (result["mode"] == "warm" and not hits)):
                return False
    return (all(m[k] == 0 for k in METER if k.endswith("_errors")) and
            m["transfers"] == m["responses"] == m["verified_hybrid"] == n and
            0 < m["dials"] == m["tls_starts"] == m["tls_ok"] and m["tls_ns"] > 0 and
            assignments(m, reads, result["workload"] == "small_json") and
            m["read_bytes"] == m["write_bytes"] == result["expected_bytes"] * n and
            m["reads"] >= n and m["flushes"] >= m["writes"] >= n and
            m["reads_le_4096"] <= m["reads"] and m["writes_le_4096"] <= m["writes"])


def launch(folder, clock, client, binary, source, certs, specs, n, arm, instrumented, conventional=False):
    # The historical harness calls every Go server tcp_only. Only export
    # the actual revision of the archive we supplied and the teardown evidence.
    name = "nginx_a" if conventional else "tcp_only"
    evidence = {}
    root, context = certs
    nginx = ref.NGINX.resolve(strict=True) if conventional else None
    try:
        with server.serve(name, clock, source, folder, binary, nginx, root, context, evidence,
                          static_lab=not conventional and bool(BUILDS[arm["name"]])) as (port, stack):
            for spec in specs:
                args = driver.command(client, spec, n, port, root / "ca.pem")
                arm["cells"].append(driver.drive(args, spec, n, clock, stack))
    finally:
        for k in ("released", "tcp_released", "stack", "udp_rebound"):
            if k in evidence:
                arm[k] = evidence[k]
    require(arm["released"] and arm["tcp_released"] == 2 and arm["stack"] == ["engine", "edge"])
    if not conventional:
        arm["counters"] = counters(folder / "owner.log", instrumented, arm["name"])


def profile(root, client, record, name):
    rev = record["environment"]["source"]
    clock = Darwin()
    record["calibration"] = clock.calibrate()
    source, binary = root / "engine", root / "edge"
    record["build"] = build(binary, rev, name, True)
    stage.archive(source, rev, server.FILES)
    files = stage.collect(source, server.FILES)
    record["archive_sha256"] = ref.digest(files)
    certs = root, server.identity(root)
    record["certificate_sha256"] = stage.sha(root / "server.pem")
    for i, spec in enumerate(specs()):
        arm = {"name": name, "source": rev, "cells": []}
        record["arms"].append(arm)
        launch(root / str(i), clock, client, binary, source, certs, [spec], 32, arm, True)
        arm["accounted"] = accounted(arm["counters"], arm["cells"][0], name)
        print(i + 1, spec["mode"], spec["protocol"], spec["workload"], arm["accounted"], flush=True)
    require(stage.collect(source, server.FILES) == files and stage.sha(binary) == record["build"]["sha256"])


def capture(output, client, name, run=profile):
    require(output.is_absolute() and output.resolve() == output and output.parent.is_dir())
    stage.new_folder(output, stage.ROOT)
    start = time.monotonic_ns()
    record = {"schema": SCHEMA, "study": run.__name__, "release": "BLOCKED", "status": "stopped", "arms": [],
              "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        record["environment"] = environment(client)
        with tempfile.TemporaryDirectory(dir=output) as folder:
            run(Path(folder), client, record, name)
        require(environment(client) == record["environment"])
        record["status"] = "complete" if all(a["accounted"] for a in record["arms"]) else "failed"
    except Exception as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["wall_ns"] = time.monotonic_ns() - start
        ref.save(output / "result.json.gz", record)
    return record["status"] == "complete"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--name", required=True, choices=BUILDS)
    options = parser.parse_args()
    raise SystemExit(int(not capture(options.output, options.client, options.name)))
