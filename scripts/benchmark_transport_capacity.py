#!/usr/bin/env python3
"""Qualify the incumbent App Engine HTTP/1.1 and HTTPS-over-TCP baselines."""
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
import tempfile
import time
from contextlib import AsyncExitStack, nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import benchmark_managed_transport as managed
import benchmark_transport as plain
import httpx
from transport_benchmark_tls import tls_edge

STREAM_EVENTS = 24
STREAM_INTERVAL_MS = 40
STREAM_EVENT_BYTES = 8192
SAMPLE_PAUSE_SECONDS = 0.10


@dataclass(frozen=True)
class Frontend:
    base_url: str
    port: int
    verify: bool | ssl.SSLContext = True
    pid: int | None = None


def ps_cpu_seconds(value: str) -> float:
    days, separator, clock = value.partition("-")
    seconds = int(days) * 86400 if separator else 0
    for position, unit in enumerate(reversed((clock if separator else value).split(":"))):
        seconds += float(unit) * 60**position
    return seconds


def linux_process_resources(stat: str, *, ticks_per_second: int, page_size: int) -> tuple[int, float]:
    # The executable name can contain spaces or closing parentheses.
    fields = stat.rsplit(")", 1)[1].split()
    return int(fields[21]) * page_size // 1024, (int(fields[11]) + int(fields[12])) / ticks_per_second


def processes_resources(pids: dict[str, int]) -> dict[int, tuple[int, float]]:
    if sys.platform == "linux":
        ticks, page_size = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")
        return {
            pid: linux_process_resources(Path(f"/proc/{pid}/stat").read_text(), ticks_per_second=ticks, page_size=page_size)
            for pid in pids.values()
        }
    payload = subprocess.check_output(
        ["ps", "-p", ",".join(map(str, pids.values())), "-o", "pid=,rss=,time="],
        text=True, timeout=5,
    )
    processes = {}
    for line in payload.splitlines():
        pid, rss, cpu = line.split()
        processes[int(pid)] = (int(rss), ps_cpu_seconds(cpu))
    return processes


def resources(pids: dict[str, int]) -> dict:
    processes = processes_resources(pids)
    managed.require(set(pids.values()) <= processes.keys(), "resource sample missed an expected process")
    return {
        "rss_kib": {role: processes[pid][0] for role, pid in pids.items()},
        "cpu_seconds": {role: processes[pid][1] for role, pid in pids.items()},
    }


def resource_delta(after: dict, before: dict, divisor: float = 1) -> dict:
    return {role: (after[role] - prior) / divisor for role, prior in before.items()}


def client(frontend: Frontend, warm: bool = True, concurrency: int = 1) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=frontend.base_url, verify=frontend.verify, trust_env=False,
        timeout=plain.TIMEOUT, http2=False,
        limits=httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency if warm else 0),
    )


async def clients_for(stack: AsyncExitStack, frontend: Frontend, level: int, warm: bool = True) -> list:
    return [await stack.enter_async_context(client(frontend, warm)) for _ in range(level)]


async def measure_get(
    connection: httpx.AsyncClient, frontend: Frontend, workload: str, payload_bytes: int,
) -> dict:
    path, asset = plain.WORKLOADS[workload]
    headers = {"Accept-Encoding": "identity"}
    if asset:
        headers["Host"] = f"{plain.APP_ID}.localhost:{frontend.port}"
    connect_time = {}
    connected_ms = {}
    start = time.perf_counter()
    first_byte = status = http_version = error = None
    tls_version = alpn = cipher = reused = None
    size = 0

    async def trace(event: str, _info: dict) -> None:
        for operation in ("connect_tcp", "start_tls"):
            if event == f"connection.{operation}.started":
                connect_time[operation] = time.perf_counter()
            elif event == f"connection.{operation}.complete" and operation in connect_time:
                connected_ms[operation] = plain.elapsed_ms(connect_time[operation])

    try:
        async with connection.stream("GET", path, headers=headers, extensions={"trace": trace}) as response:
            status, http_version = response.status_code, response.http_version
            network = response.extensions.get("network_stream")
            tls = network.get_extra_info("ssl_object") if network is not None else None
            if tls is not None:
                tls_version, alpn = tls.version(), tls.selected_alpn_protocol()
                cipher, reused = tls.cipher()[0], tls.session_reused
            async for chunk in response.aiter_raw():
                if first_byte is None:
                    first_byte = plain.elapsed_ms(start)
                size += len(chunk)
        if status != 200 or http_version != "HTTP/1.1":
            error = "unexpected_http_status_or_protocol"
        elif frontend.pid is not None and (tls_version != "TLSv1.3" or alpn != "http/1.1"):
            error = "unexpected_tls_protocol_or_alpn"
        elif frontend.pid is None and tls_version is not None:
            error = "unexpected_tls_on_plaintext"
        elif not size or (asset and size != payload_bytes):
            error = "unexpected_body_size"
    except httpx.RequestError as exc:
        error = type(exc).__name__

    return {
        "status": status, "http_version": http_version, "response_bytes": size,
        "first_byte_ms": first_byte, "latency_ms": plain.elapsed_ms(start),
        "tcp_connect_ms": connected_ms.get("connect_tcp"),
        "tls_handshake_ms": connected_ms.get("start_tls"),
        "tls_version": tls_version, "alpn": alpn, "tls_cipher": cipher, "tls_session_reused": reused,
        "error": error,
    }


