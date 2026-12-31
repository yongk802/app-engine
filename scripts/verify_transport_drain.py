"""Frozen Q-R03 active finite-stream drain, on standalone private loopback only."""
from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import httpx
import uvicorn

import benchmark_managed_transport as managed
import verify_transport_diagnostics as diagnostics
from http3_mcp_lab import clean_output, environment
from http3_mcp_wire import LOCAL, PROTOCOLS, CheckFailed, config_line, require
from verify_http3_lab import READY

ROOT = Path(__file__).resolve().parents[1]
SECOND = 1_000_000_000
DRAIN, CLEANUP = 5 * SECOND, 10 * SECOND
COUNT, INTERVAL_MS, PAYLOAD = 24, 40, 8192
PROFILES = {"direct": "1.1", "asgi": "1.1", "edge-h1": "1.1", "edge-h2": "2", "edge-h3": "3"}
ALPN = {"1.1": "http/1.1", "2": "h2", "3": "h3"}
FROZEN = {
    "docs/transport/acceptance-gates.v1.json": "88305bdd44bf1203f89db013ebbea48ad2b1645f54d59d647cca3f9c92c9cf6e",
    "docs/transport/qualification-matrix.v1.json": "c19162fe487ad09afc3a9e2922acdd74b28901e71b7203c22c80ffab3f3e3975",
    "scripts/transport_benchmark_app.py": "c8dc981d148f9bc71cdb4ebf2e893e4761f1b8373cbd83ba2beca72aeb6b0c95",
}
BIND = re.compile(rb"Uvicorn running on http://127\.0\.0\.1:(\d+) ")
FRAMES = tuple(f'data: {{"index": {i}, "payload": "{"x" * PAYLOAD}"}}\n\n'.encode() for i in range(COUNT))
BODY_SIZE = sum(map(len, FRAMES))


def inputs(options):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    require(callable(getattr(tls, "set_groups", None)), "hybrid-capable Python TLS runtime required")
    tls.set_groups("X25519MLKEM768")
    revision = diagnostics.deploy.command("git", "-C", ROOT, "rev-parse", "HEAD")
    require(not diagnostics.deploy.command("git", "-C", ROOT, "status", "--porcelain"),
            "expected a clean measurement checkout")
    require(all(hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest
                for path, digest in FROZEN.items()), "drain inputs changed")
    edge = diagnostics.go_build(options.edge, "app-engine-http3-edge")
    require(revision == edge["revision"], "edge and engine revisions differ")
    version = diagnostics.deploy.command(options.curl, "-q", "--version")
    match = re.match(r"curl ([\d.]+) ", version)
    require(match and "HTTP3" in version and "HTTP2" in version, "expected independent H2 and H3 client")
    return {"source": revision, "edge": edge, "curl": match[1],
            "curl_sha256": hashlib.sha256(options.curl.read_bytes()).hexdigest(), "frozen": FROZEN}


def reader_config(port, ca, session, probe, version):
    require(1024 <= port <= 65535 and diagnostics.ID.fullmatch(session["session_id"])
            and diagnostics.ID.fullmatch(probe) and (ca or version == "1.1"), "invalid private stream")
    origin = f"{'https' if ca else 'http'}://{LOCAL}:{port}"
    path = managed.session_path(session, "events")
    query = f"count={COUNT}&interval_ms={INTERVAL_MS}&event_bytes={PAYLOAD}&probe={probe}"
    recipe = (config_line("url", f"{origin}{path}?{query}")
              + config_line("header", f"Host: {managed.APP}.localhost:{port}")
              + config_line("header", "Accept-Encoding: identity"))
    if ca:
        recipe += config_line("cacert", str(ca))
    return recipe.encode("ascii")


