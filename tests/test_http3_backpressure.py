"""Linux lab private flow control and cooperative producer tests."""
import asyncio
import importlib
import json
import socket
import struct
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab"
CHUNK = 16 * 1024


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    return importlib.import_module("credited_app")


@pytest.mark.asyncio
async def test_producer_waits_before_generating_a_third_slice(flow):
    reader = asyncio.StreamReader()
    window = flow.ResponseWindow(reader)
    pieces = flow.event_parts(17, 65536, window)
    first, second = await anext(pieces), await anext(pieces)
    assert len(first) == len(second) == CHUNK
    window.charge(len(first))
    window.charge(len(second))
    next_piece = asyncio.create_task(anext(pieces))
    await asyncio.sleep(0)
    assert not next_piece.done()
    reader.feed_data(struct.pack("!Q", CHUNK))
    third = await asyncio.wait_for(next_piece, 1)
    window.charge(len(third))
    assert window.outstanding == 2 * CHUNK
    assert window.peak == 2 * CHUNK
    assert window.waits == 1
    reader.feed_data(struct.pack("!QQ", 2 * CHUNK, 3 * CHUNK))
    remaining = []
    async for part in pieces:
        window.charge(len(part))
        remaining.append(part)
    data = first + second + third + "".join(remaining)
    assert data == 'data: {"index": 17, "payload": "' + 'x' * 65536 + '"}\n\n'


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [0, CHUNK - 1, CHUNK * 2, 2**63])
async def test_invalid_response_credit_cannot_restart_a_stalled_producer(flow, amount):
    reader = asyncio.StreamReader()
    window = flow.ResponseWindow(reader)
    window.charge(CHUNK)
    window.charge(CHUNK)
    reader.feed_data(struct.pack("!Q", amount))
    with pytest.raises(flow.CreditError):
        await window.reserve(1)
    assert window.outstanding == 2 * CHUNK


@pytest.mark.asyncio
async def test_credit_loss_and_task_cancellation_do_not_grant_capacity(flow):
    reader = asyncio.StreamReader()
    window = flow.ResponseWindow(reader)
    window.charge(CHUNK)
    window.charge(CHUNK)
    with pytest.raises(flow.CreditError):
        window.charge(1)
    stalled = asyncio.create_task(window.reserve(1))
    await asyncio.sleep(0)
    stalled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stalled
    reader.feed_eof()
    with pytest.raises(flow.CreditError):
        await window.reserve(CHUNK)
    assert window.outstanding == 2 * CHUNK


@pytest.mark.asyncio
async def test_upload_ack_waits_for_consumption_and_preserves_partial_chunks(flow):
    messages = iter([
        {"type": "http.request", "body": b"a" * (CHUNK - 1), "more_body": True},
        {"type": "http.request", "body": b"b" * (CHUNK + 1), "more_body": False},
    ])
    async def receive():
        return next(messages)

    class Writer:
        def __init__(self):
            self.sent = bytearray()

        def write(self, data):
            self.sent.extend(data)

        async def drain(self):
            pass

    writer = Writer()
    stream = flow.UploadReceiver(receive, writer)
    received = bytearray()
    while True:
        message = await stream.receive()
        assert not writer.sent or len(received) >= CHUNK
        assert len(message["body"]) <= CHUNK
        received.extend(message["body"])
        if not message["more_body"]:
            break
    assert received == b"a" * (CHUNK - 1) + b"b" * (CHUNK + 1)
    assert writer.sent == struct.pack("!Q", CHUNK)
    await stream.consumed()
    await stream.consumed()
    assert writer.sent == struct.pack("!QQ", CHUNK, 2 * CHUNK)