async def static_trial(frontend: Frontend, pids: dict, args: argparse.Namespace, level: int,
                       workload: str, connection_mode: str, repetition: int) -> dict:
    warm = connection_mode == "warm"

    async def drive(connection: httpx.AsyncClient, worker: int) -> list[dict]:
        return [
            await measure_get(connection, frontend, workload, args.payload_bytes)
            for _ in range(worker, args.requests, level)
        ]

    async with AsyncExitStack() as stack:
        clients = await clients_for(stack, frontend, level, warm)
        warmups = await asyncio.gather(*(
            measure_get(connection, frontend, workload, args.payload_bytes) for connection in clients
        )) if warm else []
        before = resources(pids)
        start = time.perf_counter()
        groups = await asyncio.gather(*(drive(connection, worker) for worker, connection in enumerate(clients)))
        seconds = time.perf_counter() - start
        after = resources(pids)

    samples = [sample for group in groups for sample in group]
    summary = plain.summarize(samples, seconds)
    handshakes = [sample for sample in samples if sample["tls_handshake_ms"] is not None]
    summary["tls_handshake_ms"] = plain.percentiles([sample["tls_handshake_ms"] for sample in handshakes])
    summary["tls_full_handshakes"] = sum(sample["tls_session_reused"] is False for sample in handshakes)
    expected_connects = 0 if warm else args.requests
    expected_handshakes = expected_connects if frontend.pid is not None else 0
    cpu = resource_delta(after["cpu_seconds"], before["cpu_seconds"])
    return {
        "workload": workload, "level": level, "connection_mode": connection_mode,
        "repetition": repetition, "seconds": seconds, "samples": samples, "summary": summary,
        "warmup_errors": [sample for sample in warmups if sample["error"]],
        "connection_mode_verified": (
            summary["successful_tcp_connects"] == expected_connects
            and len(handshakes) == summary["tls_full_handshakes"] == expected_handshakes
        ),
        "rss_kib": {"before": before["rss_kib"], "after": after["rss_kib"]},
        "cpu_seconds": cpu,
        "cpu_percent_of_one_core": {role: seconds_used / seconds * 100 for role, seconds_used in cpu.items()},
    }


async def connections(frontend: Frontend, pids: dict, args: argparse.Namespace, level: int) -> dict:
    idle = resources(pids)["rss_kib"]
    async with AsyncExitStack() as stack:
        clients = await clients_for(stack, frontend, level)
        opened = await asyncio.gather(*(
            measure_get(connection, frontend, "small_json", args.payload_bytes) for connection in clients
        ))
        await asyncio.sleep(SAMPLE_PAUSE_SECONDS)
        connected = resources(pids)["rss_kib"]
        reused = await asyncio.gather(*(
            measure_get(connection, frontend, "small_json", args.payload_bytes) for connection in clients
        ))
        managed.require(all(not sample["error"] and sample["tcp_connect_ms"] is not None for sample in opened)
                        and all(not sample["error"] and sample["tcp_connect_ms"] is None for sample in reused),
                        "connection resource cohort did not hold verified live connections")
    await asyncio.sleep(SAMPLE_PAUSE_SECONDS)
    released = resources(pids)["rss_kib"]
    return {
        "level": level, "live_connections": level,
        "rss_kib": {"idle": idle, "connected": connected, "after_release": released},
        "rss_kib_per_connection": resource_delta(connected, idle, level),
        "connection_open_ms": [sample["tcp_connect_ms"] for sample in opened],
        "tls_handshake_ms": [sample["tls_handshake_ms"] for sample in opened],
    }


