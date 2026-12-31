"""No-network scheduling profile for the existing 64 KiB ASGI file producer."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from importlib.metadata import version
from itertools import permutations
from pathlib import Path
from statistics import median
import tempfile
import threading
import time

import anyio
from starlette.responses import FileResponse

from http3_static_cells import PAYLOADS, SIZE, integer, require
import http3_static_verdict as verdict
import run_http3_static_reference as ref
import stage_http3_artifacts as stage

CHUNK = 64 << 10
WORKERS = 4
N = 128
ARMS = ("ordinary", "executor", "demand")
SCHEMA = "app-engine.file-producer.v1"
SCOPE = {"type": "http", "method": "GET", "asgi": {"spec_version": "2.3"}, "headers": []}
EXPECTED = b"\xa5" * CHUNK


def schedule():
    return [list(item) for item in permutations(ARMS)] * 2


async def settle(future):
    # A pool dispatch may still own the file after cancellation of
    # the caller. Join the worker before the regular close handler runs.
    with anyio.CancelScope(shield=True):
        await asyncio.shield(future)


class ExecutorReader:
    def __init__(self, file, pool):
        self.file = file
        self.pool = pool
        self.loop = asyncio.get_running_loop()
        self.calls = 0

    async def read(self, size):
        require(size == CHUNK)
        self.calls += 1
        pending = self.loop.run_in_executor(self.pool, self.file.read, size)
        try:
            return await asyncio.shield(pending)
        finally:
            if not pending.done():
                await settle(pending)


class DemandReader:
    """One file owner, either idle or servicing one explicit read."""

    def __init__(self, file, pool):
        self.file = file
        self.loop = asyncio.get_running_loop()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.ticket = None
        self.calls = 0
        self.worker = self.loop.run_in_executor(pool, self._serve)
        self.worker.add_done_callback(self._finished)

    def _finished(self, worker):
        if self.ticket is not None and not self.ticket.done():
            if worker.cancelled():
                self.ticket.cancel()
            else:
                self.ticket.set_exception(worker.exception() or RuntimeError("file worker stopped"))

    @staticmethod
    def _deliver(ticket, result):
        if ticket.done():
            return
        ticket.set_result(result)

    def _serve(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            with self.lock:
                if self.stop.is_set():
                    return
                ticket = self.ticket
            if ticket is None:
                continue
            data = self.file.read(CHUNK)
            self.loop.call_soon_threadsafe(self._deliver, ticket, data)
            del ticket, data

    async def read(self, size):
        require(size == CHUNK)
        ticket = self.loop.create_future()
        with self.lock:
            require(self.ticket is None and not self.stop.is_set())
            self.ticket = ticket
        self.calls += 1
        self.wake.set()
        try:
            return await ticket
        finally:
            with self.lock:
                self.ticket = None

    async def close(self):
        self.stop.set()
        self.wake.set()
        await settle(self.worker)


class ProfileResponse(FileResponse):
    def __init__(self, path, arm, pool):
        super().__init__(path, media_type="application/octet-stream")
        self.arm, self.pool = arm, pool
        self.reader = None

    @asynccontextmanager
    async def _open_file(self):
        # Reuse actual Starlette's shielding, regular open and close.
        async with super()._open_file() as handle:
            if self.arm == "ordinary":
                yield handle
                return
            factory = DemandReader if self.arm == "demand" else ExecutorReader
            self.reader = factory(handle.wrapped, self.pool)
            try:
                yield self.reader
            finally:
                if self.arm == "demand":
                    await self.reader.close()


class Sink:
    def __init__(self):
        self.first = self.count = self.bytes = 0
        self.headers = self.finished = False

    async def __call__(self, event):
        require(not self.finished)
        if event["type"] == "http.response.start":
            require(not self.headers and event["status"] == 200)
            require(dict(event["headers"])[b"content-length"] == str(SIZE).encode())
            self.headers = True
        else:
            require(self.headers and event["type"] == "http.response.body")
            value = event["body"]
            if not self.count:
                self.first = time.perf_counter_ns()
            if event.get("more_body"):
                require(value == EXPECTED)
            else:
                require(value == b"" and self.bytes == SIZE)
                self.finished = True
            self.count += 1
            self.bytes += len(value)
        await asyncio.sleep(0)


async def pending():
    await asyncio.Future()


async def transfer(path, arm, pool):
    sink = Sink()
    start = time.perf_counter_ns()
    response = ProfileResponse(path, arm, pool)
    await response(SCOPE, pending, sink)
    end = time.perf_counter_ns()
    require(sink.finished and sink.count == 17 and sink.bytes == SIZE and start < sink.first <= end)
    reader = response.reader
    if arm == "ordinary":
        require(reader is None)
    else:
        require(reader is not None and reader.calls == sink.count and reader.file.closed)
        require(arm == "executor" or reader.worker.done() and reader.ticket is None)
    return [sink.first - start, end - start]


async def group(path, arm, pool, count, results):
    async def worker():
        for _ in range(count // WORKERS):
            results.append(await transfer(path, arm, pool))

    with anyio.fail_after(30):
        async with anyio.create_task_group() as tasks:
            for _ in range(WORKERS):
                tasks.start_soon(worker)
    require(len(results) == count)


async def measure(path, arm, pool, record):
    await group(path, arm, pool, WORKERS, record["prime"])
    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    await group(path, arm, pool, N, record["timings"])
    record["wall_ns"] = time.perf_counter_ns() - start
    record["cpu_ns"] = time.process_time_ns() - cpu


def metrics(record, arm):
    require(record["name"] == arm and len(record["prime"]) == WORKERS and len(record["timings"]) == N)
    require(integer(record["wall_ns"], 1) and integer(record["cpu_ns"], 1))
    for first, elapsed in record["prime"] + record["timings"]:
        require(integer(first, 1) and integer(elapsed, first))
    require(max(pair[1] for pair in record["timings"]) <= record["wall_ns"])
    first, total = zip(*record["timings"], strict=True)
    # Preserve the nearest-rank quantile convention.
    return {"cpu": record["cpu_ns"] / N, "throughput": N * 1e9 / record["wall_ns"],
            "first_p50": sorted(first)[N // 2 - 1], "p50": sorted(total)[N // 2 - 1]}


def analyze(result):
    plan = result["plan"]
    require(result["complete"] and plan["schema"] == SCHEMA and plan["schedule"] == schedule())
    require(plan["chunk"] == CHUNK and plan["requests"] == N and plan["workers"] == WORKERS)
    require(plan["sha256"] == PAYLOADS["file_download"][1] and plan["release"] == "BLOCKED")
    rows = []
    for members, order in zip(result["blocks"], schedule(), strict=True):
        rows.append({arm: metrics(row, arm) for row, arm in zip(members, order, strict=True)})
    summary = {}
    for left, right in (("executor", "ordinary"), ("demand", "ordinary"), ("demand", "executor")):
        group = summary[left + "/" + right] = {}
        for name in rows[0][left]:
            ratios = [row[left][name] / row[right][name] for row in rows]
            low, high = verdict._interval(ratios)
            group[name] = {"ratios": ratios, "lower": low, "median": median(ratios), "upper": high}
    return {"pairs": summary, "blocks": rows, "plan_sha256": ref.digest(plan), "release": "BLOCKED"}


async def run(output):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    require(FileResponse.chunk_size == CHUNK and version("starlette") == "1.10.0")
    plan = {"schema": SCHEMA, "schedule": schedule(), "host": ref._host(), "source": stage.identity(),
            "workers": WORKERS, "chunk": CHUNK, "requests": N, "sha256": PAYLOADS["file_download"][1],
            "script_sha256": stage.sha(Path(__file__)), "release": "BLOCKED"}
    ref.save(output / "plan.json.gz", plan)
    data = {"complete": False, "plan": plan, "blocks": []}
    try:
        with tempfile.TemporaryDirectory(dir=output) as scratch, ThreadPoolExecutor(WORKERS) as pool:
            path = Path(scratch) / "fixture.bin"
            path.write_bytes(EXPECTED * 16)
            ref.pinned(path, plan["sha256"])
            for order in schedule():
                block = []
                data["blocks"].append(block)
                for arm in order:
                    row = {"name": arm, "prime": [], "timings": []}
                    block.append(row)
                    await measure(path, arm, pool, row)
            ref.pinned(path, plan["sha256"])
        require(stage.identity() == plan["source"])
        data["complete"] = True
    finally:
        ref.save(output / "blocks.json.gz", data)
    summary = analyze(data)
    ref.save(output / "summary.json.gz", summary)
    print(len(data["blocks"]), N * len(ARMS) * len(data["blocks"]), ref.digest(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(run(parser.parse_args().output))