def test_socket_limits_and_tls_callback_bound_are_per_instance():
    from app_engine.http3_backpressure import configure_transport, socket_options

    class Selector:
        def set_write_buffer_limits(self, **limits):
            self.write_limits = limits

    class Transport(Selector):
        def __init__(self):
            self._ssl_protocol = type("Provider", (), {"max_size": 256 * 1024, "_transport": Selector()})()

        def set_read_buffer_limits(self, **limits):
            self.read_limits = limits

    selected, untouched = Transport(), Transport()
    configure_transport(selected, tls=True)
    assert selected._ssl_protocol.max_size == CHUNK
    assert untouched._ssl_protocol.max_size == 256 * 1024
    for limits in (selected.read_limits, selected.write_limits, selected._ssl_protocol._transport.write_limits):
        assert limits == {"high": CHUNK, "low": CHUNK // 4}
    assert (socket.SOL_SOCKET, socket.SO_SNDBUF, CHUNK) in socket_options()
    assert (socket.SOL_SOCKET, socket.SO_RCVBUF, CHUNK) in socket_options()
    if sys.platform == "linux":
        assert (socket.IPPROTO_TCP, socket.TCP_NOTSENT_LOWAT, CHUNK // 2) in socket_options()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX asyncio Unix-domain sockets")
async def test_credited_exchange_holds_a_slow_reader_and_filters_control_metadata(flow, tmp_path):
    # Short absolute paths also fit Darwin's sockaddr_un.
    import tempfile

    token = b"3" * 32
    next_read = asyncio.Event()
    sent = []
    release = asyncio.Event()

    async def app(scope, receive, send):
        assert scope["headers"] == [(b"x-kept", b"header")]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"a" * (3 * CHUNK)})

    async def respond(message):
        sent.append(message)
        if len(sent) == 3:
            next_read.set()

    async def handle(reader, writer):
        try:
            await release.wait()
            writer.write(struct.pack("!QQQ", CHUNK, 2 * CHUNK, 3 * CHUNK))
            await writer.drain()
            assert await reader.read() == b""
        finally:
            writer.close()
            await writer.wait_closed()

    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        async with await asyncio.start_unix_server(handle, root + "/" + token.decode()):
            adapter = flow.CreditedApp(app, Path(root))
            scope = {"type": "http", "path": "/events",
                     "headers": [(flow.HEADER, token), (b"x-kept", b"header")]}
            work = asyncio.create_task(adapter(scope, None, respond))
            await asyncio.wait_for(next_read.wait(), 1)
            assert not work.done() and len(sent) == 3
            release.set()
            await asyncio.wait_for(work, 1)
            assert sent[0]["headers"] == [(flow.HEADER, b"1")]
            assert [len(part["body"]) for part in sent[1:]] == [CHUNK, CHUNK, CHUNK]
            assert [part["more_body"] for part in sent[1:]] == [True, True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [[], [b"../../evil"], [b"3" * 32, b"4" * 32], [b"A" * 32]])
async def test_no_uncredited_fallback_or_user_chosen_paths(flow, tmp_path, values):
    seen = []

    async def refused(message):
        seen.append(message)

    adapter = flow.CreditedApp(None, tmp_path)
    await adapter({"type": "http", "path": "/events",
                   "headers": [(flow.HEADER, v) for v in values]}, None, refused)
    assert seen[0]["status"] == 503


@pytest.mark.asyncio
async def test_streamed_frames_identical_to_reference_for_chunk_boundaries(flow):
    for size in (0, CHUNK - 35, CHUNK - 34, CHUNK - 33, CHUNK, 65536):
        reader = asyncio.StreamReader()
        reader.feed_data(b"".join(struct.pack("!Q", n * CHUNK) for n in range(1, 6)))
        window = flow.ResponseWindow(reader)
        result = []
        async for part in flow.event_parts(2, size, window):
            assert 0 < len(part) <= CHUNK
            window.charge(len(part))
            result.append(part)
        assert "".join(result) == "data: " + json.dumps({"index": 2, "payload": "x" * size}) + "\n\n"


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX directory permissions")
def test_fixture_opt_in_owns_private_directory_and_approves_both_helpers(tmp_path, monkeypatch):
    root = LAB.parent
    monkeypatch.syspath_prepend(str(root))
    verifier = importlib.import_module("verify_http3_resource_policy")
    verifier.managed.seed_fixture(tmp_path)
    folder = tmp_path / "apps" / verifier.managed.APP
    assert not (folder / "credited_app.py").exists()
    profile = verifier.prepare_backpressure(tmp_path)
    assert (tmp_path / "credits").stat().st_mode & 0o777 == 0o700
    assert len(profile) == 2 and all(len(v) == 64 for v in profile.values())
    manifest = json.loads((folder / "app.json").read_text())
    assert set(manifest["targets"]["web"]["runtime"]["start"]["inputs"]) == {
        "start.sh", "server.py", "credited_app.py", "http3_backpressure.py"}
    assert " -B credited_app.py" in (folder / "start.sh").read_text()
    with pytest.raises(FileExistsError):
        verifier.prepare_backpressure(tmp_path)


