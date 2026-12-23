"""Run the conventional proxy controls inside the isolated network lab."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import signal
import ssl
import subprocess
import sys
import threading
import time
from contextlib import AsyncExitStack, ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import benchmark_managed_transport as managed
import benchmark_transport as direct
import httpx
from benchmark_http3_mixed import primary
from benchmark_transport_capacity import resources
from transport_benchmark_tls import _make_certificate, _nginx_config

PINNED_ENGINE = "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
INCUMBENT = Path("/opt/app-engine-incumbent")
ROOT = Path("/tmp/http3-proxy-control")
PAYLOAD_BYTES = 1024 * 1024
PORTS = {"nginx_h1": 19443, "caddy_h2": 18443, "caddy_h3": 18443}
PROTOCOLS = {"nginx_h1": "HTTP/1.1", "caddy_h2": "HTTP/2", "caddy_h3": "HTTP/3"}
CURL_FLAGS = {"nginx_h1": "--http1.1", "caddy_h2": "--http2", "caddy_h3": "--http3-only"}


def caddy_config(address: str, port: int, engine_port: int, prefix: Path) -> dict:
    return {
        "admin": {"disabled": True},
        "apps": {
            "http": {"servers": {"benchmark": {
                "listen": [f"{address}:{port}"],
                "protocols": ["h1", "h2", "h3"],
                "allow_0rtt": False,
                "automatic_https": {"disable": True},
                "tls_connection_policies": [{"protocol_min": "tls1.3", "protocol_max": "tls1.3"}],
                "routes": [{"handle": [{
                    "handler": "reverse_proxy",
                    "upstreams": [{"dial": f"127.0.0.1:{engine_port}"}],
                    "transport": {"protocol": "http", "versions": ["1.1"],
                                  "keep_alive": {"max_idle_conns_per_host": 32}},
                }]}],
            }}},
            "tls": {"session_tickets": {"disabled": True}, "certificates": {"load_files": [
                {"certificate": str(prefix / "server.pem"), "key": str(prefix / "server.key")},
            ]}},
        },
    }


@contextmanager
def service(stack: ExitStack, name: str, argv: list[str], *, env: dict | None = None):
    path = ROOT / f"{name}.log"
    stream = stack.enter_context(path.open("wb"))
    process = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
    try:
        yield process, path
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGQUIT if name == "nginx" else signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def serve(address: str) -> None:
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    ROOT.mkdir(mode=0o700)
    try:
        # The engine resolves executable symlinks. Keep the BusyBox applet name explicit on Alpine.
        managed.seed_fixture(ROOT, shell=("/bin/busybox", "sh"))
        static = ROOT / "static"
        direct.seed_fixture(static, PAYLOAD_BYTES)
        (static / "apps" / direct.APP_ID).rename(ROOT / "apps" / direct.APP_ID)
        verify, cert = _make_certificate(ROOT, address)
        (ROOT / "ca.pem").write_text(ssl.DER_cert_to_PEM_cert(verify.get_ca_certs(binary_form=True)[0]))
        env = {
            **direct.engine_environment(ROOT), "APP_ENGINE_TRUST_PROXY": "1",
            "APP_ENGINE_PROCESS_ISOLATION": "legacy",
        }
        with ExitStack() as stack:
            engine, log = stack.enter_context(service(
                stack, "uvicorn", [sys.executable, str(INCUMBENT / "engine.py")], env=env,
            ))
            engine_port, engine_version = direct.wait_for_engine(engine, log)
            caddy = ROOT / "caddy.json"
            caddy.write_text(json.dumps(caddy_config(address, PORTS["caddy_h3"], engine_port, ROOT)))
            nginx = ROOT / "nginx.conf"
            nginx_port = PORTS["nginx_h1"]
            nginx.write_text(_nginx_config(nginx_port, engine_port).replace(
                f"listen 127.0.0.1:{nginx_port}", f"listen {address}:{nginx_port}",
            ))
            edge_env = {**os.environ, "HOME": str(ROOT / "home")}
            proxies = [
                stack.enter_context(service(stack, "caddy", ["caddy", "run", "--config", str(caddy)], env=edge_env)),
                stack.enter_context(service(
                    stack, "nginx", ["nginx", "-p", f"{ROOT}/", "-c", str(nginx), "-e", "stderr"], env=edge_env,
                )),
            ]
            wait_for_proxies(address, proxies)
            ready = ROOT / "ready.tmp"
            ready.write_text(json.dumps({
                "upstream": f"127.0.0.1:{engine_port}", "engine_version": engine_version,
                "engine_commit": (INCUMBENT / "benchmark-revision").read_text().strip(),
                "pids": {"uvicorn": engine.pid, **dict(zip(("caddy", "nginx"), (p.pid for p, _ in proxies), strict=True))},
                "tls": cert, "settings": {"caddy": caddy.read_text(), "nginx": nginx.read_text()},
            }))
            ready.rename(ROOT / "ready.json")
            while not stopping.wait(.2):
                if engine.poll() is not None or any(p.poll() is not None for p, _ in proxies):
                    raise RuntimeError("a benchmark server exited")
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        (ROOT / "launch-error.txt").write_text(str(exc))
        stopping.wait(30)
        raise


def wait_for_proxies(address: str, proxies: list) -> None:
    deadline = time.monotonic() + 10
    probes = []
    while time.monotonic() < deadline:
        for proc, log in proxies:
            if proc.poll() is not None:
                raise RuntimeError(f"{log.name} failed to start: {log.read_text()[-1000:]}")
        probes = [curl_probe(address, port, "--http1.1", timeout=1) for port in set(PORTS.values())]
        if all(verified(probe, "1.1") for probe in probes):
            return
        time.sleep(.05)
    raise RuntimeError(f"TLS proxy readiness timed out: {probes}")


def curl_probe(address: str, port: int, option: str, *, timeout: int = 5, path: str = "/api/engine") -> dict:
    result = subprocess.run([
        "curl", "--disable", "--noproxy", "*", "--cacert", str(ROOT / "ca.pem"),
        "--tlsv1.3", "--tls-max", "1.3", "--header", f"Host: localhost:{port}", option, "--max-time", str(timeout), "--verbose",
        "--output", "/dev/null", "--write-out",
        "%{http_version}\t%{response_code}\t%{num_connects}\t%{time_appconnect}\t%{ssl_verify_result}\t%header{alt-svc}",
        f"https://{address}:{port}{path}",
    ], capture_output=True, check=False, text=True, timeout=timeout + 3)
    protocol, status, connects, secure_seconds, verify, alt_svc = result.stdout.split("\t")
    return {"exit_code": result.returncode, "http_version": protocol, "status": int(status),
            "connections": int(connects), "appconnect_ms": float(secure_seconds) * 1000,
            "ssl_verify_result": int(verify), "alt_svc": alt_svc, "negotiation": [
                line for line in result.stderr.splitlines()
                if line.startswith(("* ALPN:", "* SSL connection", "* using HTTP", "* QUIC"))
            ]}


def verified(probe: dict, version: str) -> bool:
    return (
        probe["exit_code"] == 0 and probe["status"] == 200 and probe["http_version"] == version
        and probe["ssl_verify_result"] == 0 and probe["appconnect_ms"] > 0
    )


def client(address: str, arm: str, connections: int, *, cold: bool = False) -> httpx.AsyncClient:
    from http3_proxy_client import CurlTransport

    return httpx.AsyncClient(
        base_url=f"https://{address}:{PORTS[arm]}", headers={"Host": f"localhost:{PORTS[arm]}"}, trust_env=False,
        transport=CurlTransport(arm.split("_")[1], ROOT / "ca.pem", connections, cold=cold),
    )


async def sample(edge: httpx.AsyncClient, workload: str) -> list:
    path, asset = direct.WORKLOADS[workload]
    headers = {"Accept-Encoding": "identity"}
    if asset:
        headers["Host"] = f"{direct.APP_ID}.localhost:{edge.base_url.port}"
    first_byte = None
    size = 0
    timing = {}
    error = None
    start = time.perf_counter()
    try:
        async with edge.stream("GET", path, headers=headers) as response:
            managed.require(response.status_code == 200, f"unexpected static status {response.status_code}")
            timing = response.extensions["curl_timing"]
            response.raise_for_status()
            async for chunk in response.aiter_raw():
                if first_byte is None:
                    first_byte = direct.elapsed_ms(start)
                size += len(chunk)
        if asset and size != PAYLOAD_BYTES:
            error = "response_size"
        if first_byte is None:
            error = "empty_response"
    except (httpx.HTTPError, managed.BenchmarkError) as exc:
        error = str(exc) if type(exc) is httpx.RequestError else type(exc).__name__
    return [direct.elapsed_ms(start), first_byte, size, timing.get("new_connections"),
            timing.get("connect_ms"), timing.get("secure_ms"), error]


def descriptions(values: list[float]) -> dict:
    result = direct.percentiles(values)
    for name, minimum in (("p95", 200), ("p99", 1000), ("p99_9", 10_000)):
        if len(values) < minimum:
            result[name] = None
    return {"count": len(values), **result}


async def static_trial(address: str, arm: str, cell: dict, samples: int) -> dict:
    work, mode, level = cell["workload"], cell["mode"], cell["concurrency"]

    async def drive(edge: httpx.AsyncClient, worker: int) -> list:
        return [await sample(edge, work) for _ in range(worker, samples, level)]

    async with AsyncExitStack() as scope:
        edges = [await scope.enter_async_context(client(address, arm, 1, cold=mode == "cold"))
                 for _ in range(level)]
        warmups = await asyncio.gather(*(sample(edge, work) for edge in edges)) if mode == "warm" else []
        start = time.perf_counter()
        groups = await asyncio.gather(*(drive(edge, worker) for worker, edge in enumerate(edges)))
        seconds = time.perf_counter() - start
    raw = [row for group in groups for row in group]
    success = [row for row in raw if row[-1] is None]
    new_connections = sum(row[3] or 0 for row in raw)
    valid = (
        len(success) == samples and all(row[3] == int(mode == "cold") for row in raw)
        and all(row[-1] is None and row[3] == 1 for row in warmups)
    )
    return {
        **cell, "warmups": warmups, "samples": raw, "seconds": seconds, "valid": valid,
        "summary": {"successes": len(success), "errors": len(raw) - len(success),
                    "new_connections": new_connections, "rps": len(success) / seconds,
                    "response_bytes_per_second": sum(row[2] for row in success) / seconds,
                    "latency_ms": descriptions([row[0] for row in success]),
                    "first_byte_ms": descriptions([row[1] for row in success]),
                    "fresh_connect_ms": descriptions([row[4] for row in success if row[3]]),
                    "fresh_secure_ms": descriptions([row[5] for row in success if row[3]])},
    }


async def verify_assets(address: str, arm: str) -> None:
    headers = {"Host": f"{direct.APP_ID}.localhost:{PORTS[arm]}", "Accept-Encoding": "identity"}
    async with client(address, arm, 1) as edge:
        for name, content in (
            ("large_json", b'{"data":"' + b"x" * (PAYLOAD_BYTES - 11) + b'"}'),
            ("file_download", b"\xa5" * PAYLOAD_BYTES),
        ):
            response = await edge.get(direct.WORKLOADS[name][0], headers=headers)
            response.raise_for_status()
            managed.require(response.content == content, f"fixture mismatch: {name}")


async def workload(address: str, args: argparse.Namespace, receipt: dict) -> None:
    if args.scenario in {"clean", "smoke"}:
        await verify_assets(address, args.arm)
        receipt["static"] = []
        for repetition in range(args.repetitions):
            for name in direct.WORKLOADS:
                for level in (1, 4, 16):
                    for mode in ("warm", "cold"):
                        cell = {"workload": name, "mode": mode, "concurrency": level, "repetition": repetition + 1}
                        receipt["static"].append(await static_trial(address, args.arm, cell, args.samples))
        managed.require(all(cell["valid"] for cell in receipt["static"]), "a static cell failed")

    fixture_args = argparse.Namespace(repetitions=3, sessions=4, upload_bytes=PAYLOAD_BYTES,
                                      event_count=12, event_interval_ms=25, slow_read_ms=40)
    async with AsyncExitStack() as scope:
        host_limit = 1 if args.arm != "nginx_h1" else 10
        edge = await scope.enter_async_context(client(address, args.arm, host_limit))
        suite = managed.ManagedBenchmark(edge, PORTS[args.arm], fixture_args, version=PROTOCOLS[args.arm])
        if args.scenario in {"clean", "smoke"}:
            managed_receipt = receipt["managed"] = {"trials": []}
            await suite.run(managed_receipt)
            return
        await suite.setup_approval()
        sessions = []
        pid = None
        try:
            for _ in range(fixture_args.sessions):
                session, _ = await suite.open_session()
                sessions.append(session)
            pid = await suite.child_pid(sessions[0])
            pools = [await scope.enter_async_context(client(address, args.arm, 4 if args.arm == "nginx_h1" else 1))
                     for _ in sessions]
            for pool, session in zip(pools, sessions, strict=True):
                await managed.ManagedBenchmark(
                    pool, PORTS[args.arm], fixture_args, version=PROTOCOLS[args.arm],
                ).child_pid(session)
            before = [pool._transport.new_connections for pool in pools]
            cancelled_before = [pool._transport.cancelled for pool in pools]
            active_roles = {**receipt["server"]["pids"], "managed_child": pid, "client": os.getpid()}
            receipt["primary_resources"] = {"before": resources(active_roles)}
            receipt["primary"] = await primary(suite, pools, sessions)
            receipt["primary_resources"]["after"] = resources(active_roles)
            after = [pool._transport.new_connections for pool in pools]
            receipt["primary_connections"] = {"before": before, "after": after,
                                              "cancelled_before": cancelled_before,
                                              "cancelled_after": [pool._transport.cancelled for pool in pools]}
            if args.arm != "nginx_h1":
                managed.require(before == after == [1] * len(pools), "mixed HTTP/2 or HTTP/3 pools reconnected")
        finally:
            receipt["cleanup"] = await suite.release_sessions(sessions, pid)
        managed.require(receipt["primary"]["valid"], "primary mixed workload did not conform")


def server_receipt() -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (ROOT / "launch-error.txt").exists():
            raise RuntimeError((ROOT / "launch-error.txt").read_text()[:1200])
        if (ROOT / "ready.json").exists():
            state = json.loads((ROOT / "ready.json").read_text())
            managed.require(state["engine_commit"] == PINNED_ENGINE, "wrong engine revision")
            return state
        time.sleep(.05)
    raise RuntimeError("benchmark server did not write its readiness receipt")


def run_client(address: str, args: argparse.Namespace) -> int:
    from importlib.metadata import version

    receipt = {"schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
               "scenario": args.scenario, "arm": args.arm,
               "sample_fields": ["latency_ms", "first_byte_ms", "response_bytes", "new_connections",
                                 "connect_ms", "secure_ms", "error"],
               "platform": {"platform": platform.platform(), "python": platform.python_version(),
                            "logical_cpus": os.cpu_count(),
                            "dependencies": {name: version(name) for name in (
                                "fastapi", "starlette", "uvicorn", "httpx", "httpcore", "pycurl",
                            )},
                            "curl": subprocess.check_output(["curl", "-V"], text=True),
                            "caddy": subprocess.check_output(["caddy", "version"], text=True).strip(),
                            "nginx": subprocess.check_output(["nginx", "-V"], stderr=subprocess.STDOUT,
                                                             text=True).splitlines()[:3],
                            "harness_sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                                               for file in Path(__file__).parent.glob("*.py")},
                            "cpu_limit": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                            "memory_limit_bytes": Path("/sys/fs/cgroup/memory.max").read_text().strip()}}
    try:
        receipt["server"] = server_receipt()
        pids = receipt["server"]["pids"]
        receipt["resources"] = {"before": resources({**pids, "client": os.getpid()})}
        port = PORTS[args.arm]
        if args.scenario == "fallback":
            probes = receipt["probes"] = {
                "strict": curl_probe(address, port, "--http3-only", timeout=3),
                "automatic": curl_probe(address, port, "--http3"),
            }
            managed.require(
                probes["strict"]["exit_code"] != 0 and probes["strict"]["status"] == 0
                and verified(probes["automatic"], "2") and probes["automatic"]["alt_svc"].startswith("h3=")
                and any("server accepted h2" in line for line in probes["automatic"]["negotiation"]),
                "UDP-blocked strict/automatic negotiation did not show verified TCP fallback",
            )
        else:
            probe = receipt["probes"] = {"strict": curl_probe(address, port, CURL_FLAGS[args.arm])}
            version_text = {"nginx_h1": "1.1", "caddy_h2": "2", "caddy_h3": "3"}[args.arm]
            managed.require(verified(probe["strict"], version_text), f"failed strict HTTP/{version_text} discovery")
            asyncio.run(workload(address, args, receipt))
        receipt["resources"]["after"] = resources({**pids, "client": os.getpid()})
    except (RuntimeError, OSError, ValueError, AttributeError, subprocess.SubprocessError, httpx.HTTPError) as exc:
        receipt["error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(receipt, separators=(",", ":")))
    return int("error" in receipt)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="role", required=True)
    subparsers.add_parser("server")
    consumer = subparsers.add_parser("client")
    consumer.add_argument("scenario", choices=("clean", "smoke", "primary", "fallback"))
    consumer.add_argument("arm", choices=PORTS)
    consumer.add_argument("--samples", type=int, choices=(16, 120), default=120)
    consumer.add_argument("--repetitions", type=int, choices=(1, 3), default=3)
    args = parser.parse_args()
    # The namespace lab sets these exact addresses and drops privileges before invoking either role.
    address = os.environ.get("AE_LAB_SERVER_IP")
    if address != "192.0.2.2" or os.environ.get("AE_LAB_CLIENT_IP") != "192.0.2.1" or os.geteuid() == 0:
        parser.error("run with an unprivileged user in the isolated App Engine network lab")
    if args.role == "server":
        serve(address)
        return 0
    return run_client(address, args)


if __name__ == "__main__":
    raise SystemExit(main())
