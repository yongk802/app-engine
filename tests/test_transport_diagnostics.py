"""Exercise diagnostic limits without treating ASGI send as delivery."""
from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, timezone

import pytest

from app_engine.contracts import LaunchId, RuntimeEvent, RuntimeState
from app_engine.diagnostics import Signals, configured_signals
from app_engine.execution_recovery import PreparedWrites
from app_engine.transport import EXTENSION, wrap_asgi

CANARY = "DO-NOT-EXPORT-sk-8675"
BRIDGE = "1" * 32
SPOOF = "2" * 32
LAUNCH = "3" * 32


def scope(path="/api/mcp", **other):
    return {"type": "http", "http_version": "1.1", "path": path,
            "query_string": CANARY.encode(), "client": (CANARY, 1234),
            "headers": [(b"authorization", CANARY.encode()), (b"x-request-id", SPOOF.encode())], **other}


async def send(_):
    pass


async def receive():
    return {"type": "http.request", "body": CANARY.encode()}


async def app(current, read, write):
    await read()
    await write({"type": "http.response.start", "headers": [(b"set-cookie", CANARY.encode())], "status": 200})
    await write({"type": "http.response.body", "body": CANARY.encode()})


def event(state=RuntimeState.READY):
    return RuntimeEvent(7, LaunchId(LAUNCH), state, datetime.now(timezone.utc), CANARY)


def assert_safe(value):
    text = json.dumps(value)
    for forbidden in (CANARY, SPOOF, LAUNCH, "authorization", "set-cookie"):
        assert forbidden not in text


def test_telemetry_requires_an_explicit_flag():
    assert configured_signals({}) is configured_signals({"APP_ENGINE_TRANSPORT_DIAGNOSTICS": "0"}) is None
    assert isinstance(configured_signals({"APP_ENGINE_TRANSPORT_DIAGNOSTICS": "1"}), Signals)
    with pytest.raises(SystemExit, match="APP_ENGINE_TRANSPORT_DIAGNOSTICS"):
        configured_signals({"APP_ENGINE_TRANSPORT_DIAGNOSTICS": "maybe"})


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["direct", "asgi", "edge", "gateway"])
async def test_typed_correlation_at_the_inner_verified_boundary_only(role):
    signals = Signals()
    supplied = {EXTENSION: {"version": "1.0", "request_id": BRIDGE}}
    current = scope(extensions={} if role == "asgi" else supplied)
    ids = []

    async def record(inner, read, write):
        if role in ("edge", "asgi"):
            ids.append(inner["extensions"][EXTENSION]["request_id"])
        signals.runtime_event(event())
        await app(inner, read, write)

    serving = signals.wrap(record, role)
    await (wrap_asgi(serving) if role == "asgi" else serving)(current, receive, send)
    signals.runtime_event(event(RuntimeState.STOPPED))
    data = signals.snapshot()
    assert_safe(data)
    row, = data["traces"]
    if ids:
        assert row["request_id"] == ids[0]
    assert (row["request_id"] == BRIDGE) == (role == "edge")
    assert row["ingress"] == role and row["asgi_http"] == "1.1"
    assert row["route"] == "/api/mcp" and row["status"] == 200
    assert row["outcome"] == "terminal_send_returned"
    assert row["request_bytes"] == row["response_bytes"] == len(CANARY)
    assert 0 <= row["first_body_us"] <= row["duration_us"]
    assert 0 <= row["max_send_us"] <= row["duration_us"]
    first, last = data["executions"]
    assert first["request_id"] == row["request_id"] and last["request_id"] is None
    assert first["execution"] == last["execution"] and len(first["execution"]) == 32
    assert (first["event"], last["event"]) == ("ready", "stopped")


@pytest.mark.asyncio
async def test_finite_labels_and_bounded_samples_under_churn():
    signals = Signals()

    async def refused(current, read, send):
        signals.runtime_event(event())
        await send({"type": "http.response.start", "status": 429})
        await send({"type": "http.response.body", "body": b""})

    probe = signals.wrap(refused, "direct")
    for i in range(500):
        current = scope(f"/apps/{CANARY}/{i}")
        current["http_version"] = f"{CANARY}{i}"
        await probe(current, receive, send)
    data = signals.snapshot()
    assert_safe(data)
    assert len(data["traces"]) == len(data["executions"]) == 32
    assert data["reports"] == {"active": 0, "peak": 1, "completed": 500, "limited": 500,
                                "failures": 0, "reaped": 0}
    assert data["by_route"] == {"/apps/*": 500}
    assert data["by_http"] == {"unknown": 500}
    assert data["by_outcome"] == {"terminal_send_returned": 500}
    assert data["by_event"] == {"ready": 500}
    assert len(json.dumps(data)) < 32000