async def static_profile(frontend: Frontend, pids: dict, args: argparse.Namespace, report: dict,
                         *, retain_failures: bool = False) -> None:
    report.update(trials=[], connection_resources=[])
    for repetition in range(1, args.repetitions + 1):
        for level in args.levels:
            modes = ("warm", "cold") if repetition % 2 else ("cold", "warm")
            for workload in plain.WORKLOADS:
                for mode in modes:
                    result = await static_trial(frontend, pids, args, level, workload, mode, repetition)
                    report["trials"].append(result)
                    if not retain_failures:
                        managed.require(
                            not result["summary"]["errors"] and not result["warmup_errors"]
                            and result["connection_mode_verified"],
                            f"static trial failed for {workload}, {mode}, concurrency {level}",
                        )
    for repetition in range(1, args.repetitions + 1):
        for level in args.levels:
            result = await connections(frontend, pids, args, level)
            report["connection_resources"].append({"repetition": repetition, **result})


async def verify_static_fixture(frontend: Frontend, root: Path) -> dict:
    receipts = {}
    async with client(frontend) as connection:
        for workload, (path, asset) in plain.WORKLOADS.items():
            headers = {"Accept-Encoding": "identity"}
            if asset:
                headers["Host"] = f"{plain.APP_ID}.localhost:{frontend.port}"
            response = await connection.get(path, headers=headers)
            response.raise_for_status()
            managed.require(response.http_version == "HTTP/1.1", "static preflight did not use HTTP/1.1")
            if asset:
                expected = root / "apps" / plain.APP_ID / path.rsplit("/", 1)[-1]
                managed.require(response.content == expected.read_bytes(), "static preflight fixture content changed")
            else:
                managed.require(response.json().get("name") == "app-engine", "unexpected engine identity")
            receipts[workload] = {"bytes": len(response.content), "sha256": hashlib.sha256(response.content).hexdigest()}
    return receipts


async def probe_state(suite: managed.ManagedBenchmark, session: dict, probe: str) -> str:
    response = await suite.client.get(managed.session_path(session, f"probe/{probe}"), headers=suite.app_headers)
    return managed.checked(response, 200, "observe managed resource stream").json()["state"]


async def active_streams(frontend: Frontend, suite: managed.ManagedBenchmark, session: dict,
                         pids: dict, level: int, repetition: int) -> dict:
    async with AsyncExitStack() as stack:
        clients = await clients_for(stack, frontend, level)
        path = managed.session_path(session, "short")
        warmed_responses = await asyncio.gather(*(
            connection.get(path, headers=suite.app_headers) for connection in clients
        ))
        for response in warmed_responses:
            managed.checked(response, 200, "warm managed resource connection")
        await asyncio.sleep(SAMPLE_PAUSE_SECONDS)
        idle = resources(pids)
        start = time.perf_counter()
        stream_path = managed.session_path(session, "events")
        probes = [f"resources-{repetition}-{level}-{index}" for index in range(level)]

        async def open_stream(connection: httpx.AsyncClient, probe: str):
            response = await stack.enter_async_context(connection.stream(
                "GET", stream_path, headers=suite.app_headers,
                params={"count": STREAM_EVENTS, "interval_ms": STREAM_INTERVAL_MS,
                        "event_bytes": STREAM_EVENT_BYTES, "probe": probe},
            ))
            managed.checked(response, 200, "open stream resource sample")
            lines = response.aiter_lines()
            line = await anext(lines)
            managed.require(line.startswith("data: "), "resource stream started without an SSE event")
            return lines, json.loads(line[6:])

        streams = await managed.finish_cohort(*(
            open_stream(connection, probe) for connection, probe in zip(clients, probes)
        ))
        active = resources(pids)
        active_states = await managed.finish_cohort(*(probe_state(suite, session, name) for name in probes))
        managed.require(all(state == "streaming" for state in active_states), "RSS sampled outside active streams")

        async def consume(lines, first: dict) -> int:
            managed.require(first["index"] == 0 and len(first["payload"]) == STREAM_EVENT_BYTES,
                            "managed resource stream had an unexpected first payload")
            count = 1
            async for line in lines:
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    managed.require(event["index"] == count and len(event["payload"]) == STREAM_EVENT_BYTES,
                                    "managed resource stream had an unexpected payload or sequence")
                    count += 1
            managed.require(count == STREAM_EVENTS, "managed resource stream ended early")
            return count * STREAM_EVENT_BYTES

        sizes = await managed.finish_cohort(*(consume(lines, first) for lines, first in streams))
        seconds = time.perf_counter() - start
        completed = await managed.finish_cohort(*(probe_state(suite, session, name) for name in probes))
        managed.require(all(state == "completed" for state in completed), "a resource stream was not completed")
        after = resources(pids)

    return {
        "level": level, "repetition": repetition, "observed_active_streams": len(active_states), "observed_completions": len(completed),
        "rss_kib": {"warm_idle": idle["rss_kib"], "active": active["rss_kib"], "completed": after["rss_kib"]},
        "rss_kib_per_stream": resource_delta(active["rss_kib"], idle["rss_kib"], level),
        "cpu_seconds": resource_delta(after["cpu_seconds"], idle["cpu_seconds"]),
        "stream_payload_bytes": sum(sizes), "stream_seconds": seconds,
        "stream_payload_bytes_per_second": sum(sizes) / seconds,
    }


