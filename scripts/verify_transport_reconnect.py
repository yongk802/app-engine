"""One Q-R03 adjunct on an owned loopback TCP relay. No network-lab or H3 credit.

Fixed schedule: one approved lease, verified H2 first event, cut both relay
legs, observe client loss, reject one new handshake, observe upstream
cancellation, restore forwarding, authorize one fresh H2 GET on the same
child, then release. The observer uses a separate direct H1 TLS connection.
Do not retry, resume the stream or replay operations.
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
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from itertools import pairwise
from pathlib import Path

import httpx

import benchmark_managed_transport as managed
import verify_transport_drain as drain
from http3_mcp_wire import LOCAL, CheckFailed, config_line, require
from verify_transport_cancel import FRESH, audit

now = time.monotonic_ns
ORDER = ("started", "first", "active", "cut", "lost", "denied", "cancelled", "restored", "authorized",
         "release", "cleaned")
TRAILER = b"\n200 2 0"


def timing(times, report=None):
    require(times.keys() == set(ORDER) and all(type(t) is int and t > 0 for t in times.values())
            and all(times[a] < times[b] for a, b in pairwise(ORDER)), "invalid interruption sequence")
    fresh = times["authorized"] - times["restored"]
    cleanup = times["cleaned"] - times["cut"]
    result = {"offsets_ns": {k: v-times["cut"] for k, v in times.items()},
              "reconnect_ns": fresh, "cleanup_ns": cleanup}
    if report is not None:
        report.update(result)  # retain measured overruns
    require(fresh <= FRESH and cleanup <= drain.CLEANUP, "reconnect or cleanup deadline")
    return result


def activity(probe, started, cut):
    n = probe["event_count"]
    require(probe["state"] == "streaming" and type(n) is int and 0 < n < drain.COUNT
            and type(probe["observed_ns"]) is int and started <= probe["observed_ns"] <= cut
            and cut-started < (drain.COUNT-1)*drain.INTERVAL_MS*1_000_000, "inactive stream")
    return n


def terminal(probe, emitted, cut, observed):
    n = probe["event_count"]
    require(probe["state"] == "cancelled" and type(n) is int and emitted <= n < drain.COUNT
            and type(probe["observed_ns"]) is int and cut <= probe["observed_ns"] <= observed,
            "missing cancellation after cut")
    return n


def interruption(code, trailing):
    # Curl has already delivered the first complete frame. A timeout does
    # not prove the relay interrupted the TLS connection.
    payload = trailing.removesuffix(TRAILER)
    tail = b"".join(drain.FRAMES[1:])
    require(code in (16, 18, 56, 92) and trailing.endswith(TRAILER)
            and len(payload) < len(tail) and tail.startswith(payload), "unexpected interruption")
    return len(drain.FRAMES[0])+len(payload)


def denied(code, data):
    require(code in (35, 55, 56) and data.startswith(b"\n000 ") and len(data) <= 32, "handshake not refused")


def health(code, data, child):
    body = data.removesuffix(TRAILER)
    require(code == 0 and data.endswith(TRAILER) and len(body) <= 128, "unverified fresh response")
    require(body == json.dumps({"ok": True, "pid": child}, separators=(",", ":")).encode(),
            "different managed process")
    return len(body)


def correlate(traces, pairs, size):
    # Only the stream and the restored GET use H2. All approval, probing
    # and lease work goes directly through an HTTP/1.1 observer.
    selected = {k: v for k, v in pairs.items() if v["protocol"] == "h2"}
    rows = {r["request_id"]: r for r in traces if r["request_id"] in selected}
    require(len(rows) == len(selected) == 2 and len({r["connection_id"] for r in selected.values()}) == 2
            and all(r["stream_ordinal"] == 1 and r["frontend"]["alpn"] == "h2" for r in selected.values())
            and all(r["route"] == "/api/app-engine/*" and r["ingress"] == "edge" and r["status"] == 200
                    for r in rows.values()), "ambiguous H2 recovery")
    by_result = {pair["outcome"]: rows[k] for k, pair in selected.items()}
    require(by_result.keys() == {"cancelled", "ok"}
            and by_result["ok"]["response_bytes"] == size and by_result["ok"]["outcome"] == "terminal_send_returned"
            and 0 < by_result["cancelled"]["response_bytes"] < drain.BODY_SIZE
            and by_result["cancelled"]["outcome"] in ("peer_lost", "cancelled", "unknown"),
            "unexpected H2 handoff")
    return by_result["cancelled"]["outcome"]


async def pump(reader, writer):
    loop = asyncio.get_running_loop()
    count = 0
    try:
        while chunk := await loop.sock_recv(reader, 16384):
            count += len(chunk)
            require(count <= 524288, "relay byte limit")
            await loop.sock_sendall(writer, chunk)
    except (ConnectionResetError, BrokenPipeError):
        # Closing either leg terminates the pipe. Both protocol outcomes
        # are independently required before a trial can succeed.
        return


class Link:
    """Three serialized synthetic clients. No remote or caller-selected destination."""

    def __init__(self, listener, port):
        self.listener = listener
        self.port = port
        self.sources = set()
        self.active = None
        self.down = False

    def admit(self, peer, expected):
        require(peer == (LOCAL, expected) and expected not in self.sources and len(self.sources) < 3
                and self.down == (len(self.sources) == 1), "unexpected relay peer or phase")
        self.sources.add(expected)

    def cut(self):
        require(self.active and not self.down and len(self.sources) == 1, "relay not active")
        self.down = True
        for leg in self.active:
            leg.shutdown(socket.SHUT_RDWR)

    def restore(self):
        require(self.active is None and self.down and len(self.sources) == 2, "refusal required")
        self.down = False

    @asynccontextmanager
    async def route(self, source):
        loop = asyncio.get_running_loop()
        peer, address = await asyncio.wait_for(loop.sock_accept(self.listener), 2)
        with peer:
            self.admit(address, source)
            if self.down:
                peer.close()  # deliberate TLS refusal, no edge or application dispatch
                yield
                return
            peer.setblocking(False)
            with socket.socket() as upstream:
                upstream.setblocking(False)
                await loop.sock_connect(upstream, (LOCAL, self.port))
                self.active = peer, upstream
                tasks = [asyncio.create_task(pump(a, b)) for a, b in (self.active, self.active[::-1])]
                try:
                    yield
                finally:
                    self.active = None
                    for task in tasks:
                        task.cancel()
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                    if any(v is not None and not isinstance(v, asyncio.CancelledError) for v in results):
                        raise CheckFailed("relay error")

    @asynccontextmanager
    async def request(self, curl, root, recipe, *, stream=False):
        with socket.socket() as source:
            source.bind((LOCAL, 0))
            local_port = source.getsockname()[1]
        via = self.listener.getsockname()[1]
        recipe += config_line("connect-to", f"{LOCAL}:{self.port}:{LOCAL}:{via}").encode()
        transfer = None
        try:
            with drain.defer_interrupts():
                transfer = await asyncio.create_subprocess_exec(
                    curl, "-q", "--ipv4", "--http2", "--silent", "--noproxy", "*", "--no-buffer", "--max-time", "4",
                    "--local-port", str(local_port), "--max-filesize", str(drain.BODY_SIZE if stream else 128),
                    *(["--include"] if stream else []), "--config", "-", "--write-out",
                    "\n%{response_code} %{http_version} %{ssl_verify_result}",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    cwd=root, env={"HOME": str(root), "PATH": os.environ["PATH"]})
            transfer.stdin.write(recipe)
            transfer.stdin.close()
            async with self.route(local_port):
                yield transfer
        finally:
            if transfer is not None and transfer.returncode is None:
                with drain.defer_interrupts():
                    with suppress(ProcessLookupError):
                        transfer.kill()
                    await asyncio.wait_for(transfer.communicate(), 2)


async def result(transfer):
    data = await transfer.stdout.read(drain.BODY_SIZE+1024)
    # StreamReader.read(n) may return as soon as one byte is available.
    while more := await transfer.stdout.read(8192):
        data += more
        require(len(data) <= drain.BODY_SIZE+1024, "excess curl output")
    return await transfer.wait(), data


async def trial(link, suite, session, child, probe, root, ca, curl, report, times):
    stream = drain.reader_config(link.port, ca, session, probe, "2")
    check = (config_line("url", f"https://{LOCAL}:{link.port}"+managed.session_path(session, "health"))
             + config_line("cacert", ca)
             + "".join(config_line("header", f"{k}: {v}") for k, v in suite.app_headers.items())).encode()
    report["stage"] = "stream"
    times["started"] = now()
    async with link.request(curl, root, stream, stream=True) as transfer:
        times["first"] = await drain.first_frame(transfer.stdout, "2")
        response = await suite.client.get(managed.session_path(session, f"probe/{probe}"), headers=suite.app_headers)
        active = suite.checked(response, 200, "check active SSE").json()
        times["active"] = now()
        report["emitted_before_cut"] = activity(active, times["started"], times["active"])
        require(transfer.returncode is None, "client exited before interruption")
        report["stage"] = "interrupt"
        times["cut"] = now()
        link.cut()
        activity(active, times["started"], now())
        report["stream_exit"], data = await result(transfer)
        report["client_prefix_bytes"] = interruption(report["stream_exit"], data)
        times["lost"] = now()
    report["stage"] = "down"
    async with link.request(curl, root, check) as transfer:
        report["refused_exit"], data = await result(transfer)
        denied(report["refused_exit"], data)
        times["denied"] = now()
    cancelled = await asyncio.wait_for(suite.wait_for_probe(session, probe), 2)
    times["cancelled"] = now()
    report["emitted_before_cancellation"] = terminal(
        cancelled, report["emitted_before_cut"], times["cut"], times["cancelled"])
    report.update(upstream="cancelled", interrupted="incomplete", refused_handshakes=1)
    report["stage"] = "restore"
    # Start just before enabling the very same relay. Include process
    # creation, fresh handshake, response verification and client exit.
    times["restored"] = now()
    link.restore()
    async with link.request(curl, root, check) as transfer:
        report["health_bytes"] = health(*await result(transfer), child)
        times["authorized"] = now()
    require(len(link.sources) == 3 and link.active is None and not link.down, "missing relay traffic")
    report.update(fresh_status=200, clients=3)


async def exercise(root, engine, port, ca, curl, groups, hidden, report, times):
    trust = ssl.create_default_context(cafile=ca)
    async with httpx.AsyncClient(base_url=f"https://{LOCAL}:{port}", verify=trust, trust_env=False, timeout=5) as client:
        suite = managed.ManagedBenchmark(client, port, argparse.Namespace())
        report["approval"] = await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        session, _ = await suite.open_session()
        probe = secrets.token_hex(16)
        hidden.extend([session["session_id"], session["launch_id"], probe])
        child = await suite.child_pid(session)
        groups[:] = drain.owned_groups(root, engine.pid, child, True)
        initial = drain.diagnostics.owned_ledger(root, engine.pid)
        require(initial is not None, "missing initial generation")
        with socket.socket() as listener:
            listener.bind((LOCAL, 0))
            listener.listen(1)
            listener.setblocking(False)
            relay_port = listener.getsockname()[1]
            await trial(Link(listener, port), suite, session, child, probe, root, ca, curl, report, times)
        require(drain.probe_listeners([relay_port], udp=False)[0] == ["refused"], "relay not released")
        require(drain.owned_groups(root, engine.pid, child, True) == tuple(groups)
                and drain.diagnostics.owned_ledger(root, engine.pid) == initial, "managed generation changed")
        report.update(stage="lease", same_child=True, relay_released=True)
        times["release"] = now()
        release = await suite.release_sessions([session], child)
        require(release["closed_sessions"] == 1 and release["launch_state"] == "stopped"
                and release["child_exited"] is True and release["active_launches"] == 0, "lease cleanup")
        report.update(lease_invalidated=True, child_exited=True)


def run(options, report):
    hidden, times = [], {}
    with tempfile.TemporaryDirectory(prefix="app-engine-reconnect-") as work:
        root = Path(work).resolve()
        port, = drain.diagnostics.deploy.free_ports(1)
        env, ca = drain.environment(root, port, options.edge)
        env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_HTTP3_ADVERTISE="0",
                   APP_ENGINE_PROCESS_ISOLATION="legacy", APP_ENGINE_ASGI_ADAPTER="0")
        managed.seed_fixture(root)
        launcher = root/"apps"/managed.APP/"start.sh"
        command = launcher.read_text()
        require(command.endswith(" server.py\n"), "unexpected fixture launcher")
        launcher.write_text(command.rstrip()+" 2>../../managed.log\n")
        log = root/"fixture.log"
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
                    root, engine, port, ca, options.curl, groups, hidden, report, times), timeout=25))
                report["stage"] = "shutdown"
                require(engine.poll() is None, "premature engine exit")
                start = now()
                engine.terminate()
                report["shutdown_ns"] = drain.await_exits(engine, groups, start, True)
                report["stage"] = "audit"
                report["resources"] = audit(root, engine.pid, groups[1], ports, "edge-h2", hidden, 1)
                records, edge = drain.diagnostics.parse(log, edge=True)
                require(edge["protocols"]["h2"] == 2 and edge["protocols"]["h3"] == 0, "unexpected dispatch count")
                report["stream_asgi"] = correlate(
                    records["traces"], drain.diagnostics.edge_pairs(edge), report["health_bytes"])
                report.update(h2_exchanges=2, h2_connections=2, automatic_replays=0)
            except BaseException:
                if engine is not None:
                    with drain.defer_interrupts():
                        drain.emergency_stop(engine, root, groups, report.setdefault("failure_cleanup", {}))
                raise
    times["cleaned"] = now()
    require(not root.exists(), "temporary fixture retained")
    timing(times, report)
    drain.clean_output(json.dumps(report).encode(), hidden)


def measure(options):
    report = {"schema": "app-engine.reconnect.v1", "test_id": "Q-R03", "gate_id": "R03",
              "scope": "synthetic-legacy-loopback-h2-relay", "network_lab_credit": False, "h3": "NOT TESTED",
              "release": "BLOCKED", "go_default": False, "status": "BLOCKED", "stage": "preflight",
              "clock": "monotonic_ns relative to relay cut", "platform": [platform.system(), platform.machine()],
              "python": platform.python_version(), "tls": ssl.OPENSSL_VERSION, "uvicorn": drain.uvicorn.__version__}
    try:
        require(sys.platform in ("darwin", "linux") and os.getuid() != 0, "requires non-root POSIX lab")
        report["inputs"] = drain.inputs(options)
        report["stage"] = "setup"
        run(options, report)
        report["stage"] = "postflight"
        require(drain.inputs(options) == report["inputs"], "input drift")
        report.update(stage="complete", status="PASS")
    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError) as error:
        # Never expose an HTTP exception, credential, PID, local endpoint or raw output.
        report.update(status="BLOCKED" if report["stage"] == "preflight" else "FAIL", error=type(error).__name__)
        logging.error("Q-R03 private relay %s at %s (%s)", report["status"], report["stage"], report["error"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--curl", type=Path, required=True)
    parser.add_argument("--edge", type=Path, required=True)
    options = parser.parse_args()
    options.curl, options.edge = options.curl.absolute(), options.edge.absolute()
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
