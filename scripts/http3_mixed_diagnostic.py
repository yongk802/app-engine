"""Client side of the private 0.5% mixed diagnostic. No impairment or listener setup."""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import math
import os
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

import benchmark_http3_mixed as mixed
import benchmark_managed_transport as managed

ARMS = {"nginx_h2": "h2", "caddy_h3": "h3", "go_h3": "h3"}
LOOPBACK = "127.0.0.1"
STREAM_DIGEST = hashlib.sha256(b"x" * (48 * 8192)).hexdigest()
LIBRARIES = {"libcurl": "8.23.0", "GnuTLS": "3.8.14", "nghttp2": "1.69.0",
             "ngtcp2": "1.22.1", "nghttp3": "1.15.0"}


def require(condition):
    if not condition:
        raise ValueError("unverified mixed diagnostic")


def versions(loaded, cli):
    """Check both consumers. A corrected CLI alone says nothing about PycURL."""
    require(loaded.startswith("PycURL/7.45.7 ") and cli.startswith("curl 8.23.0 "))
    for line in (loaded, cli):
        for name, version in LIBRARIES.items():
            require([part for part in line.split() if part.startswith(name + "/")] == [f"{name}/{version}"])
    return {"pycurl": "7.45.7", **LIBRARIES}


def _output(*args):
    return subprocess.run(args, input=b"", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=8, check=True).stdout


def runtime():
    require(sys.platform == "linux" and 0 < os.getuid() == os.geteuid() and "SSLKEYLOGFILE" not in os.environ)
    import pycurl

    cli = _output("curl", "-q", "--version").splitlines()[0].decode("ascii")
    return versions(pycurl.version, cli)


def probe(proto, port, ca):
    # GnuTLS curl does not print H3 ALPN. Independently confirm the selected
    # protocol with the same CA, IP and port. Never return the TLS transcript.
    address = f"{LOOPBACK}:{port}"
    tls = _output("openssl", "s_client", "-quic" if proto == "h3" else "-tls1_3", "-no_ticket",
                  "-verify_ip", LOOPBACK, "-verify_return_error", "-CAfile", str(ca), "-alpn", proto,
                  "-connect", address).splitlines()
    require([line for line in tls if line.startswith(b"ALPN protocol:")] == [b"ALPN protocol: " + proto.encode()]
            and (b"Verification: OK" in tls or b"Verify return code: 0 (ok)" in tls))
    reply = _output("curl", "-q", "--noproxy", "*", "--http3-only" if proto == "h3" else "--http2",
                    "--cacert", str(ca), "--tlsv1.3", "--tls-max", "1.3", "--max-time", "6", "-o", os.devnull,
                    "-w", "%{response_code} %{http_version} %{ssl_verify_result} %{num_connects}",
                    f"https://{address}/api/engine")
    require(reply == f"200 {proto[-1]} 0 1".encode())
    return {"status": 200, "tls": "TLSv1.3", "alpn": proto, "verified": True, "http_version": f"HTTP/{proto[-1]}"}


def _owner(pid):
    path = Path(f"/proc/{pid}")
    fields = (path / "stat").read_bytes().rsplit(b")", 1)[1].split()
    require(path.stat().st_uid == os.geteuid() and fields[0] not in (b"Z", b"X"))
    return int(fields[1]), int(fields[19])  # parent and process start tick


def _unique(pids):
    return len(set(pids.values())) == len(pids) and all(
        type(pid) is int and 1 < pid < 2**31 and pid != os.getpid() for pid in pids.values())


def owners(arm, pids):
    require(set(pids) == {"engine", "edge", "app"} and _unique(pids))
    identities = {pid: _owner(pid) for pid in pids.values()}
    require(identities[pids["app"]][0] == pids["engine"])
    if arm == "go_h3":
        require(identities[pids["edge"]][0] == pids["engine"])
    return identities


def _clock(pid):
    # Use the process clock (all threads), not a single /proc task or
    # tick-quantized utime/stime. libc validates the kernel clock ID.
    clock = ctypes.c_int()
    require(ctypes.CDLL(None).clock_getcpuclockid(pid, ctypes.byref(clock)) == 0)
    resolution = round(time.clock_getres(clock.value) * 1e9)
    require(0 < resolution <= 1000)
    return clock.value, resolution


def _sample(clocks):
    start = time.monotonic_ns()
    counters = {role: time.clock_gettime_ns(clock) for role, (clock, _) in clocks.items()}
    return {"start_ns": start, "end_ns": time.monotonic_ns(), "counters_ns": counters}