def test_lab_budget_replaces_old_copies_and_requires_both_directions(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB.parent))
    receipt = importlib.import_module("summarize_http3_live_buffers")
    edge = {
        "receive_window_per_stream_bytes": 64 << 10,
        "receive_window_per_connection_bytes": 128 << 10,
        "upload_chunk_bytes": CHUNK, "response_copy_chunk_bytes": CHUNK,
        "connections": {"limit": 32}, "exchanges": {"limit": 64},
        "credits": {"private_window_bytes": 2 * CHUNK, "provider_headroom_bytes": 96 << 10,
                    "exchange_reservation_bytes": 192 << 10},
    }
    budget = receipt.reservation(edge)
    assert budget["per_stream_bytes"] == 256 * 1024
    assert budget["aggregate_bytes"] == 16 * 1024**2
    assert budget["configured_reservation_within_limits"]
    edge["credits"]["private_window_bytes"] += 1
    with pytest.raises(ValueError):
        receipt.reservation(edge)
    edge["credits"]["exchange_reservation_bytes"] += 2
    assert not receipt.reservation(edge)["configured_reservation_within_limits"]


@pytest.mark.asyncio
async def test_stalled_upload_receiver_can_be_released_or_cancelled(flow):
    for cancel in (False, True):
        reader = asyncio.StreamReader()
        gate = flow.UploadHold()
        waiter = asyncio.create_task(gate.wait(reader))
        await asyncio.sleep(0)
        assert not waiter.done()
        if cancel:
            reader.feed_eof()
        else:
            gate.release.set()
        assert await asyncio.wait_for(waiter, 1) is (not cancel)
        assert gate.state == ("cancelled" if cancel else "resumed")


@pytest.mark.asyncio
async def test_a_spurious_credit_does_not_release_a_stalled_upload(flow):
    reader = asyncio.StreamReader()
    gate = flow.UploadHold()
    reader.feed_data(b"x")
    with pytest.raises(flow.CreditError):
        await gate.wait(reader)
    assert gate.state == "cancelled"


def test_managed_pool_expires_before_uvicorn_without_shrinking_active_capacity():
    import httpx
    import uvicorn

    from app_engine.http3_backpressure import managed_limits

    limits = managed_limits()
    assert limits.keepalive_expiry == 4.0
    assert limits.keepalive_expiry < uvicorn.Config("unused").timeout_keep_alive
    assert httpx.Limits().keepalive_expiry == 5.0
    assert limits.max_connections == 100 and limits.max_keepalive_connections == 20


@pytest.mark.parametrize("wrong", ["crossed", "control", "reconnect", "duplicate"])
def test_keepalive_mechanism_proof_rejects_missing_failure_or_retry(monkeypatch, wrong):
    monkeypatch.syspath_prepend(str(LAB))
    experiment = importlib.import_module("keepalive_trial")
    rows = [
        {"policy": policy, "case": case, "attempts": 1,
         "fresh": policy == "early" and case != "short",
         "outcome": "RemoteProtocolError" if (case,policy)==("cross","equal") else "ok"}
        for policy in ("equal", "early") for case in ("cross", "control", "short")
    ]
    assert experiment.evidence(rows, repeats=1)
    if wrong == "crossed":
        rows[0]["outcome"] = "ok"
    elif wrong == "control":
        rows[1]["outcome"] = "ReadError"
    elif wrong == "reconnect":
        rows[3]["fresh"] = False
    else:
        rows[3]["attempts"] = 2
    assert not experiment.evidence(rows, repeats=1)


