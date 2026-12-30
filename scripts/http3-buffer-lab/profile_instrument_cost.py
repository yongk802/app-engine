"""Paired, offline microprofile of the two private observer alternatives.

Run with .venv/bin/python -B scripts/http3-buffer-lab/profile_instrument_cost.py
--cycles 5 --pairs 2. No guest, sockets, keys or raw capture required.

One stream cycle uses the two lanes' 100 short replies and two upload
receipts per five seconds, without pacing. The FastAPI application creates
the exact bodies once outside measurement. TLS inputs are synthetic queue
transitions, including repeated zeros and competing owners. They exercise
the actual fast ledger without contended locks or TLS operations. An extra
idle-only case isolates the redundant-sample cost. There are no periodic
reports in the microprofile. The timed pass uses thread CPU with normal GC.
One separate allocation cycle defers cyclic GC to measure peak traced bytes
and surviving blocks, not cumulative allocations, RSS or production latency.
Compare final states separately for each pass, outside timing and tracing.
"""
import argparse
import asyncio
import gc
import hashlib
import io
import json
import os
import platform
import sys
import tempfile
import time
import tracemalloc
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import httpx

if __name__ == "__main__":
    os.environ["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"] = "7777"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatch_engine
import instrument_cost
import observe_engine as observer
import queue_changes as ledger
import transport_benchmark_app as fixture


async def replies():
    upload = b"\xa5" * (1 << 20)

    async def body():
        for offset in range(0, len(upload), 16384):
            yield upload[offset:offset+16384]

    transport = httpx.ASGITransport(app=fixture.app)
    async with httpx.AsyncClient(transport=transport, base_url="https://fixture.invalid", trust_env=False) as client:
        short = await client.get("/short")
        receipt = await client.post("/upload", content=body())
    if (short.status_code != 200 or short.json() != {"ok": True} or receipt.status_code != 200
            or receipt.json() != {"bytes": len(upload), "sha256": hashlib.sha256(upload).hexdigest()}):
        raise ValueError("fixture changed")
    return short.content, receipt.content


class Streams:
    def __init__(self, variant, bodies):
        self.factory = dispatch_engine.timed_stream if variant == "control" else instrument_cost.TimedStream
        self.batch = (bodies[0],) * 100 + (bodies[1],) * 2

    async def measure(self, cycles):
        size = 0
        for _ in range(cycles):
            for payload in self.batch:
                span = [1, 2, 3, 0, 0]
                stream = self.factory(httpx.ByteStream(payload), span)
                received = 0
                try:
                    async for chunk in stream:
                        if chunk != payload:
                            raise ValueError("stream content changed")
                        received += len(chunk)
                finally:
                    await stream.aclose()
                if received != len(payload) or not 0 < span[3] <= span[4]:
                    raise ValueError("incomplete stream observation")
                size += received
        self.size = size
        return cycles * len(self.batch)

    def state(self):
        return {"bytes": self.size}


class Protocol:
    def __init__(self, port):
        self._transport = SimpleNamespace(get_extra_info=lambda _: ("127.0.0.1", port),
                                          get_write_buffer_size=lambda: self.selector)
        self._incoming, self._outgoing = SimpleNamespace(), SimpleNamespace()
        self._sslobj = SimpleNamespace(pending=lambda: self.pending)

    def set(self, values):
        self._incoming.pending, self._outgoing.pending, self._write_buffer_size, self.pending, self.selector = values