def _totals(cpu):
    samples = cpu["samples"]
    require(len(samples) == 9 and None not in samples)
    totals = {}
    for role, resolution in cpu["resolution_ns"].items():
        values = [sample["counters_ns"][role] for sample in samples]
        require(0 <= values[0] and values == sorted(values) and values[-1] - values[0] > resolution)
        totals[role] = values[-1] - values[0]
    cpu.update(delta_ns=totals, total_ns=sum(totals.values()))


def _shorts(rows, first):
    require(len(rows) == 64 and rows[0]["scheduled_ms"] >= first)
    slots = [[] for _ in range(4)]
    for index, row in enumerate(rows):
        scheduled, queued, issued, complete = (row[k + "_ms"] for k in ("scheduled", "enqueued", "issued", "complete"))
        require(row["request_index"] == index and row["session_index"] == index % 4
                and scheduled == rows[0]["scheduled_ms"] + 12.5 * index
                and queued <= issued <= complete and math.isfinite(complete)
                and row["queue_ms"] == issued - queued and row["latency_ms"] == complete - scheduled
                and row["scheduler_delay_ms"] == queued - scheduled and row["curl"]["new_connections"] == 0)
        pool = slots[index % 4]
        pool[:] = [end for end in pool if end > issued]
        require(len(pool) < 2)
        pool.append(complete)


def validate_epoch(epoch, index, version):
    streams, upload, rows = epoch["streams"], epoch["upload"], epoch["short_requests"]
    require(epoch["valid"] and epoch["epoch_index"] == index and len(streams) == 4)
    require(all(r["error"] is None and r["http_version"] == version and r["status"] == 200
                for r in (*streams, upload, *rows)))
    for session, stream in enumerate(streams):
        stamps = stream["event_arrival_ms"]
        require(stream["session_index"] == session and stream["payload_verified"]
                and stream["sha256"] == STREAM_DIGEST and len(stamps) == stream["event_count"] == 48
                and stamps == sorted(stamps) and 0 <= stream["start_ms"] <= stamps[0] <= stamps[-1] <= stream["finish_ms"])
    sends = upload["chunk_send_ms"]
    require(upload["session_index"] == index % 4 and upload["digest_verified"] and upload["bytes"] == 1048576
            and upload["sha256"] == mixed.UPLOAD_DIGEST and len(sends) == 16
            and sends == sorted(sends) and sends[-1] <= upload["response_complete_ms"]
            and max(s["event_arrival_ms"][0] for s in streams) <= upload["start_ms"] <= sends[0])
    curl = upload["curl"]
    ready, drained = curl["upload_ready_ms"], curl["upload_drained_ms"]
    require(curl["new_connections"] == 0 and len(ready) == len(drained) == 16
            and all(previous <= offered <= taken for previous, offered, taken in zip([0] + drained[:-1], ready, drained)))
    _shorts(rows, sends[0])
    overlap = mixed._overlap(streams, upload, rows)
    require(overlap == epoch["overlap"] and overlap["scheduled_arrivals"] >= 32 and overlap["issued_requests"] >= 8)


def _client(proto, port, ca):
    from http3_proxy_client import CurlTransport

    return httpx.AsyncClient(base_url=f"https://{LOOPBACK}:{port}", headers={"Host": f"localhost:{port}"},
                             trust_env=False, transport=CurlTransport(proto, ca, 1))


def _connections(report, pools, phase):
    connections = report.setdefault("primary_connections", {})
    transports = [pool._transport for pool in pools]
    connections[phase] = [transport.new_connections for transport in transports]
    connections[f"cancelled_{phase}"] = [transport.cancelled for transport in transports]
    require(len({id(t) for t in transports}) == 4 and connections[phase] == [1] * 4
            and connections[f"cancelled_{phase}"] == [0] * 4)


