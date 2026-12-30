"""Measure incremental observer CPU cost only. No sockets or app execution."""
from __future__ import annotations

import asyncio
import gc
import json
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BLOCKS = 20
ITERATIONS = 256
WARMUP = 64
REQUEST = {"type": "http.request", "body": b"x" * 4096}
ACCEPTED = {"type": "http.response.start", "status": 200}
PIECE = {"type": "http.response.body", "body": b"y" * 16384, "more_body": True}
DONE = {"type": "http.response.body", "body": b"{}"}
SCOPE = {"type": "http", "path": "/api/mcp", "http_version": "1.1", "extensions": {}}


async def receive():
    return REQUEST


async def send(_):
    pass


async def finite(scope, read, write):
    await read()
    await write(ACCEPTED)
    await write(DONE)


async def stream(scope, read, write):
    await read()
    await write(ACCEPTED)
    for _ in range(32):
        await write(PIECE)
    await write(DONE)


def gear(app, role, enabled):
    from app_engine.diagnostics import Signals
    from app_engine.transport import wrap_asgi

    sink = Signals() if enabled else None
    serving = sink.wrap(app, role) if enabled else app
    if role == "asgi":
        serving = wrap_asgi(serving)
    return serving, sink


async def measure(serving, iterations):
    start = time.thread_time_ns()
    for _ in range(iterations):
        await serving(SCOPE, receive, send)
    return (time.thread_time_ns() - start) / iterations


async def pair(app, role, *, repeats=BLOCKS, iterations=ITERATIONS):
    off, _ = gear(app, role, False)
    on, signals = gear(app, role, True)
    for fn in (off, on):
        await measure(fn, WARMUP)
    gc.collect()
    before = gc.isenabled()
    gc.disable()
    try:
        samples = []
        for idx in range(repeats):
            order = ("off", "on") if idx % 2 == 0 else ("on", "off")
            current = {key: await measure(on if key == "on" else off, iterations) for key in order}
            samples.append({"first": order[0], "off_ns": current["off"], "on_ns": current["on"],
                            "delta_ns": current["on"] - current["off"]})
    finally:
        if before:
            gc.enable()
    count = WARMUP + repeats * iterations
    report = signals.snapshot()
    if (report["by_outcome"] != {"terminal_send_returned": count}
            or report["reports"]["active"] or report["reports"]["peak"] != 1
            or len(report["traces"]) != min(32, count)):
        raise RuntimeError("unmatched observation accounting")
    return {"observations": count, "blocks": samples,
            "median_incremental_ns": statistics.median(row["delta_ns"] for row in samples)}


def git(*args):
    return subprocess.check_output(["git", "-C", ROOT, *args], text=True).strip()


async def main():
    version = git("rev-parse", "HEAD")
    if git("status", "--porcelain"):
        raise RuntimeError("dirty benchmark source")
    profiles = {}
    for role in ("direct", "asgi"):
        for app in (finite, stream):
            profiles[role + "_" + app.__name__] = await pair(app, role)
    if version != git("rev-parse", "HEAD") or git("status", "--porcelain"):
        raise RuntimeError("benchmark sources changed")
    print(json.dumps({
        "source": version, "python": platform.python_version(), "platform": platform.platform(),
        "clock": "thread_time_ns", "scope": "one event loop, immediate ASGI callbacks, no sockets, GC off in pairs",
        "warmup_per_arm": WARMUP, "iterations_per_arm_per_block": ITERATIONS,
        "input_bytes": len(REQUEST["body"]), "finite_output_bytes": len(DONE["body"]),
        "stream_output_bytes": 32 * len(PIECE["body"]) + len(DONE["body"]),
        "profiles": profiles, "go_enabled_by_default": False,
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