class TLS:
    def __init__(self, stack, variant, idle):
        root = stack.enter_context(tempfile.TemporaryDirectory())
        self.table = stack.enter_context(ledger.Table(Path(root).resolve(), create=True, fast=True))
        self.stage = observer.Staging(io.StringIO())
        self.stage.changes = self.table
        self.stage.next_report = 2**63
        self.sample = observer.sample if variant == "control" else instrument_cost.idle_sampler(observer)
        zero = (0, 0, 0, 0, 0)
        batch = []
        for port in (observer.MCP, observer.MCP+1):
            a, b = Protocol(port), Protocol(port)
            a.set(zero)
            self.sample(a, staging=self.stage)
            if not idle:
                batch.extend(((a, (16384, 0, 0, 0, 0)), (b, (8192, 0, 0, 0, 0)),
                              (a, (0, 64, 256, 32, 128)), (b, zero), (a, zero)))
            batch.extend(((a, zero), (b, zero)) * 4)
        self.batch = batch * 8

    async def measure(self, cycles):
        for _ in range(cycles):
            for protocol, sample in self.batch:
                protocol.set(sample)
                self.sample(protocol, staging=self.stage)
        return cycles * len(self.batch)

    def state(self):
        if self.stage.live or set(self.stage.gauges) != set(ledger.ENGINE):
            raise ValueError("incomplete TLS drain")
        return {"ledger": ledger.describe(self.table.capture()), "gauges": self.stage.gauges,
                "version": self.stage.version}


def state_digest(subject):
    state = json.dumps(subject.state(), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(state).hexdigest()


async def trial(case, variant, cycles, bodies):
    def fixture_for(stack):
        if case == "stream":
            return Streams(variant, bodies)
        return TLS(stack, variant, case == "tls_idle")

    with ExitStack() as stack:
        subject = fixture_for(stack)
        gc.collect()
        start = time.thread_time_ns()
        count = await subject.measure(cycles)
        elapsed = time.thread_time_ns() - start
        timed_state = state_digest(subject)
    with ExitStack() as stack:
        subject = fixture_for(stack)
        gc.collect()
        gc.disable()
        try:
            tracemalloc.start()
            observations = await subject.measure(1)
            live, peak = tracemalloc.get_traced_memory()
            blocks = len(tracemalloc.take_snapshot().traces)
        finally:
            tracemalloc.stop()
            gc.enable()
        if observations * cycles != count:
            raise ValueError("observer count changed")
        allocation_state = state_digest(subject)
    return {"case": case, "variant": variant, "cpu_ns": elapsed, "observations": count,
            "allocation_observations": observations, "traced_peak_bytes": peak,
            "traced_live_bytes": live, "traced_live_blocks": blocks,
            "state_sha256": timed_state, "allocation_state_sha256": allocation_state}


async def compare(*, cycles, pairs):
    if not 1 <= cycles <= 200 or not 1 <= pairs <= 10:
        raise ValueError("use 1–200 cycles and 1–10 pairs")
    if not gc.isenabled() or tracemalloc.is_tracing():
        raise ValueError("requires ordinary GC and no existing memory tracing")
    bodies = await replies()
    rows = []
    for case in ("stream", "tls", "tls_idle"):
        candidate = "stream" if case == "stream" else "tls"
        for pair in range(pairs):
            order = ("control", candidate) if pair % 2 == 0 else (candidate, "control")
            for variant in order:
                rows.append({"pair": pair+1, **await trial(case, variant, cycles, bodies)})
        trials = [r for r in rows if r["case"] == case]
        if len({(r["state_sha256"], r["observations"]) for r in trials}) != 1:
            raise ValueError("control and candidate observations differ")
        if len({(r["allocation_state_sha256"], r["allocation_observations"]) for r in trials}) != 1:
            raise ValueError("control and candidate allocation observations differ")
    return {"schema": "app-engine.instrument-cost.v1", "cycles": cycles, "pairs": pairs,
            "python": platform.python_version(), "arch": platform.machine(), "httpx": httpx.__version__,
            "fixture": {"short_bytes": len(bodies[0]), "upload_bytes": 1 << 20, "receipt_bytes": len(bodies[1])},
            "trials": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=5)
    parser.add_argument("--pairs", type=int, default=2)
    options = parser.parse_args()
    print(json.dumps(asyncio.run(compare(**vars(options))), indent=2, sort_keys=True))