async def first_frame(reader, version):
    header = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
    require(header[0].split()[:2] == [f"HTTP/{version}".encode(), b"200"], "unexpected stream protocol or status")
    types = [line.split(b":", 1)[1].split(b";", 1)[0].strip().lower()
             for line in header if line.lower().startswith(b"content-type:")]
    require(types == [b"text/event-stream"], "unexpected stream media type")
    require(await reader.readexactly(len(FRAMES[0])) == FRAMES[0], "first event integrity")
    return time.monotonic_ns()


def request_shutdown(engine, transfer, observed, started, first):
    count = observed["event_count"]
    stamp = observed["observed_ns"]
    require(observed["state"] == "streaming" and type(count) is int and 1 <= count < COUNT
            and type(stamp) is int and started <= stamp <= time.monotonic_ns()
            and transfer.returncode is None and engine.poll() is None, "stream activity unconfirmed")
    # Even a stale probe or a buffered first frame must not turn a finished run
    # into an active shutdown. The fixture sleeps once between consecutive events.
    earliest_end = started + (COUNT - 1) * INTERVAL_MS * 1_000_000
    trigger = time.monotonic_ns()
    require(started <= first <= trigger < earliest_end, "late shutdown request")
    engine.terminate()
    sent = time.monotonic_ns()
    require(sent < earliest_end, "active signal window missed")
    return trigger, {"sent_ns": sent - trigger, "first_ns": first - trigger,
                     "request_ns": started - trigger, "upstream_ns": stamp - trigger,
                     "emitted_when_probed": count}


async def finish_stream(transfer, version, trigger):
    offsets = []
    for frame in FRAMES[1:]:
        require(await transfer.stdout.readexactly(len(frame)) == frame, "event order or payload changed")
        offsets.append(time.monotonic_ns() - trigger)
    # The metadata follows the final blank line, and only a successful transfer
    # with EOF can count. The curl client never follows redirects or retries.
    trailer = f"200 {version} 0".encode()
    require(await transfer.stdout.readexactly(len(trailer)) == trailer and not await transfer.stdout.read(1)
            and await transfer.wait() == 0, "incomplete or unverified client transfer")
    return {"later_events_ns": offsets, "client_eof_ns": time.monotonic_ns() - trigger,
            "events": COUNT, "bytes": BODY_SIZE, "sha256": hashlib.sha256(b"".join(FRAMES)).hexdigest()}


async def stream(root, engine, curl, suite, session, port, ca, version, hidden, evidence):
    probe = secrets.token_hex(16)
    hidden.append(probe)
    recipe = reader_config(port, ca, session, probe, version)
    started = time.monotonic_ns()
    transfer = await asyncio.create_subprocess_exec(
        curl, "-q", "--noproxy", "*", "--no-buffer", "--silent", "--include", "--max-time", "8",
        "--max-filesize", str(BODY_SIZE + 1), PROTOCOLS[version], "--config", "-", "--write-out",
        "%{response_code} %{http_version} %{ssl_verify_result}", limit=16384,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.environ["PATH"], "HOME": str(root)},
    )
    try:
        transfer.stdin.write(recipe)
        transfer.stdin.close()
        first = await first_frame(transfer.stdout, version)
        response = await suite.client.get(managed.session_path(session, "probe/" + probe), headers=suite.app_headers)
        active = suite.checked(response, 200, "active event probe").json()
        trigger, timeline = request_shutdown(engine, transfer, active, started, first)
        evidence.update(timeline)
        budget = remaining(trigger, DRAIN)
        evidence.update(await asyncio.wait_for(finish_stream(transfer, version, trigger), timeout=budget))
        return trigger
    finally:
        if transfer.returncode is None:
            try:
                transfer.kill()
            except ProcessLookupError:
                pass
            await asyncio.wait_for(transfer.communicate(), timeout=2)


def remaining(trigger, limit):
    left = limit - (time.monotonic_ns() - trigger)
    require(left > 0, "drain deadline exceeded")
    return left / SECOND


def bounded_log(path, hidden):
    with path.open("rb") as log:
        content = log.read(262144)
    clean_output(content, hidden)
    return content


