"""Frozen P02 mixed workload shared by all three proxy-control arms."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Sequence

import httpx
from benchmark_managed_transport import (
    BenchmarkError,
    ManagedBenchmark,
    require,
    session_path,
)

EPOCHS = 8
SESSIONS = 4
SSE_EVENTS = 48
SSE_DATA = "x" * (8 * 1024)
SSE_INTERVAL_MS = 25
UPLOAD_CHUNK = b"\xa5" * (64 * 1024)
UPLOAD_CHUNKS = 16
UPLOAD_INTERVAL_MS = 40
UPLOAD_BYTES = len(UPLOAD_CHUNK) * UPLOAD_CHUNKS
UPLOAD_DIGEST = hashlib.sha256(UPLOAD_CHUNK * UPLOAD_CHUNKS).hexdigest()
SHORT_REQUESTS = 64
SHORTS_PER_SESSION = SHORT_REQUESTS // SESSIONS
SHORT_INTERVAL_MS = 12.5
SHORT_SLOTS_PER_SESSION = 2
MIN_OVERLAPPING_ARRIVALS = 32
MIN_OVERLAPPING_ISSUES = 8
TRACE_HEADER = "X-AE-Ingress-Trace"


def _checked(response: httpx.Response, receipt: dict) -> None:
    receipt.update(status=response.status_code, http_version=response.http_version)
    require(response.status_code == 200, "unexpected HTTP status")


def _error(exc: Exception) -> str:
    # Fixture assertion messages are safe. Library exceptions may include URLs or headers.
    return str(exc) if isinstance(exc, BenchmarkError) else type(exc).__name__


async def _stream(client, headers, session, index, ready, elapsed) -> dict:
    arrivals: list[float] = []
    digest = hashlib.sha256()
    receipt = {"session_index": index, "start_ms": elapsed(), "event_arrival_ms": arrivals, "error": None}
    try:
        async with client.stream(
            "GET", session_path(session, "events"), headers=headers,
            params={"count": SSE_EVENTS, "event_bytes": len(SSE_DATA), "interval_ms": SSE_INTERVAL_MS},
        ) as response:
            _checked(response, receipt)
            require(response.headers.get("content-type", "").partition(";")[0] == "text/event-stream",
                    "unexpected SSE media type")
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                arrival = elapsed()
                event = json.loads(line[6:])
                require(isinstance(event, dict) and type(event.get("index")) is int
                        and event["index"] == len(arrivals) < SSE_EVENTS and event.get("payload") == SSE_DATA,
                        "SSE sequence or payload mismatch")
                digest.update(event["payload"].encode("ascii"))
                arrivals.append(arrival)
                ready.set()
        require(len(arrivals) == SSE_EVENTS, "SSE ended with missing events")
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        receipt["error"] = _error(exc)
    finally:
        ready.set()
    return {**receipt, "finish_ms": elapsed(), "event_count": len(arrivals), "sha256": digest.hexdigest(),
            "payload_verified": receipt["error"] is None}


async def _upload(client, headers, session, index, started, elapsed, *, trace: bool = False) -> dict:
    sends: list[float] = []
    receipt = {"session_index": index, "start_ms": elapsed(), "chunk_send_ms": sends, "error": None}

    async def body():
        for _ in range(UPLOAD_CHUNKS):
            if sends:
                await asyncio.sleep(max(0.0, (sends[-1] + UPLOAD_INTERVAL_MS - elapsed()) / 1000))
            sends.append(elapsed())
            started.set()
            yield UPLOAD_CHUNK

    try:
        upload_headers = {**headers, "Content-Type": "application/octet-stream"}
        if trace:
            upload_headers[TRACE_HEADER] = "1"
        response = await client.post(session_path(session, "upload"), content=body(), headers=upload_headers)
        if trace and (timing := response.extensions.get("curl_timing")):
            receipt["curl"] = timing.copy()
        receipt["response_complete_ms"] = elapsed()
        _checked(response, receipt)
        result = response.json()
        require(len(sends) == UPLOAD_CHUNKS and result == {"bytes": UPLOAD_BYTES, "sha256": UPLOAD_DIGEST},
                "upload chunk count, byte count or digest mismatch")
        receipt.update(result)
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        receipt["error"] = _error(exc)
    finally:
        started.set()
    receipt.setdefault("response_complete_ms", elapsed())
    return {**receipt, "digest_verified": receipt["error"] is None}


async def _short(client, headers, session, receipt, elapsed, *, trace: bool = False) -> None:
    receipt["issued_ms"] = elapsed()
    if trace:
        headers = {**headers, TRACE_HEADER: "1"}
        issued_wall_ns = time.time_ns()
    try:
        response = await client.get(session_path(session, "short"), headers=headers)
        receipt["complete_ms"] = elapsed()
        if trace:
            receipt["ingress_ms_from_issue"] = {
                location: (int(stamp) - issued_wall_ns) / 1e6
                for location, header in (("edge", "X-AE-Edge-Entered-Ns"),
                                         ("app", "X-AE-App-Entered-Ns"),
                                         ("edge_response", "X-AE-Edge-Headers-Ns"))
                if (stamp := response.headers.get(header, "")).isascii() and stamp.isdecimal()
            }
        _checked(response, receipt)
        require(response.json() == {"ok": True}, "short response mismatch")
        if timing := response.extensions.get("curl_timing"):
            receipt["curl"] = timing.copy()
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        receipt["error"] = _error(exc)
    receipt.setdefault("complete_ms", elapsed())
    receipt["queue_ms"] = receipt["issued_ms"] - receipt["enqueued_ms"]
    receipt["latency_ms"] = receipt["complete_ms"] - receipt["scheduled_ms"]


async def _short_requests(clients, headers, sessions, records, elapsed, *, trace: bool = False) -> None:
    queues = [asyncio.Queue(maxsize=SHORTS_PER_SESSION) for _ in clients]

    async def worker(client, session, queue):
        while (receipt := await queue.get()) is not None:
            await _short(client, headers, session, receipt, elapsed, trace=trace)

    workers = [asyncio.create_task(worker(client, session, queue))
               for client, session, queue in zip(clients, sessions, queues)
               for _ in range(SHORT_SLOTS_PER_SESSION)]
    try:
        start_ms = elapsed()
        for receipt in records:
            scheduled_ms = start_ms + receipt["request_index"] * SHORT_INTERVAL_MS
            await asyncio.sleep(max(0.0, (scheduled_ms - elapsed()) / 1000))
            enqueued_ms = elapsed()
            receipt.update(scheduled_ms=scheduled_ms, enqueued_ms=enqueued_ms,
                           scheduler_delay_ms=enqueued_ms - scheduled_ms, error=None)
            queues[receipt["session_index"]].put_nowait(receipt)
        for queue in queues:
            for _ in range(SHORT_SLOTS_PER_SESSION):
                await queue.put(None)
        await asyncio.gather(*workers)
    finally:
        for worker_task in workers:
            worker_task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def _overlap(streams: list[dict], upload: dict, shorts: list[dict]) -> dict:
    counts = {"scheduled_arrivals": 0, "actual_enqueues": 0, "issued_requests": 0}
    if not upload["chunk_send_ms"] or any(not stream["event_arrival_ms"] for stream in streams):
        return {**counts, "start_ms": None, "finish_ms": None, "valid": False}

    start = max(upload["chunk_send_ms"][0], *(stream["event_arrival_ms"][0] for stream in streams))
    finish = min(upload["response_complete_ms"], *(stream["finish_ms"] for stream in streams))
    for count, field in (("scheduled_arrivals", "scheduled_ms"), ("actual_enqueues", "enqueued_ms"),
                         ("issued_requests", "issued_ms")):
        counts[count] = sum(start <= item[field] < finish for item in shorts if field in item)
    return {**counts, "start_ms": start, "finish_ms": finish,
            "valid": counts["scheduled_arrivals"] >= MIN_OVERLAPPING_ARRIVALS
            and counts["issued_requests"] >= MIN_OVERLAPPING_ISSUES}


async def _epoch(
    clients, headers, sessions, index: int, elapsed: Callable[[], float], upload_client: httpx.AsyncClient | None,
    trace: bool,
) -> dict:
    records = [{"request_index": short_id, "session_index": short_id % SESSIONS, "error": "not scheduled"}
               for short_id in range(SHORT_REQUESTS)]
    ready = [asyncio.Event() for _ in clients]
    started = asyncio.Event()
    upload_session = index % SESSIONS
    stream_tasks = [asyncio.create_task(_stream(client, headers, session, session_index, event, elapsed))
                    for session_index, (client, session, event) in enumerate(zip(clients, sessions, ready))]
    tasks = list(stream_tasks)
    try:
        await asyncio.gather(*(event.wait() for event in ready))
        if any(task.done() and not task.result()["event_arrival_ms"] for task in stream_tasks):
            upload = {"session_index": upload_session, "chunk_send_ms": [], "error": "SSE first event unavailable"}
        else:
            upload_task = asyncio.create_task(_upload(
                upload_client or clients[upload_session], headers, sessions[upload_session], upload_session, started, elapsed, trace=trace,
            ))
            tasks.append(upload_task)
            await started.wait()
            if not upload_task.done() or upload_task.result()["chunk_send_ms"]:
                await _short_requests(clients, headers, sessions, records, elapsed, trace=trace)
            upload = await upload_task
        streams = await asyncio.gather(*stream_tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    overlap = _overlap(streams, upload, records)
    valid = overlap["valid"] and all(item["error"] is None for item in [*streams, upload, *records])
    return {"epoch_index": index, "streams": streams, "upload": upload, "short_requests": records,
            "overlap": overlap, "valid": valid}


async def primary(
    suite: ManagedBenchmark, session_clients: Sequence[httpx.AsyncClient], sessions: Sequence[dict],
    *, upload_client: httpx.AsyncClient | None = None, trace: bool = False,
) -> dict:
    """Run the eight epochs after the caller validates and primes the frontend paths."""
    require(len(session_clients) == SESSIONS and len({id(client) for client in session_clients}) == SESSIONS,
            "P02 requires four distinct logical clients")
    require(len(sessions) == SESSIONS and len({session["session_id"] for session in sessions}) == SESSIONS,
            "P02 requires four distinct managed sessions")
    started = time.monotonic_ns()
    epochs = []
    for index in range(EPOCHS):
        epoch_start = time.monotonic_ns()

        def elapsed(epoch_start: int = epoch_start) -> float:
            return (time.monotonic_ns() - epoch_start) / 1e6

        epoch = await _epoch(session_clients, suite.app_headers, sessions, index, elapsed, upload_client, trace)
        epochs.append({**epoch, "start_offset_ms": (epoch_start - started) / 1e6, "duration_ms": elapsed()})
    finished = time.monotonic_ns()
    latencies = [item["latency_ms"] for epoch in epochs for item in epoch["short_requests"] if item["error"] is None]
    return {"started_monotonic_ns": started, "finished_monotonic_ns": finished,
            "duration_ms": (finished - started) / 1e6, "valid": all(epoch["valid"] for epoch in epochs),
            "trace_short_path": trace, "successful_short_requests": len(latencies), "short_latency_ms": latencies, "epochs": epochs}
