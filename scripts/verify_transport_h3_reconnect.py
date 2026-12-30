"""Q-R03 adjunct. Close an owned active H3 connection and recover on a fresh one.

A private HTTP/1.1 observer holds the same synthetic session throughout.
No provider impairment, network partition, migration or production credit.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import secrets
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx

import benchmark_managed_transport as managed
import verify_transport_cancel as cancel
import verify_transport_drain as drain
import verify_transport_reconnect as previous
from http3_mcp_wire import LOCAL, CheckFailed, require
from verify_http3_private_policy import COMPILER, QUIC

now = time.monotonic_ns
# The cancel-client lane requests the same schedule as the TCP relay, with
# event_bytes=0. Receipt limits apply to complete SSE framing, including LF.
FRAMES = tuple(frame.replace(b"x" * drain.PAYLOAD, b"") for frame in drain.FRAMES)
FIRST_BYTES = len(FRAMES[0])
BODY_SIZE = sum(map(len, FRAMES))


async def counts(reader, *keys):
    line = await reader.readline()
    require(1 <= len(line) <= 96, "client marker size")
    row = json.loads(line)
    require(type(row) is dict and row.keys() == set(keys)
            and all(type(v) is int and 0 < v < BODY_SIZE for v in row.values())
            and line == json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n",
            "unexpected client marker")
    return row


@asynccontextmanager
async def client(root, binary, arguments):
    config = json.dumps(arguments, separators=(",", ":")).encode() + b"\n"
    require(len(config) + len(b"cut\nrestore\n") <= 8192, "oversized fixture input")
    process = None
    try:
        with drain.defer_interrupts():
            process = await asyncio.create_subprocess_exec(
                binary, "--h3-reconnect", cwd=root, env={"GOMAXPROCS": "1"}, limit=512,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.stdin.write(config)
        await process.stdin.drain()
        yield process
    finally:
        if process is not None and process.returncode is None:
            with drain.defer_interrupts():
                with suppress(ProcessLookupError):
                    process.kill()
                await asyncio.wait_for(process.communicate(), 2)


async def trial(process, suite, session, child, probe, report, times):
    require(await counts(process.stdout, "first") == {"first": FIRST_BYTES}, "unverified first event")
    times["first"] = now()
    response = await suite.client.get(managed.session_path(session, f"probe/{probe}"), headers=suite.app_headers)
    active = suite.checked(response, 200, "verify active H3 stream").json()
    times["active"] = now()
    report["emitted_before_cut"] = previous.activity(active, times["started"], times["active"])
    require(process.returncode is None, "H3 client exited early")
    report["stage"] = "disconnect"
    times["cut"] = now()
    process.stdin.write(b"cut\n")
    await process.stdin.drain()
    prefix = (await counts(process.stdout, "lost"))["lost"]
    times["lost"] = now()
    previous.activity(active, times["started"], times["lost"])
    require(FIRST_BYTES <= prefix < BODY_SIZE, "unexpected stream prefix")
    report.update(interrupted="incomplete", client_prefix_bytes=prefix)
    report["stage"] = "offline"
    require(await counts(process.stdout, "denied") == {"denied": 1}, "dial not refused")
    times["denied"] = now()
    report["denied_dials"] = 1
    cancelled = await asyncio.wait_for(suite.wait_for_probe(session, probe), 2)
    times["cancelled"] = now()
    report["emitted_before_cancellation"] = previous.terminal(
        cancelled, report["emitted_before_cut"], times["cut"], times["cancelled"])
    report.update(upstream="cancelled", stage="restore")
    times["restored"] = now()
    process.stdin.write(b"restore\n")
    await process.stdin.drain()
    process.stdin.close()
    result = await counts(process.stdout, "connections", "health")
    size = len(json.dumps({"ok": True, "pid": child}, separators=(",", ":")).encode())
    require(result == {"connections": 2, "health": size} and not await process.stdout.read(1)
            and not await process.stderr.read(1) and await process.wait() == 0, "unverified fresh H3 health")
    times["authorized"] = now()
    report.update(fresh_status=200, health_bytes=size, h3_connections=2,
                  reconnect_ns=times["authorized"] - times["restored"])


def correlate(traces, edge, prefix, size):
    # Complete protocol totals guard against replays hidden by the trace ring.
    pairs = drain.diagnostics.edge_pairs(edge)
    selected = {key: pair for key, pair in pairs.items() if pair["protocol"] == "h3"}
    rows = {r["request_id"]: r for r in traces if r["request_id"] in selected}
    require(edge["protocols"] == {"http/1.1": edge["completed"]-2, "h2": 0, "h3": 2, "unknown": 0}
            and len(selected) == len(rows) == 2 and len({p["connection_id"] for p in selected.values()}) == 2
            and all(p["stream_ordinal"] == 1 and p["frontend"]["alpn"] == "h3" for p in selected.values())
            and all(r["route"] == "/api/app-engine/*" and r["ingress"] == "edge" and r["status"] == 200
                    and r["raised"] is False and r["request_bytes"] == 0 for r in rows.values()),
            "ambiguous H3 exchanges")
    joined = {p["outcome"]: rows[key] for key, p in selected.items()}
    require(joined.keys() == {"cancelled", "ok"}
            and joined["ok"]["outcome"] == "terminal_send_returned" and joined["ok"]["response_bytes"] == size
            and joined["cancelled"]["outcome"] in ("peer_lost", "cancelled", "unknown")
            and FIRST_BYTES <= prefix <= joined["cancelled"]["response_bytes"] < BODY_SIZE,
            "unexpected H3 handoff")
    return joined["cancelled"]["outcome"]


async def exercise(root, engine, port, ca, binary, groups, hidden, report, times):
    trust = ssl.create_default_context(cafile=ca)
    async with httpx.AsyncClient(base_url=f"https://{LOCAL}:{port}", verify=trust, trust_env=False, timeout=5) as ctrl:
        suite = managed.ManagedBenchmark(ctrl, port, argparse.Namespace())
        report["approval"] = await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        session, _ = await suite.open_session()
        probe = secrets.token_hex(16)
        hidden.extend([session["session_id"], session["launch_id"], probe])
        child = await suite.child_pid(session)
        groups[:] = drain.owned_groups(root, engine.pid, child, True)
        initial = drain.diagnostics.owned_ledger(root, engine.pid)
        require(initial is not None, "missing managed generation")
        args = {"profile": "edge-h3", "samples": 2, "port": port, "session": session["session_id"],
                "probe": probe, "child": child, "root": await asyncio.to_thread(Path(ca).read_text)}
        report["stage"] = "stream"
        times["started"] = now()
        async with client(root, binary, args) as process:
            await asyncio.wait_for(trial(process, suite, session, child, probe, report, times), 12)
        require(drain.owned_groups(root, engine.pid, child, True) == tuple(groups)
                and drain.diagnostics.owned_ledger(root, engine.pid) == initial, "managed generation changed")
        report.update(stage="lease", same_child=True)
        times["release"] = now()
        release = await suite.release_sessions([session], child)
        require(release["closed_sessions"] == 1 and release["launch_state"] == "stopped"
                and release["child_exited"] is True and release["active_launches"] == 0, "lease cleanup")
        report.update(lease_invalidated=True, child_exited=True)


def run(options, report):
    hidden, times = [], {}
    with tempfile.TemporaryDirectory(prefix="app-engine-h3-reconnect-") as work:
        root = Path(work).resolve()
        port, = drain.diagnostics.deploy.free_ports(1)
        env, ca = drain.environment(root, port, options.edge)
        env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_HTTP3_ADVERTISE="0",
                   APP_ENGINE_PROCESS_ISOLATION="legacy", APP_ENGINE_ASGI_ADAPTER="0")
        managed.seed_fixture(root)
        launcher = root / "apps" / managed.APP / "start.sh"
        command = launcher.read_text()
        require(command.endswith(" server.py\n"), "unexpected fixture launcher")
        launcher.write_text(command.rstrip()+" 2>../../managed.log\n")
        log = root / "fixture.log"
        engine = None
        with log.open("xb") as output:
            try:
                with drain.defer_interrupts():
                    engine = subprocess.Popen([sys.executable, "-B", "-m", "app_engine"], cwd=drain.ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                              start_new_session=True)
                    groups = [engine.pid]
                ports = drain.ready(engine, log, port, True)
                report["stage"] = "approval"
                asyncio.run(asyncio.wait_for(exercise(
                    root, engine, port, ca, options.client, groups, hidden, report, times), 25))
                report["stage"] = "shutdown"
                require(engine.poll() is None, "premature engine exit")
                start = now()
                engine.terminate()
                report["shutdown_ns"] = drain.await_exits(engine, groups, start, True)
                report["stage"] = "audit"
                report["resources"] = cancel.audit(root, engine.pid, groups[1], ports, "edge-h3", hidden, 1)
                records, edge = drain.diagnostics.parse(log, edge=True)
                report["stream_asgi"] = correlate(
                    records["traces"], edge, report["client_prefix_bytes"], report["health_bytes"])
                report.update(h3_exchanges=2, automatic_replays=0)
            except BaseException:
                if engine is not None:
                    with drain.defer_interrupts():
                        drain.emergency_stop(engine, root, groups, report.setdefault("failure_cleanup", {}))
                raise
    times["cleaned"] = now()
    require(not root.exists(), "temporary fixture retained")
    report["stage"] = "timing"
    previous.timing(times, report)
    drain.clean_output(json.dumps(report).encode(), hidden)


def measure(options):
    report = {"schema": "app-engine.h3-reconnect.v1", "test_id": "Q-R03", "gate_id": "R03",
              "scope": "synthetic-legacy-loopback-h3-client-close", "network_lab_credit": False,
              "migration_credit": False, "release": "BLOCKED", "go_default": False,
              "status": "BLOCKED", "stage": "preflight", "clock": "monotonic_ns relative to close command",
              "platform": [platform.system(), platform.machine()], "python": platform.python_version(),
              "tls": ssl.OPENSSL_VERSION, "uvicorn": drain.uvicorn.__version__, "go": COMPILER, "quic_go": QUIC[2]}
    try:
        require(sys.platform in ("darwin", "linux") and os.getuid() != 0, "requires non-root POSIX lab")
        report["inputs"] = cancel.checked_inputs(options)
        report["stage"] = "setup"
        run(options, report)
        report["stage"] = "postflight"
        require(cancel.checked_inputs(options) == report["inputs"], "input drift")
        report.update(stage="complete", status="PASS")
    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError) as error:
        report["status"] = "BLOCKED" if report["stage"] == "preflight" else "FAIL"
        report["error"] = ("interrupted" if not isinstance(error, Exception) else
                           "timeout" if isinstance(error, asyncio.TimeoutError) else
                           "check" if isinstance(error, CheckFailed) else "unexpected")
        logging.error("Q-R03 H3 reconnect %s at %s", report["status"], report["stage"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("client", "edge", "curl"):
        parser.add_argument("--"+key, type=Path, required=True)
    options = parser.parse_args()
    for key in ("client", "edge", "curl"):
        setattr(options, key, getattr(options, key).absolute())
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    if os.name == "posix":
        signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    sys.path.insert(0, str(drain.ROOT))
    report = measure(options)
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