def uvicorn_exit(log, pid):
    markers = [f"Started server process [{pid}]".encode(), b"Application startup complete.",
               b"Application shutdown complete.", f"Finished server process [{pid}]".encode()]
    require(all(log.count(item) == 1 for item in markers)
            and sorted(markers, key=log.index) == markers and b"ERROR:" not in log,
            "missing orderly Uvicorn shutdown")


def ready(engine, log, port, edge):
    until = time.monotonic_ns() + 15 * SECOND
    while time.monotonic_ns() < until and engine.poll() is None:
        data = bounded_log(log, [])
        if edge:
            match = READY.search(data.decode("utf-8", "replace"))
            if match:
                require(int(match[1]) == port, "wrong edge listener")
                return [port, int(match[2])]
        elif BIND.findall(data) == [str(port).encode()]:
            return [port]
        time.sleep(0.02)
    raise CheckFailed("standalone listener startup failed")


def owned_groups(root, owner, child, edge):
    from app_engine.lifecycle import _process_started

    owned = diagnostics.owned_ledger(root, owner)
    require(owned is not None, "missing managed process ledger")
    ledger = json.loads(owned[1])
    require(set(ledger["groups"]) == {str(child)} and child != owner, "unexpected managed process")
    leader, app = _process_started(owner), _process_started(child)
    require(leader and app and ledger == {"engine": {"pid": owner, "started": leader}, "groups": {str(child): app}}
            and os.getpgid(child) == child and os.getpgid(owner) == owner, "unverified managed ownership")
    children = subprocess.check_output(["pgrep", "-P", str(owner)], timeout=2, stderr=subprocess.DEVNULL,
                                       env={"PATH": "/bin:/usr/bin", "LC_ALL": "C"})
    ids = set(map(int, children.split()))
    require(child in ids and len(ids) == 1 + int(edge), "unexpected supervised children")
    ids.remove(child)
    if edge:
        require(os.getpgid(ids.pop()) == owner, "edge outside engine group")
    return owner, child