async def _batch(report, suite, pools, sessions, clocks):
    # Use the frozen epoch, including its shared short queues and overlap
    # boundary. Retain every completed epoch even if a later one is interrupted.
    epochs = []
    primary = report["primary"] = {"valid": False, "epochs": epochs, "trace_short_path": True,
                                    "upload_lane": "session_pool"}
    samples = [_sample(clocks)]
    report["cpu"] = {"samples": samples, "resolution_ns": {r: v[1] for r, v in clocks.items()}}
    report["stage"] = "batch"
    started = primary["started_monotonic_ns"] = time.monotonic_ns()
    for index in range(8):
        start = time.monotonic_ns()

        def elapsed(start=start):
            return (time.monotonic_ns() - start) / 1e6

        epoch = await mixed._epoch(pools, suite.app_headers, sessions, index, elapsed, None, True)
        end = time.monotonic_ns()
        try:
            samples.append(_sample(clocks))
        except OSError:
            # Retain the workload outcome even when the counter becomes unavailable.
            samples.append(None)
        epochs.append({**epoch, "start_offset_ms": (start - started) / 1e6, "duration_ms": (end - start) / 1e6})
    latencies = [r["latency_ms"] for epoch in epochs for r in epoch["short_requests"] if r["error"] is None]
    primary.update(finished_monotonic_ns=end, duration_ms=(end - started) / 1e6,
                   short_latency_ms=latencies, successful_short_requests=len(latencies))


async def _work(scope, report, proto, port, ca, pids, suite, sessions, app):
    report["stage"] = "prime"
    require(len({s["session_id"] for s in sessions}) == 4 and len({s["launch_id"] for s in sessions}) == 1)
    pools = [await scope.enter_async_context(_client(proto, port, ca)) for _ in sessions]
    for session, pool in zip(sessions, pools):
        warmed = managed.ManagedBenchmark(pool, port, None, version=suite.version)
        require(await warmed.child_pid(session) == app)
    _connections(report, pools, "before")
    report["stage"] = "clocks"
    roles = {**pids, "app": app}
    identities = owners(report["arm"], roles)
    clocks = {role: _clock(pid) for role, pid in roles.items()}
    require(len({clock for clock, _ in clocks.values()}) == 3)
    await _batch(report, suite, pools, sessions, clocks)
    _connections(report, pools, "after")
    require(owners(report["arm"], roles) == identities)
    primary = report["primary"]
    for index, epoch in enumerate(primary["epochs"]):
        validate_epoch(epoch, index, suite.version)
    require(primary["successful_short_requests"] == 512)
    report["stage"] = "clocks"
    _totals(report["cpu"])
    primary["valid"] = True
    report["p95_ms"] = sorted(primary["short_latency_ms"])[math.ceil(.95 * 512) - 1]
    report["stage"] = "cleanup"


async def _exercise(report, proto, port, ca, pids):
    async with AsyncExitStack() as scope:
        control = await scope.enter_async_context(_client(proto, port, ca))
        suite = managed.ManagedBenchmark(control, port, None, version=f"HTTP/{proto[-1]}")
        report["approval"] = await suite.setup_approval()
        sessions, app = [], None
        try:
            for _ in range(4):
                session, _ = await suite.open_session()
                sessions.append(session)
            pid = await suite.child_pid(sessions[0])
            owners(report["arm"], {**pids, "app": pid})
            app = pid
            await _work(scope, report, proto, port, ca, pids, suite, sessions, app)
        finally:
            report["cleanup"] = {"verified": False}
            cleanup = await asyncio.wait_for(suite.release_sessions(sessions, app), timeout=15)
            require(cleanup.get("closed_sessions") == 4 and cleanup["launch_state"] == "stopped"
                    and cleanup["active_launches"] == 0 and cleanup["child_exited"] is True)
            report["cleanup"] = {**cleanup, "verified": True}


async def measure(arm, port, ca, pids, *, loss_percent=0.5):
    """One synthetic arm. Caller supplies owned roles and separately proves the shaped path."""
    report = {"schema": "http3-mixed-diagnostic.v1", "status": "BLOCKED", "stage": "inputs",
              "go_default": False, "release": "BLOCKED", "p95_ms": None, "p99_ms": None}
    try:
        require(arm in ARMS and type(port) is int and 1024 <= port <= 65535 and loss_percent == 0.5
                and set(pids) == {"engine", "edge"} and _unique(pids))
        report.update(arm=arm, requested_loss_percent_per_direction=loss_percent)
        proto = ARMS[arm]
        report["client"] = runtime()
        report.update(stage="probe", status="FAIL")
        report["probe"] = probe(proto, port, ca)
        report["stage"] = "approval"
        await asyncio.wait_for(_exercise(report, proto, port, ca, pids), timeout=180)
        report.update(stage="finished", status="PASS")
    except Exception as exc:  # noqa: BLE001  # static-gate: allow-silent-fallback failure returned in the redacted arm receipt
        # Messages and tracebacks may contain session paths or headers.
        if report["stage"] == "clocks" and report.get("cleanup", {}).get("verified"):
            report["status"] = "BLOCKED"
        report["error"] = "timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) else "unverified"
    return report