@pytest.mark.asyncio
async def test_peer_cancellation_and_failures_reclaim_active_counts():
    signals = Signals()
    admitted, wait = asyncio.Event(), asyncio.Event()

    async def dispatch(current, read, send):
        if current["path"] == "/held":
            admitted.set()
            await wait.wait()
        elif current["path"] == "/failed":
            raise RuntimeError(CANARY)
        else:
            await read()

    async def disconnected():
        return {"type": "http.disconnect"}

    probe = signals.wrap(dispatch, "edge")
    trusted = {EXTENSION: {"version": "1.0", "request_id": BRIDGE}}
    task = asyncio.create_task(probe(scope("/held", extensions=trusted), receive, send))
    try:
        await asyncio.wait_for(admitted.wait(), 1)
        with pytest.raises(RuntimeError, match=CANARY):
            await probe(scope("/failed", extensions=trusted), receive, send)
        await probe(scope("/closed", extensions=trusted), disconnected, send)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    data = signals.snapshot()
    assert data["reports"] == {"active": 0, "peak": 2, "completed": 3, "limited": 0,
                                "failures": 1, "reaped": 0}
    assert data["by_outcome"] == {"cancelled": 1, "application_error": 1, "peer_lost": 1}
    assert_safe(data)


@pytest.mark.asyncio
async def test_write_retries_link_effects_without_exposing_receipt_or_owner():
    signals = Signals()
    ledger = PreparedWrites()
    effects, ids = [], []

    async def write(current, read, emit):
        owner = CANARY.encode()
        if not ids:
            ids.append(ledger.prepare(owner, CANARY, CANARY)["execution_id"])
        ledger.execute(ids[0], owner, CANARY, CANARY, CANARY, cancel=False,
                       current_revision=lambda: CANARY, publish=lambda: effects.append(True))
        await app(current, read, emit)

    service = signals.wrap(write, "direct")
    await service(scope(), receive, send)
    await service(scope(), receive, send)
    assert effects == [True]
    data = signals.snapshot()
    assert_safe(data)
    assert ids[0] not in json.dumps(data)
    rows = data["executions"]
    assert [r["event"] for r in rows] == ["write_prepared", "write_committed", "write_reused"]
    assert len({r["execution"] for r in rows}) == 1
    assert [r["request_id"] for r in rows[1:]] == [r["request_id"] for r in data["traces"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("message_type", "terminal"), [
    ("lifespan.shutdown.complete", "stopped"),
    ("lifespan.shutdown.failed", "failed"),
    ("lifespan.startup.failed", "failed"),
])
async def test_terminal_snapshot_is_drained_before_server_may_exit(monkeypatch, message_type, terminal):
    from app_engine import diagnostics

    records = []
    finished = []

    class Buffered:
        def submit(self, raw):
            assert not finished
            records.append(json.loads(raw.removeprefix(b"app-engine diagnostics "))["phase"])

        async def finish(self):
            await asyncio.sleep(0)
            finished.append(list(records))

    monkeypatch.setattr(diagnostics, "_LifecycleOutput", Buffered)
    last = {"type": message_type, "message": CANARY}

    async def receive():
        return {"type": "lifespan.shutdown"}

    async def app(scope, read, emit):
        if message_type.startswith("lifespan.shutdown"):
            await emit({"type": "lifespan.startup.complete"})
            await read()
        await emit(last)

    async def server(message):
        if message is last:
            assert len(finished) == 1 and finished[0][-1] == terminal
            raise RuntimeError("terminal transport failure")
        assert message["type"] == "lifespan.startup.complete" and not finished

    with pytest.raises(RuntimeError, match="terminal transport failure"):
        await Signals().wrap(app, "direct")({"type": "lifespan"}, receive, server)
    assert len(finished) == 1


@pytest.mark.asyncio
async def test_cancelled_final_drain_propagates_without_ack_or_second_drain(monkeypatch):
    from app_engine import diagnostics

    draining = asyncio.Event()
    calls = []

    class Blocked:
        def submit(self, raw):
            calls.append(json.loads(raw.removeprefix(b"app-engine diagnostics "))["phase"])

        async def finish(self):
            calls.append("finish")
            assert calls.count("finish") == 1
            draining.set()
            await asyncio.Event().wait()

    async def application(scope, read, emit):
        await emit({"type": "lifespan.shutdown.complete"})

    async def acknowledge(message):
        pytest.fail("terminal message delivered after cancelled drain")

    monkeypatch.setattr(diagnostics, "_LifecycleOutput", Blocked)
    task = asyncio.create_task(Signals().wrap(application, "direct")({"type": "lifespan"}, receive, acknowledge))
    try:
        await asyncio.wait_for(draining.wait(), 1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == ["stopped", "finish"]


@pytest.mark.asyncio
async def test_lifespan_writer_polls_only_within_a_single_budget(monkeypatch):
    from types import SimpleNamespace
    from app_engine import diagnostics

    now, waits, sentinels = 0.0, [], []

    async def wait(seconds):
        nonlocal now
        waits.append(seconds)
        assert len(waits) <= 2
        now += seconds + (0.0975 if len(waits) == 1 else 0)

    loop = SimpleNamespace(time=lambda: now)
    writer = SimpleNamespace(submit=sentinels.append, worker=SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(diagnostics, "asyncio", SimpleNamespace(sleep=wait, get_running_loop=lambda: loop))
    await diagnostics._LifecycleOutput.finish(writer)
    assert sentinels == [None]
    assert waits == pytest.approx([0.002, 0.0005])


@pytest.mark.asyncio
async def test_one_lifespan_transparent_signals_and_bounded_shutdown_log(capfd):
    signals = Signals()
    seen = []
    commands = iter(("lifespan.startup", "lifespan.shutdown"))

    async def read():
        return {"type": next(commands)}

    async def emit(message):
        seen.append(message["type"])

    async def run(current, read, send):
        for _ in range(2):
            command = await read()
            await send({"type": command["type"] + ".complete", "message": CANARY})

    await signals.wrap(run, "direct")({"type": "lifespan"}, read, emit)
    assert seen == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    rows = [json.loads(line.removeprefix("app-engine diagnostics ")) for line in capfd.readouterr().err.splitlines()]
    assert [r["phase"] for r in rows] == ["runtime_ready", "draining", "stopped"]
    assert all(r["schema"] == "app-engine.diagnostics.v1" for r in rows)
    assert "traces" not in rows[0] and "traces" in rows[-1]
    assert_safe(rows)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="pipe saturation fixture")
async def test_full_log_pipe_cannot_stall_lifespan(monkeypatch):
    from app_engine import diagnostics

    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    with pytest.raises(BlockingIOError):
        while True:
            os.write(write_fd, b"q" * 4096)
    os.set_blocking(write_fd, True)
    # A watchdog releases the writer if a regression blocks the entire loop.
    closed_read = threading.Event()

    def release_writer():
        os.close(read_fd)
        closed_read.set()

    watchdog = threading.Timer(2.0, release_writer)
    watchdog.start()
    try:
        with os.fdopen(write_fd, "w", encoding="utf-8") as sink:
            monkeypatch.setattr(diagnostics, "_log_fd", lambda: os.dup(sink.fileno()))
            closed = []
            signals = Signals()

            async def run(current, read, emit):
                await emit({"type": "lifespan.startup.complete"})
                assert (await read())["type"] == "lifespan.shutdown"
                closed.append(True)
                await emit({"type": "lifespan.shutdown.complete"})

            async def finish():
                return {"type": "lifespan.shutdown"}

            loop = asyncio.get_running_loop()
            started = loop.time()
            await signals.wrap(run, "direct")({"type": "lifespan"}, finish, send)
            assert closed == [True] and loop.time() - started < 1.0
    finally:
        watchdog.cancel()
        watchdog.join()
        if not closed_read.is_set():
            release_writer()