def gone(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    return False


def await_exits(engine, groups, trigger, edge):
    while engine.poll() is None or not all(map(gone, groups)):
        time.sleep(min(remaining(trigger, DRAIN), 0.01))
    elapsed = time.monotonic_ns() - trigger
    require(0 <= elapsed <= DRAIN, "process exit deadline exceeded")
    # Uvicorn restores and re-raises SIGTERM after lifespan shutdown. The Go
    # supervisor handles the signal itself. Both must also prove completed shutdown.
    require(engine.returncode in ((0,) if edge else (0, -signal.SIGTERM)), "abnormal engine exit")
    return elapsed


def probe_listeners(ports, *, udp=True, timeout=0.25):
    """Check every owned listener independently, even when the first check fails."""
    tcp = []
    for port in ports:
        try:
            # TIME_WAIT can block a new bind after a listener has closed.
            # Only an explicit refusal proves this TCP check.
            with socket.socket() as check:
                check.settimeout(timeout)
                result = check.connect_ex((LOCAL, port))
            tcp.append({errno.ECONNREFUSED: "refused", 0: "listening"}.get(result, "error"))
        except OSError:
            tcp.append("error")
    if not udp:
        return tcp, None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((LOCAL, ports[0]))
    except OSError:
        return tcp, "error"
    return tcp, "rebound"


def released(root, owner, ports, edge):
    require(diagnostics.owned_ledger(root, owner) is None, "managed ledger did not drain")
    require(len(set(ports)) == len(ports) == 2 + int(edge) and all(1024 <= p <= 65535 for p in ports),
            "incomplete listener inventory")
    tcp, udp = probe_listeners(ports, udp=edge, timeout=0.2)
    require(tcp == ["refused"] * len(ports), "TCP release unconfirmed")
    require(not edge or udp == "rebound", "UDP release unconfirmed")
    return {"tcp_refused": len(ports), "udp_rebound": int(edge), "ledger_entries": 0, "live_process_groups": 0}


def audit(engine, edge, resources, profile):
    role = profile.split("-")[0]
    traces = engine["traces"]
    require(engine["cleanup"] == {"recovery_attempts": 0, "incomplete_launches": 0}
            and engine["reports"]["active"] == engine["reports"]["failures"] == engine["reports"]["reaped"] == 0
            and engine["reports"]["completed"] == len(traces)
            and engine["by_ingress"] == {role: len(traces)}, "incomplete engine drain")
    launches = [item for item in engine["executions"] if item["event"] in ("ready", "failed", "stopping", "stopped")]
    require([r["event"] for r in launches] == ["ready", "stopping", "stopped"]
            and len({r["execution"] for r in launches}) == 1 and diagnostics.ID.fullmatch(launches[0]["execution"]),
            "unpaired managed child lifecycle")
    streams = [row for row in traces if row["route"] == "/api/app-engine/*" and row["response_bytes"] == BODY_SIZE]
    require(len(streams) == 1 and streams[0]["ingress"] == role and streams[0]["status"] == 200
            and streams[0]["outcome"] == "terminal_send_returned" and streams[0]["raised"] is False,
            "missing or ambiguous complete ASGI stream")
    result = {"ingress": role, "exchanges": len(traces), "stream_status": 200,
              "runtime_active": 0, "launch": "stopped", "recovery_attempts": 0,
              "processes_exited": ["engine", "managed_child"]}
    if role != "edge":
        require(edge is None and not resources, "unexpected edge")
        return result
    pairs = diagnostics.edge_pairs(edge)
    pair = pairs.get(streams[0]["request_id"])
    protocol = ALPN[PROFILES[profile]]
    require(pair and pair["protocol"] == pair["frontend"]["alpn"] == protocol and pair["outcome"] == "ok"
            and edge["completed"] == len(pairs) and len(resources) == 1, "edge stream association")
    counters = resources[0]
    for name in ("connections", "exchanges"):
        require(counters[name] == edge["pressure"][name] and counters[name]["active"] == 0
                and counters[name]["refused"] == 0 and counters[name]["peak"] > 0, "edge did not drain")
    require(counters["response_buffers_allocated"] == counters["response_buffers_idle"] > 0,
            "outstanding edge response buffers")
    result["processes_exited"].append("edge")
    for label, hop in (("frontend", "frontend"), ("private", "backhaul")):
        for key in ("alpn", "version", "group", "cipher", "resumed"):
            result[f"{label}_{key}"] = pair[hop][key]
    result.update(edge_active=0, busy_response_buffers=0, edge_exchanges=len(pairs))
    return result


def inspect_exit(root, owner, child, ports, profile, hidden):
    log = root / "fixture.log"
    data = bounded_log(log, hidden)
    app_log = bounded_log(root / "managed.log", hidden)
    uvicorn_exit(data, owner)
    uvicorn_exit(app_log, child)
    app_port, = BIND.findall(app_log)
    edge = profile.startswith("edge-")
    engine, report = diagnostics.parse(log, edge=edge)
    prefix = b"app-engine edge resources "
    resources = [json.loads(row.removeprefix(prefix)) for row in data.splitlines() if row.startswith(prefix)]
    signals = audit(engine, report, resources, profile)
    signals.update(released(root, owner, [*ports, int(app_port)], edge))
    return signals


async def exercise(root, engine, port, ca, curl, profile, hidden, evidence, groups):
    origin = f"{'https' if ca else 'http'}://{LOCAL}:{port}"
    trust = ssl.create_default_context(cafile=ca) if ca else True
    async with httpx.AsyncClient(base_url=origin, verify=trust, trust_env=False, timeout=10) as client:
        suite = managed.ManagedBenchmark(client, port, argparse.Namespace())
        evidence["approval"] = await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        session, _ = await suite.open_session()
        hidden.extend([session["session_id"], session["launch_id"]])
        child = await suite.child_pid(session)
        groups[:] = owned_groups(root, engine.pid, child, bool(ca))
        # Hold the lease throughout. Releasing it would exercise idle expiry
        # instead of the engine's application lifespan shutdown.
        trigger = await stream(root, engine, curl, suite, session, port, ca, PROFILES[profile], hidden, evidence)
    return trigger


@contextmanager
def defer_interrupts():
    """Finish acquiring or retiring an owned process before handling a signal."""
    previous = {}
    pending = None

    def defer(signum, _frame):
        nonlocal pending
        pending = signum

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, defer)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if pending is not None:
        if pending == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + pending)