def exited(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def drain(suite: managed.ManagedBenchmark, session: dict, process: subprocess.Popen, pid: int) -> dict:
    ready = asyncio.Event()
    reader = asyncio.create_task(suite.stream(session, 12, 35, ready=ready))
    try:
        await asyncio.wait_for(ready.wait(), timeout=plain.TIMEOUT)
        managed.require(not reader.done(), "stream completed before drain began")
        start = time.perf_counter()
        process.terminate()
        outcome = await asyncio.wait_for(reader, timeout=plain.TIMEOUT)
        await asyncio.to_thread(process.wait, plain.TIMEOUT)
    finally:
        if not reader.done():
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
    managed.require(exited(pid), "managed child did not exit after Uvicorn drain")
    return {"events_received": outcome["event_count"], "child_exited": True,
            "signal_to_exit_ms": plain.elapsed_ms(start), "engine_exit_status": process.returncode}


async def managed_profile(frontend: Frontend, pids: dict, args: argparse.Namespace, report: dict,
                          process: subprocess.Popen) -> None:
    workload_args = argparse.Namespace(
        repetitions=args.repetitions, sessions=4, upload_bytes=args.payload_bytes,
        event_count=12, event_interval_ms=25, slow_read_ms=40,
    )
    async with client(frontend, concurrency=34) as connection:
        suite = managed.ManagedBenchmark(connection, frontend.port, workload_args)
        report["workloads"] = {"trials": []}
        await suite.run(report["workloads"])
        session, _ = await suite.open_session()
        pid = await suite.child_pid(session)
        pids = {**pids, "managed_child": pid}
        report["active_stream_resources"] = []
        for repetition in range(1, args.repetitions + 1):
            for level in args.levels:
                result = await active_streams(frontend, suite, session, pids, level, repetition)
                report["active_stream_resources"].append(result)

        # Interrupt one client, then start a fresh connection while keeping its gateway session.
        report["interruption"] = await suite.cancellation(session, 100, pid)
        start = time.perf_counter()
        async with client(frontend) as fresh_connection:
            fresh = managed.ManagedBenchmark(fresh_connection, frontend.port, workload_args)
            stream = await fresh.stream(session, 3, 25)
            same_child = await fresh.child_pid(session) == pid
        managed.require(same_child, "managed child changed during client reconnection")
        report["reconnect"] = {"same_child": same_child, "events_received": stream["event_count"],
                               "first_event_ms": stream["first_event_ms"], "latency_ms": plain.elapsed_ms(start)}
        report["drain"] = await drain(suite, session, process, pid)


def run_profile(root: Path, tls: bool, key: str, args: argparse.Namespace, report: dict,
                *, asgi_adapter: bool | None = None) -> None:
    root.mkdir()
    if key == "static":
        plain.seed_fixture(root, args.payload_bytes)
    else:
        managed.seed_fixture(root)
    log_path = root / "uvicorn.log"
    env = {**plain.engine_environment(root), "APP_ENGINE_TRUST_PROXY": "1" if tls else "0"}
    if asgi_adapter is not None:
        env["APP_ENGINE_ASGI_ADAPTER"] = str(int(asgi_adapter))
    if key == "managed":
        env["APP_ENGINE_PROCESS_ISOLATION"] = "legacy"

    with log_path.open("wb") as log:
        start = time.perf_counter()
        process = subprocess.Popen(
            [sys.executable, str(plain.ROOT / "engine.py")], cwd=root, env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            port, version = plain.wait_for_engine(process, log_path)
            report["engine"] = {
                "version": version, "startup_to_ready_ms": plain.elapsed_ms(start),
                "trust_proxy": tls, "managed_fixture_process_mode": "legacy" if key == "managed" else None,
            }
            if asgi_adapter is not None:
                observed = "app-engine -> ASGI adapter enabled" in log_path.read_text(errors="replace").splitlines()
                report["engine"].update(asgi_adapter_requested=asgi_adapter, asgi_adapter_observed=observed)
                managed.require(observed == asgi_adapter, "ASGI adapter startup mode did not match the requested mode")
            edge_root = root / "edge"
            if tls:
                edge_root.mkdir()
            with tls_edge(edge_root, port) if tls else nullcontext() as edge:
                frontend = Frontend(edge.base_url, edge.port, edge.verify, edge.pid) if edge else Frontend(
                    f"http://127.0.0.1:{port}", port,
                )
                pids = {"engine": process.pid}
                if edge:
                    pids["edge"] = edge.pid
                    report["edge"] = dict(edge.metadata)
                if key == "static":
                    if asgi_adapter is not None:
                        report["fixture_preflight"] = asyncio.run(verify_static_fixture(frontend, root))
                    asyncio.run(static_profile(frontend, pids, args, report, retain_failures=asgi_adapter is not None))
                else:
                    asyncio.run(managed_profile(frontend, pids, args, report, process))
            if edge:
                report["edge"]["graceful_shutdown"] = edge.graceful_shutdown
                managed.require(edge.graceful_shutdown, "quiescent TLS edge did not stop cleanly")
        finally:
            if process.poll() is None:
                graceful = plain.stop_engine(process, log_path)
            else:
                graceful = "Application shutdown complete." in log_path.read_text(errors="replace")
            report.setdefault("engine", {})["graceful_shutdown"] = graceful
    managed.require(graceful, f"isolated App Engine did not shut down cleanly for {key}")


def parse_levels(arg: str) -> tuple[int, ...]:
    try:
        levels = tuple(int(value) for value in arg.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use comma-separated integer concurrency levels") from exc
    if not levels or tuple(sorted(set(levels))) != levels or not (1 <= levels[0] <= levels[-1] <= 32):
        raise argparse.ArgumentTypeError("levels must be distinct ascending integers from 1 to 32")
    return levels


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--levels", type=parse_levels, default="1,4,16")
    parser.add_argument("--requests", type=int, default=120)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--payload-bytes", type=int, default=1024 * 1024)
    args = parser.parse_args()
    if not (max(args.levels) <= args.requests <= 2000 and 1 <= args.repetitions <= 10
            and 64 <= args.payload_bytes <= 4 * 1024 * 1024):
        parser.error("use at most 2,000 requests per trial, 1–10 repetitions and 64 bytes–4 MiB payloads; "
                     "requests per trial must cover each concurrency level")
    if os.name != "posix":
        parser.error("the isolated benchmark currently requires POSIX")

    environment = plain.environment()
    environment["source_file_sha256"] = {
        name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
        for name in ("benchmark_transport.py", "benchmark_managed_transport.py", "benchmark_transport_capacity.py",
                     "transport_benchmark_app.py", "transport_benchmark_tls.py")
    }
    environment.update(hw_processor=platform.processor(), client_tls_provider=ssl.OPENSSL_VERSION,
                       load_average_start=os.getloadavg())
    report = {
        "schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": environment, "parameters": vars(args), "cohorts": {},
        "resource_profile": {"stream_events": STREAM_EVENTS, "stream_interval_ms": STREAM_INTERVAL_MS,
                             "stream_event_payload_bytes": STREAM_EVENT_BYTES},
    }
    with tempfile.TemporaryDirectory(prefix="app-engine-capacity-benchmark-") as directory:
        root = Path(directory)
        try:
            for mode in ("plaintext", "https_tcp"):
                cohort = report["cohorts"][mode] = {}
                for key in ("static", "managed"):
                    cohort[key] = {}
                    run_profile(root / f"{mode}-{key}", mode == "https_tcp", key, args, cohort[key])
        except (managed.BenchmarkError, RuntimeError, asyncio.TimeoutError, httpx.RequestError, OSError,
                ValueError, KeyError, subprocess.SubprocessError) as exc:
            report["error"] = str(exc) if isinstance(exc, managed.BenchmarkError) else type(exc).__name__

    environment["load_average_end"] = os.getloadavg()
    print(json.dumps(report, indent=2))
    return int("error" in report)


if __name__ == "__main__":
    if os.name == "posix":
        signal.signal(signal.SIGTERM, plain.terminate_benchmark)
    raise SystemExit(main())
