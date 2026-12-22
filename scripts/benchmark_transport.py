#!/usr/bin/env python3
"""Measure the standalone Uvicorn HTTP/1.1 baseline on disposable loopback state."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "transport-benchmark"
WORKLOADS = {
    "small_json": ("/api/engine", False),
    "large_json": (f"/apps/{APP_ID}/payload.json", True),
    "file_download": (f"/apps/{APP_ID}/download.bin", True),
}
PORT_LINE = re.compile(r"Uvicorn running on http://127\.0\.0\.1:(\d+)")
TIMEOUT = 15.0


def seed_fixture(root: Path, payload_bytes: int) -> None:
    app = root / "apps" / APP_ID
    app.mkdir(parents=True)
    (root / "home").mkdir()
    (app / "app.json").write_text(json.dumps({"id": APP_ID, "label": "Transport Benchmark", "icon": "B"}))
    (app / "index.html").write_text("<h1>Transport benchmark</h1>")
    (app / "payload.json").write_bytes(b'{"data":"' + b"x" * (payload_bytes - 11) + b'"}')
    (app / "download.bin").write_bytes(b"\xa5" * payload_bytes)


def engine_environment(root: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update({
        "HOME": str(root / "home"),
        "TMPDIR": str(root),
        "APP_ENGINE_APPS_DIR": str(root / "apps"),
        "APP_ENGINE_STATE_DIR": str(root / "state"),
        "APP_ENGINE_HOST": "127.0.0.1",
        "APP_ENGINE_PORT": "0",
        "PYTHONUNBUFFERED": "1",
    })
    return env


def wait_for_engine(process: subprocess.Popen, log_path: Path) -> tuple[int, str]:
    deadline = time.monotonic() + TIMEOUT
    with httpx.Client(trust_env=False, timeout=0.5) as client:
        while time.monotonic() < deadline and process.poll() is None:
            match = PORT_LINE.search(log_path.read_text(errors="replace"))
            if match:
                port = int(match[1])
                try:
                    response = client.get(f"http://127.0.0.1:{port}/api/engine")
                    if response.is_success and response.json().get("name") == "app-engine":
                        return port, response.json()["version"]
                except httpx.RequestError:
                    pass
            time.sleep(0.05)
    raise RuntimeError(f"isolated Uvicorn did not become ready (exit status {process.poll()})")


def stop_engine(process: subprocess.Popen, log_path: Path) -> bool:
    if process.poll() is not None:
        return False
    process.terminate()
    try:
        process.wait(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        return False
    return "Application shutdown complete." in log_path.read_text(errors="replace")


def elapsed_ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


async def measure_request(
    client: httpx.AsyncClient, path: str, headers: dict[str, str], expected_bytes: int | None,
) -> dict:
    start = time.perf_counter()
    first_byte = None
    size = 0
    status = protocol = error = None
    connect_start = connect_ms = None

    async def trace(event: str, _info: dict) -> None:
        nonlocal connect_start, connect_ms
        if event == "connection.connect_tcp.started":
            connect_start = time.perf_counter()
        elif event == "connection.connect_tcp.complete" and connect_start is not None:
            connect_ms = elapsed_ms(connect_start)

    try:
        async with client.stream("GET", path, headers=headers, extensions={"trace": trace}) as response:
            status = response.status_code
            protocol = response.http_version
            async for chunk in response.aiter_raw():
                if first_byte is None:
                    first_byte = elapsed_ms(start)
                size += len(chunk)
        if status != 200:
            error = "unexpected_status"
        elif protocol != "HTTP/1.1":
            error = "unexpected_protocol"
        elif not size or (expected_bytes is not None and size != expected_bytes):
            error = "unexpected_body_size"
    except httpx.RequestError as exc:
        error = type(exc).__name__
    return {
        "status": status, "http_version": protocol, "response_bytes": size,
        "first_byte_ms": first_byte, "latency_ms": elapsed_ms(start),
        "tcp_connect_ms": connect_ms, "error": error,
    }


def percentiles(values: list[float]) -> dict[str, float | None]:
    ordered = sorted(values)
    return {
        name: ordered[math.ceil(quantile * len(ordered)) - 1] if len(ordered) >= minimum else None
        for name, quantile, minimum in (
            ("p50", .50, 1), ("p95", .95, 20), ("p99", .99, 100), ("p99_9", .999, 1000),
        )
    }


def summarize(samples: list[dict], seconds: float) -> dict:
    successful = [sample for sample in samples if sample["error"] is None]
    connections = [sample["tcp_connect_ms"] for sample in samples if sample["tcp_connect_ms"] is not None]
    return {
        "successful_tcp_connects": len(connections),
        "tcp_connect_ms": percentiles(connections),
        "successes": len(successful),
        "errors": len(samples) - len(successful),
        "requests_per_second": len(samples) / seconds,
        "successful_requests_per_second": len(successful) / seconds,
        "response_bytes_per_second": sum(sample["response_bytes"] for sample in successful) / seconds,
        "latency_ms": percentiles([sample["latency_ms"] for sample in successful]),
        "first_byte_ms": percentiles([sample["first_byte_ms"] for sample in successful]),
    }


async def trial(port: int, workload: str, mode: str, args: argparse.Namespace) -> dict:
    path, asset = WORKLOADS[workload]
    headers = {"Accept-Encoding": "identity"}
    if asset:
        headers["Host"] = f"{APP_ID}.localhost:{port}"
    expected = args.payload_bytes if asset else None

    async def drive(client: httpx.AsyncClient, worker: int) -> list[dict]:
        return [
            await measure_request(client, path, headers, expected)
            for _ in range(worker, args.requests, args.concurrency)
        ]

    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=TIMEOUT,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=int(mode == "warm")),
            ))
            for _ in range(args.concurrency)
        ]
        warmups = []
        if mode == "warm":
            warmups = await asyncio.gather(*(
                measure_request(client, path, headers, expected) for client in clients
            ))
        start = time.perf_counter()
        groups = await asyncio.gather(*(drive(client, worker) for worker, client in enumerate(clients)))
        seconds = time.perf_counter() - start

    samples = [sample for group in groups for sample in group]
    summary = summarize(samples, seconds)
    expected_connects = args.requests if mode == "cold" else 0
    return {
        "seconds": seconds, "samples": samples, "summary": summary,
        "connection_mode_verified": summary["successful_tcp_connects"] == expected_connects,
        "warmup_errors": [sample for sample in warmups if sample["error"]],
    }


async def collect_trials(port: int, args: argparse.Namespace) -> list[dict]:
    trials = []
    for repetition in range(1, args.repetitions + 1):
        modes = ("warm", "cold") if repetition % 2 else ("cold", "warm")
        for workload in WORKLOADS:
            for mode in modes:
                result = await trial(port, workload, mode, args)
                result.update(workload=workload, connection_mode=mode, repetition=repetition)
                trials.append(result)
    return trials


def environment() -> dict:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--", "engine.py", "app_engine",
         "knowledge", "launcher.html", "app.schema.json", "model-registry.json", "uv.lock",
         "pyproject.toml"],
        cwd=ROOT, text=True,
    )
    return {
        "engine_revision": revision,
        "engine_sources_clean": not dirty,
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "uv_lock_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "python": platform.python_version(),
        "dependencies": {name: version(name) for name in ("fastapi", "starlette", "uvicorn", "httpx", "httpcore")},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=200, help="requests per workload and trial")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--payload-bytes", type=int, default=1024 * 1024)
    args = parser.parse_args()
    if not 1 <= args.concurrency <= args.requests:
        parser.error("concurrency must be positive and concurrency must not exceed requests")
    if args.concurrency > 128 or not 1 <= args.repetitions or args.requests * args.repetitions > 50_000:
        parser.error("use at most 128 workers and 50,000 requests across repetitions per workload/mode")
    if not 11 <= args.payload_bytes <= 64 * 1024 * 1024:
        parser.error("payload bytes must be between 11 and 64 MiB")
    if os.name != "posix":
        parser.error("the isolated benchmark currently requires POSIX process signals")

    import resource  # POSIX only

    report = {
        "schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": environment(), "parameters": vars(args),
    }
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    with tempfile.TemporaryDirectory(prefix="app-engine-benchmark-") as directory:
        root = Path(directory)
        seed_fixture(root, args.payload_bytes)
        log_path = root / "uvicorn.log"
        with log_path.open("wb") as log:
            start = time.perf_counter()
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "engine.py")], cwd=root,
                env=engine_environment(root), stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                port, engine_version = wait_for_engine(process, log_path)
                startup_ms = elapsed_ms(start)
                trials = asyncio.run(collect_trials(port, args))
            finally:
                graceful_shutdown = stop_engine(process, log_path)

    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_time = (
        usage_after.ru_utime - usage_before.ru_utime + usage_after.ru_stime - usage_before.ru_stime
    )
    report["engine"] = {
        "cpu_seconds": cpu_time,
        "version": engine_version, "startup_to_ready_ms": startup_ms,
        "graceful_shutdown": graceful_shutdown,
    }
    report["trials"] = trials
    print(json.dumps(report, indent=2))
    errors = any(
        item["summary"]["errors"] or item["warmup_errors"] or not item["connection_mode_verified"]
        for item in trials
    )
    return int(not graceful_shutdown or errors)


def terminate_benchmark(signum: int, _frame) -> None:
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if os.name == "posix":
        signal.signal(signal.SIGTERM, terminate_benchmark)
    raise SystemExit(main())