def reap_owner(engine):
    if engine.poll() is not None:
        return
    try:
        with suppress(ProcessLookupError):
            engine.terminate()
    finally:
        try:
            engine.wait(timeout=4)
        except subprocess.TimeoutExpired:
            try:
                # This Popen is the sole waiter. An unreaped session leader
                # still reserves its PID. Never kill a group after reaping it.
                with suppress(ProcessLookupError):
                    if engine.poll() is None and os.getpgid(engine.pid) == engine.pid:
                        os.killpg(engine.pid, signal.SIGKILL)
            finally:
                engine.wait(timeout=2)


def join_groups(engine, groups):
    # The Go edge can still be draining after an unexpected owner exit.
    # Probe only, even when a group number may have been recycled.
    deadline = time.monotonic_ns() + 4 * SECOND
    while engine.poll() is None or not all(map(gone, groups)):
        if time.monotonic_ns() >= deadline:
            return False
        time.sleep(0.02)
    return True


def emergency_stop(engine, root, groups, receipt):
    receipt.update(owner_reaped=False, groups_gone=False, ledger_preserved=False)
    owned = None
    try:
        reap_owner(engine)
    finally:
        try:
            owned = diagnostics.owned_ledger(root, engine.pid)
            receipt["owner_reaped"] = engine.poll() is not None
            if receipt["owner_reaped"] and owned:
                # Recovery revalidates recorded start times. A response PID
                # alone never authorizes a signal to a managed process.
                receipt["recovery_attempted"] = True
                asyncio.run(asyncio.wait_for(diagnostics.recover_fixture(root, engine.pid), timeout=8))
        finally:
            try:
                receipt["groups_gone"] = join_groups(engine, groups)
                receipt["owner_reaped"] = engine.poll() is not None
            finally:
                remaining = diagnostics.owned_ledger(root, engine.pid)
                if remaining or (owned and not receipt["groups_gone"]):
                    path, content = remaining or owned
                    hold = Path(tempfile.mkdtemp(prefix="app-engine-incomplete-"))
                    with (hold / path.name).open("xb") as sink:
                        sink.write(content)
                    receipt["ledger_preserved"] = True
    require(receipt["groups_gone"] and not receipt["ledger_preserved"], "failure cleanup unconfirmed")


def check_times(evidence):
    require(len(evidence["later_events_ns"]) == COUNT - 1
            and 0 <= evidence["sent_ns"] <= evidence["later_events_ns"][0]
            and evidence["later_events_ns"] == sorted(evidence["later_events_ns"])
            and evidence["later_events_ns"][-1] <= evidence["client_eof_ns"] <= evidence["drain_ns"] <= DRAIN
            and evidence["drain_ns"] <= evidence["cleanup_ns"] <= CLEANUP, "resource cleanup deadline")