@pytest.mark.asyncio
async def test_only_selected_lab_transport_retires_early(monkeypatch):
    import httpx

    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "11223")
    monkeypatch.syspath_prepend(str(LAB))
    observed = importlib.import_module("observe_engine")
    callbacks = []
    async with observed.observed_transport(register=callbacks.append) as chosen, httpx.AsyncHTTPTransport() as control:
        assert len(callbacks) == 1
        assert chosen._pool._keepalive_expiry == 4.0
        assert chosen._pool._retries == 0
        assert control._pool._keepalive_expiry == 5.0


@pytest.mark.asyncio
async def test_all_producers_share_a_finite_pool_and_account_for_cancelled_tails(flow):
    meter = flow.ProducerMeter()
    readers = [asyncio.StreamReader() for _ in range(64)]
    owners = [meter.open(reader) for reader in readers]
    for window in owners:
        window.charge(CHUNK)
        window.charge(CHUNK)
    assert meter.open(asyncio.StreamReader()) is None
    assert meter.active == meter.peak_active == 64
    assert meter.live_bytes == meter.peak_bytes == 64 * 2 * CHUNK
    assert meter.peak_owner_bytes == 2 * CHUNK
    assert meter.refused == 1
    paused = asyncio.create_task(owners[0].reserve(1))
    await asyncio.sleep(0)
    assert meter.waiting == meter.peak_waiting == 1
    readers[0].feed_data(struct.pack("!Q", CHUNK))
    await asyncio.wait_for(paused, 1)
    assert meter.live_bytes == meter.peak_bytes - CHUNK
    assert meter.waiting == 0
    for window in owners:
        window.close()
        assert window.reader is None
    assert meter.active == meter.live_bytes == 0
    assert meter.returned_bytes == CHUNK
    assert meter.sent_bytes == meter.returned_bytes + meter.retired_bytes
    extra = meter.open(asyncio.StreamReader())
    assert extra is not None
    extra.close()
    assert meter.opened == meter.closed == 65


@pytest.mark.asyncio
async def test_cancelled_credit_wait_is_released_before_lifespan_receipt(flow, tmp_path):
    async def app(scope, receive, send):
        assert scope["type"] == "lifespan"

    adapter = flow.CreditedApp(app, tmp_path)
    owner = adapter.meter.open(asyncio.StreamReader())
    owner.charge(CHUNK)
    owner.charge(CHUNK)
    task = asyncio.create_task(owner.reserve(1))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    owner.close()
    await adapter({"type": "lifespan"}, None, None)
    saved = json.loads((tmp_path / "producer.json").read_text())
    assert saved["active"] == saved["waiting"] == saved["live_bytes"] == 0
    assert saved["peak_active"] == saved["peak_waiting"] == 1
    assert saved["retired_bytes"] == 2 * CHUNK
    assert all(type(v) is int for v in saved.values())


def test_mixed_writers_cannot_truncate_remaining_provider_evidence(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(LAB.parent))
    verifier = importlib.import_module("verify_http3_resource_policy")
    first = 'app-engine buffers {"provider":"quic","time_ns":1,"gauges":{}}'
    second = 'app-engine buffers {"provider":"tls","time_ns":2,"gauges":{}}'
    output = tmp_path / "saved.jsonl"
    with pytest.raises(ValueError):
        verifier.save_provider_rows([first + second, "unrelated log", first, second], output)
    assert [json.loads(line)["provider"] for line in output.read_text().splitlines()] == ["quic", "tls"]


def test_private_observer_has_an_independent_output(monkeypatch, tmp_path):
    import io

    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "11223")
    monkeypatch.syspath_prepend(str(LAB))
    observer = importlib.import_module("observe_engine")
    output = io.StringIO()
    observer.Staging(output).report()
    assert output.getvalue().startswith(observer.PREFIX)
    assert output.getvalue().count("\n") == 1


@pytest.mark.asyncio
async def test_control_reinstates_exact_httpx_expiry_for_only_the_timed_lab(monkeypatch):
    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "11223")
    monkeypatch.syspath_prepend(str(LAB))
    observer = importlib.import_module("observe_engine")
    async with observer.observed_transport(register=lambda _: None, equal_expiry=True) as control:
        assert control._pool._keepalive_expiry == 5.0
        assert control._pool._retries == 0