def run_profile(profile, options, evidence, *, delivery=None):
    edge = profile.startswith("edge-")
    hidden = []
    with tempfile.TemporaryDirectory(prefix="app-engine-drain-") as work:
        root = Path(work).resolve()
        port, = diagnostics.deploy.free_ports(1)
        env, ca = environment(root, port, options.edge if edge else None)
        env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_PROCESS_ISOLATION="legacy",
                   APP_ENGINE_ASGI_ADAPTER=str(int(profile == "asgi")))
        if delivery is not None:
            delivery.configure(profile, env)
        managed.seed_fixture(root)
        # Redirect only this synthetic fixture's stderr before approving it.
        # The original server.py and its shutdown handlers are unchanged.
        launcher = root / "apps" / managed.APP / "start.sh"
        script = launcher.read_text()
        require(script.endswith(" server.py\n"), "unknown managed fixture launcher")
        launcher.write_text(script.rstrip() + " 2>../../managed.log\n")
        log = root / "fixture.log"
        with log.open("xb") as output:
            engine = None
            try:
                with defer_interrupts():
                    engine = subprocess.Popen([sys.executable, "-B", "-m", "app_engine"], cwd=ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                              start_new_session=True)
                    groups = [engine.pid]
                ports = ready(engine, log, port, edge)
                trigger = asyncio.run(asyncio.wait_for(
                    exercise(root, engine, port, ca, options.curl, profile, hidden, evidence, groups), timeout=30))
                evidence["drain_ns"] = await_exits(engine, groups, trigger, edge)
                evidence["engine_exit"] = engine.returncode
                evidence["resources"] = inspect_exit(root, engine.pid, groups[1], ports, profile, hidden)
                if delivery is not None:
                    evidence["delivery"] = delivery.inspect(log)
            except BaseException:
                if engine is not None:
                    cleanup = evidence["failure_cleanup"] = {}
                    try:
                        with defer_interrupts():
                            emergency_stop(engine, root, groups, cleanup)
                    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError) as error:
                        cleanup["error"] = type(error).__name__
                        logging.error("Q-R03 failure cleanup (%s)", cleanup["error"])
                raise
    evidence["cleanup_ns"] = time.monotonic_ns() - trigger
    require(not root.exists(), "temporary fixture retained")
    check_times(evidence)
    clean_output(json.dumps(evidence).encode(), hidden)


def measure(options):
    report = {"schema": "app-engine.active-drain.v1", "run_id": secrets.token_hex(16),
              "test_id": "Q-R03", "gate_id": "R03", "scope": "active finite-stream loopback subcase only",
              "go_enabled_by_default": False, "platform": [platform.system(), platform.machine()],
              "python": platform.python_version(), "uvicorn": uvicorn.__version__, "tls": ssl.OPENSSL_VERSION,
              "fixture": {"events": COUNT, "interval_ms": INTERVAL_MS, "payload_bytes": PAYLOAD,
                          "launches": 1, "signal": "SIGTERM", "drain_limit_ns": DRAIN,
                          "cleanup_limit_ns": CLEANUP, "clock": "monotonic_ns relative to shutdown"},
              "profiles": {k: {"status": "NOT TESTED", "http": v} for k, v in PROFILES.items()}}
    current = None
    try:
        require(sys.platform in ("darwin", "linux"), "requires POSIX managed process groups")
        report["inputs"] = inputs(options)
        for profile, current in report["profiles"].items():
            current["evidence"] = {}
            run_profile(profile, options, current["evidence"])
            current.update(status="PASS", reason="verified active delivery, exit and cleanup")
            current = None
        require(inputs(options) == report["inputs"], "drain inputs changed during trial")
        report["status"] = "PASS"
    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # Never print exception text from HTTP clients, logs or subprocesses.
        reason = str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__
        if isinstance(exc, (SystemExit, KeyboardInterrupt, asyncio.CancelledError)):
            reason = "interrupted"
        report.update(status="FAIL" if current is not None else "BLOCKED", reason=reason)
        logging.error("Q-R03 active drain %s (%s)", report["status"], type(exc).__name__)
        if current is not None:
            current.update(status="FAIL", reason=reason)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    options = parser.parse_args()
    options.curl = Path(shutil.which(str(options.curl)) or options.curl).absolute()
    options.edge = options.edge.absolute()
    os.umask(0o077)
    if os.name == "posix":
        signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    os.environ.pop("SSLKEYLOGFILE", None)
    sys.path.insert(0, str(ROOT))
    report = measure(options)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
