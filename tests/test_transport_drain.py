"""Offline Q-R03 evidence checks. No process, network or managed launch."""
import asyncio
import hashlib
import json
import signal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def drain(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_drain

    return verify_transport_drain


def test_schedule_matches_frozen_sources(drain):
    for name, digest in drain.FROZEN.items():
        path = drain.ROOT / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    timing = json.loads((drain.ROOT / "docs/transport/acceptance-gates.v1.json").read_text())["timing"]
    assert drain.DRAIN == timing["ready_to_drain_finite_stream_seconds_max"] * drain.SECOND
    assert drain.CLEANUP == timing["owned_resource_cleanup_seconds_max"] * drain.SECOND
    assert list(drain.PROFILES.values()) == ["1.1", "1.1", "1.1", "2", "3"]


@pytest.mark.asyncio
async def test_profile_matches_every_real_fixture_frame(drain, monkeypatch):
    import transport_benchmark_app as fixture

    async def sleep(seconds):
        assert seconds == 0.04

    monkeypatch.setattr(fixture, "asyncio", SimpleNamespace(sleep=sleep))
    expected = [frame.encode() async for frame in fixture.event_body(24, 40, 8192, None)]
    assert expected == list(drain.FRAMES)
    assert drain.BODY_SIZE == sum(map(len, expected))


def test_only_numeric_loopback_and_valid_session_on_private_pipe(drain):
    session = {"session_id": "a" * 32}
    recipe = drain.reader_config(7777, "/private/ca.pem", session, "b" * 32, "3")
    assert b'https://127.0.0.1:7777/api/app-engine/sessions/' in recipe
    assert b"Host: transport-managed.localhost:7777" in recipe
    assert b"cacert" in recipe and b"count=24&interval_ms=40&event_bytes=8192" in recipe
    assert b"admin" not in recipe.lower()
    with pytest.raises(drain.CheckFailed):
        drain.reader_config(7777, None, session, "b" * 32, "3")
    with pytest.raises(drain.CheckFailed):
        drain.reader_config(7777, "ca", {"session_id": "x\ninsecure"}, "b" * 32, "2")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["valid", "protocol", "status", "type", "first", "truncated", "order",
                                    "duplicate", "payload", "extra", "eof", "certificate", "exit"])
async def test_delivery_requires_exact_sse_bytes_and_client_completion(drain, change):
    header = b"HTTP/3 200 \r\ncontent-type: text/event-stream; charset=utf-8\r\n\r\n"
    frames = list(drain.FRAMES)
    trailer = b"200 3 0"
    if change == "protocol":
        header = header.replace(b"HTTP/3", b"HTTP/2")
    if change == "status":
        header = header.replace(b"200", b"301")
    if change == "type":
        header = header.replace(b"text/event-stream", b"text/plain")
    if change == "first":
        frames[0] = frames[0][:-1]
    if change == "truncated":
        frames.pop()
    if change == "order":
        frames[2], frames[3] = frames[3], frames[2]
    if change == "duplicate":
        frames[5] = frames[4]
    if change == "payload":
        frames[-1] = frames[-1].replace(b"xxx", b"xyz", 1)
    if change == "extra":
        frames.append(frames[-1])
    if change == "eof":
        trailer += b"!"
    if change == "certificate":
        trailer = b"200 3 1"

    async def wait():
        return 1 if change == "exit" else 0

    reader = asyncio.StreamReader()
    reader.feed_data(header + b"".join(frames) + trailer)
    reader.feed_eof()
    client = SimpleNamespace(stdout=reader, wait=wait)

    async def receive():
        first = await drain.first_frame(reader, "3")
        return await drain.finish_stream(client, "3", first)

    if change == "valid":
        result = await receive()
        assert result["events"] == 24 and result["bytes"] == drain.BODY_SIZE
        assert result["sha256"] == hashlib.sha256(b"".join(frames)).hexdigest()
    else:
        with pytest.raises((drain.CheckFailed, asyncio.IncompleteReadError)):
            await receive()


def test_only_signal_an_active_stream_with_time_remaining(drain, monkeypatch):
    engine = SimpleNamespace(poll=lambda: None, terminate=Mock())
    transfer = SimpleNamespace(returncode=None)
    observed = {"event_count": 1, "state": "streaming", "observed_ns": 20}
    monkeypatch.setattr(drain, "time", SimpleNamespace(monotonic_ns=lambda: 40))
    for invalid in ({"event_count": 0}, {"event_count": True}, {"event_count": 24},
                    {"observed_ns": 9}, {"observed_ns": 41}, {"state": "cancelled"}, {"state": "completed"}):
        with pytest.raises(drain.CheckFailed):
            drain.request_shutdown(engine, transfer, observed | invalid, 10, 30)
    transfer.returncode = 0
    with pytest.raises(drain.CheckFailed):
        drain.request_shutdown(engine, transfer, observed, 10, 30)
    transfer.returncode = None
    monkeypatch.setattr(drain.time, "monotonic_ns", lambda: drain.SECOND)
    with pytest.raises(drain.CheckFailed, match="late"):
        drain.request_shutdown(engine, transfer, observed, 10, 30)
    engine.terminate.assert_not_called()
    ticks = iter([37, 40, 43])
    monkeypatch.setattr(drain.time, "monotonic_ns", lambda: next(ticks))
    start, row = drain.request_shutdown(engine, transfer, observed, 10, 30)
    assert start == 40 and row["sent_ns"] == 3 and row["first_ns"] == -10
    assert row["upstream_ns"] == -20 and row["emitted_when_probed"] == 1
    engine.terminate.assert_called_once_with()


def test_no_independent_exit_or_cleanup_deadlines(drain, monkeypatch):
    ticks = SimpleNamespace(monotonic_ns=lambda: drain.DRAIN, sleep=lambda _: None)
    monkeypatch.setattr(drain, "time", ticks)
    engine = SimpleNamespace(poll=lambda: 0, returncode=0)
    monkeypatch.setattr(drain, "gone", lambda group: group == 11)
    with pytest.raises(drain.CheckFailed, match="deadline"):
        drain.await_exits(engine, (11, 12), 0, True)
    monkeypatch.setattr(drain, "gone", lambda group: True)
    engine.returncode = -signal.SIGTERM
    assert drain.await_exits(engine, (11, 12), 0, False) == drain.DRAIN
    with pytest.raises(drain.CheckFailed, match="abnormal"):
        drain.await_exits(engine, (11, 12), 0, True)
    row = dict(sent_ns=1, later_events_ns=list(range(2, 25)), client_eof_ns=1000,
               drain_ns=drain.DRAIN, cleanup_ns=drain.CLEANUP)
    drain.check_times(row)
    for bad in ({"cleanup_ns": drain.CLEANUP+1}, {"drain_ns": drain.DRAIN+1},
                {"cleanup_ns": drain.DRAIN-1}, {"client_eof_ns": 10}, {"later_events_ns": list(range(22))}):
        with pytest.raises(drain.CheckFailed):
            drain.check_times(row | bad)


def observations(drain):
    identity = "1" * 32
    engine = {
        "cleanup": {"recovery_attempts": 0, "incomplete_launches": 0},
        "reports": {"active": 0, "failures": 0, "reaped": 0, "completed": 1},
        "by_ingress": {"edge": 1},
        "traces": [{"route": "/api/app-engine/*", "response_bytes": drain.BODY_SIZE, "ingress": "edge",
                    "raised": False, "outcome": "terminal_send_returned", "status": 200, "request_id": identity}],
        "executions": [{"execution": "2" * 32, "event": phase} for phase in ("ready", "stopping", "stopped")],
    }
    pressure = {"active": 0, "peak": 1, "refused": 0, "limit": 32}
    tls = {"version": "TLS1.3", "group": "X25519MLKEM768", "resumed": False, "cipher": "TLS_AES_128_GCM_SHA256"}
    edge = {"schema": "app-engine.edge.diagnostics.v1", "completed": 1,
            "pressure": {"connections": dict(pressure), "exchanges": dict(pressure)},
            "traces": [{"connection_id": 1, "stream_ordinal": 1, "request_id": identity, "outcome": "ok",
                        "protocol": "h3", "frontend": dict(tls, alpn="h3"),
                        "backhaul": dict(tls, alpn="http/1.1"), "duration_us": 2}]}
    resources = dict(connections=dict(pressure), exchanges=dict(pressure),
                     response_buffers_allocated=1, response_buffers_idle=1)
    return engine, edge, [resources]


def test_only_the_correlated_terminal_stream_can_pass(drain):
    engine, edge, resources = observations(drain)
    audit = drain.audit(engine, edge, resources, "edge-h3")
    assert audit["edge_active"] == audit["runtime_active"] == audit["busy_response_buffers"] == 0
    assert audit["frontend_alpn"] == "h3" and "request_id" not in str(audit)
    for prefix in ("frontend", "private"):
        assert audit[prefix + "_version"] == "TLS1.3"
        assert audit[prefix + "_cipher"] == "TLS_AES_128_GCM_SHA256"
        assert audit[prefix + "_resumed"] is False
    with pytest.raises(drain.CheckFailed):
        drain.audit(engine, edge, resources, "edge-h2")
    for target, key, value in (
        (engine["cleanup"], "incomplete_launches", 1), (engine["cleanup"], "recovery_attempts", 1),
        (engine["executions"][1], "execution", "3" * 32), (engine["traces"][0], "outcome", "cancelled"),
        (engine["traces"][0], "response_bytes", 0), (engine["reports"], "active", 1),
        (edge["traces"][0], "request_id", "4" * 32), (edge["traces"][0], "outcome", "error"),
        (edge["traces"][0]["frontend"], "alpn", "h2"), (edge["traces"][0]["backhaul"], "group", "unknown"),
        (edge["traces"][0]["frontend"], "version", "TLS1.2"), (edge["traces"][0]["backhaul"], "resumed", True),
        (edge["traces"][0]["frontend"], "cipher", "unknown"),
        (edge["pressure"]["exchanges"], "active", 1), (resources[0]["connections"], "active", 1),
        (resources[0], "response_buffers_idle", 0),
    ):
        old = target[key]
        target[key] = value
        with pytest.raises(drain.CheckFailed):
            drain.audit(engine, edge, resources, "edge-h3")
        target[key] = old
    with pytest.raises(drain.CheckFailed):
        drain.audit(engine, edge, resources * 2, "edge-h3")


def test_reject_stale_process_identity_before_reading_children(drain, tmp_path, monkeypatch):
    from app_engine import lifecycle

    folder = tmp_path / "state/runtime/processes"
    folder.mkdir(parents=True)
    path = folder / ("a" * 32 + ".json")
    monkeypatch.setattr(lifecycle, "_process_started", lambda pid: "fresh")
    for owner, pid, start in ((22, 20, "fresh"), (21, 20, "stale"), (21, 25, "fresh")):
        path.write_text(json.dumps({"engine": {"pid": owner, "started": "fresh"}, "groups": {str(pid): start}}))
        with pytest.raises(drain.CheckFailed):
            drain.owned_groups(tmp_path, 21, 20, False)
    with pytest.raises(drain.CheckFailed, match="ledger"):
        drain.released(tmp_path, 21, [5555, 7777], False)


def test_private_logs_reject_truncation_leaks_and_bad_stops(drain, tmp_path):
    log = tmp_path / "log"
    for content in (b"a" * 262144, b"private-material", b"Bearer token"):
        log.write_bytes(content)
        with pytest.raises(drain.CheckFailed):
            drain.bounded_log(log, ["private-material"])
    data = (b"Started server process [11]\nApplication startup complete.\n"
            b"Application shutdown complete.\nFinished server process [11]\n")
    drain.uvicorn_exit(data, 11)
    for invalid in (data + data, data + b"ERROR: boom", data.replace(b"[11]", b"[12]"),
                    data.replace(b"Application shutdown complete.", b"")):
        with pytest.raises(drain.CheckFailed):
            drain.uvicorn_exit(invalid, 11)


def test_stop_and_preserve_failure_without_exposing_payload(drain, monkeypatch):
    monkeypatch.setattr(drain, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(drain, "inputs", lambda _: {"revision": "a" * 40})
    called = []

    def run(profile, options, evidence):
        called.append(profile)
        if profile == "asgi":
            raise ValueError("Bearer never-print-this")

    monkeypatch.setattr(drain, "run_profile", run)
    report = drain.measure(None)
    assert called == ["direct", "asgi"] and report["status"] == "FAIL"
    assert [r["status"] for r in report["profiles"].values()] == ["PASS", "FAIL"] + ["NOT TESTED"] * 3
    assert "never-print-this" not in json.dumps(report) and report["go_enabled_by_default"] is False


def test_only_explicit_tcp_refusal_and_udp_rebind_can_confirm_release(drain, monkeypatch, tmp_path):
    import errno
    import socket
    from contextlib import nullcontext

    ports = [7777, 8888, 9999]
    contacted, udp = [], []
    code = errno.ECONNREFUSED

    def connect(address):
        contacted.append(address)
        return code

    def fake_socket(*args):
        if args == (socket.AF_INET, socket.SOCK_DGRAM):
            return nullcontext(SimpleNamespace(bind=udp.append))
        return nullcontext(SimpleNamespace(settimeout=lambda _: None, connect_ex=connect))

    monkeypatch.setattr(drain, "socket", SimpleNamespace(
        socket=fake_socket, AF_INET=socket.AF_INET, SOCK_DGRAM=socket.SOCK_DGRAM))
    data = drain.released(tmp_path, 21, ports, True)
    assert contacted == [("127.0.0.1", port) for port in ports] and udp == [contacted[0]]
    assert data["tcp_refused"] == 3 and data["udp_rebound"] == 1
    for failed_code in (0, errno.ETIMEDOUT, errno.ENETUNREACH):
        code = failed_code
        contacted.clear()
        udp.clear()
        with pytest.raises(drain.CheckFailed, match="TCP release"):
            drain.released(tmp_path, 21, ports, True)
        assert contacted == [("127.0.0.1", port) for port in ports] and udp == [contacted[0]]


@pytest.mark.asyncio
async def test_first_frame_precedes_probe_and_signal_without_secrets_on_argv(drain, monkeypatch, tmp_path):
    trace = []
    session = {"session_id": "3" * 32}
    secret = "4" * 32
    reader = asyncio.StreamReader()
    reader.feed_data(b"HTTP/2 200\r\ncontent-type: text/event-stream\r\n\r\n" + drain.FRAMES[0])

    async def spawn(*args, **kwargs):
        assert "--http2" in args and "--no-buffer" in args and "-q" == args[1]
        assert secret not in str(args) and session["session_id"] not in str(args)
        assert set(kwargs["env"]) == {"HOME", "PATH"}
        return transfer

    def signal_engine():
        trace.append("signal")
        reader.feed_data(b"".join(drain.FRAMES[1:]) + b"200 2 0")
        reader.feed_eof()

    async def wait():
        transfer.returncode = 0
        return 0

    async def get(url, headers):
        assert url.endswith("/probe/" + secret)
        trace.append("probe")
        return SimpleNamespace(json=lambda: {
            "state": "streaming", "event_count": 1, "observed_ns": drain.time.monotonic_ns(),
        })

    async def mark_first(source, version):
        first = await original(source, version)
        trace.append("first")
        return first

    original = drain.first_frame
    monkeypatch.setattr(drain, "first_frame", mark_first)
    monkeypatch.setattr(drain, "secrets", SimpleNamespace(token_hex=lambda _: secret))
    monkeypatch.setattr(drain.asyncio, "create_subprocess_exec", spawn)
    engine = SimpleNamespace(poll=lambda: None, terminate=signal_engine)
    suite = SimpleNamespace(client=SimpleNamespace(get=get), app_headers={}, checked=lambda response, *_: response)
    transfer = SimpleNamespace(stdin=Mock(), stdout=reader, returncode=None, wait=wait)
    evidence = {}
    await drain.stream(tmp_path, engine, "curl", suite, session, 7777, "ca", "2", [], evidence)
    assert trace == ["first", "probe", "signal"]
    assert secret.encode() in transfer.stdin.write.call_args.args[0]
    assert secret not in json.dumps(evidence) and session["session_id"] not in json.dumps(evidence)
    assert evidence["events"] == 24 and evidence["sent_ns"] >= 0


@pytest.mark.parametrize("fault", ["kill_race", "final_wait", "live_owner", "recovery_failure"])
def test_escalation_failure_cannot_bypass_recovery_or_preservation(drain, monkeypatch, tmp_path, fault):
    owner, child = 1111, 2222
    directory = tmp_path / "state/runtime/processes"
    directory.mkdir(parents=True)
    path = directory / ("a" * 32 + ".json")
    content = json.dumps({"engine": {"pid": owner, "started": "earlier"}, "groups": {str(child): "then"}})
    path.write_text(content)
    recovered, waits, kills, receipt = [], [], [], {}
    engine = SimpleNamespace(pid=owner, returncode=None, terminate=Mock())
    engine.poll = lambda: engine.returncode

    def wait(timeout):
        waits.append(timeout)
        if timeout == 2 and fault != "live_owner":
            engine.returncode = 0
            if fault != "final_wait":
                return 0
        raise drain.subprocess.TimeoutExpired("private", timeout)

    def kill(group, sig):
        kills.append((group, sig))
        if fault == "kill_race":
            raise ProcessLookupError

    async def recover(root, pid):
        recovered.append(pid)
        if fault == "recovery_failure":
            raise RuntimeError("private")
        path.unlink()

    def preserve(prefix):
        folder = tmp_path / prefix
        folder.mkdir()
        return str(folder)

    engine.wait = wait
    monkeypatch.setattr(drain, "signal", SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(drain, "os", SimpleNamespace(killpg=kill, getpgid=lambda pid: pid))
    monkeypatch.setattr(drain, "gone", lambda group: not path.exists())
    monkeypatch.setattr(drain, "tempfile", SimpleNamespace(mkdtemp=preserve))
    monkeypatch.setattr(drain.diagnostics, "recover_fixture", recover)
    ticks = iter((0, 5 * drain.SECOND))
    monkeypatch.setattr(drain, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks)))
    if fault == "kill_race":
        drain.emergency_stop(engine, tmp_path, [owner, child], receipt)
    else:
        expected = RuntimeError if fault == "recovery_failure" else drain.subprocess.TimeoutExpired
        with pytest.raises(expected):
            drain.emergency_stop(engine, tmp_path, [owner, child], receipt)
    assert waits == [4, 2] and kills == [(owner, 9)]
    assert recovered == ([] if fault == "live_owner" else [owner])
    assert receipt["owner_reaped"] == (fault != "live_owner")
    assert receipt["groups_gone"] == (fault in ("kill_race", "final_wait"))
    assert receipt["ledger_preserved"] == (fault in ("live_owner", "recovery_failure"))
    if receipt["ledger_preserved"]:
        assert (tmp_path / "app-engine-incomplete-" / path.name).read_text() == content
    assert "earlier" not in json.dumps(receipt)


@pytest.mark.parametrize("lingers", [True, False])
def test_dead_owner_group_is_only_probed_until_deadline(drain, monkeypatch, tmp_path, lingers):
    owner = 1111
    engine = SimpleNamespace(pid=owner, poll=lambda: 0, terminate=Mock())
    probes = []

    def killpg(group, sig):
        probes.append((group, sig))
        if len(probes) == 2 and not lingers:
            raise ProcessLookupError

    ticks = iter((0, drain.SECOND, 5 * drain.SECOND))
    monkeypatch.setattr(drain, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks), sleep=lambda _: None))
    monkeypatch.setattr(drain, "os", SimpleNamespace(killpg=killpg))
    receipt = {}
    if lingers:
        with pytest.raises(drain.CheckFailed, match="unconfirmed"):
            drain.emergency_stop(engine, tmp_path, [owner], receipt)
    else:
        drain.emergency_stop(engine, tmp_path, [owner], receipt)
    assert probes == [(owner, 0)] * 2 and receipt["groups_gone"] == (not lingers)
    engine.terminate.assert_not_called()


@pytest.mark.parametrize("interrupt", ["term", "keyboard", "cancel", "ordinary"])
def test_interruption_and_cleanup_errors_keep_earlier_receipts(drain, monkeypatch, interrupt):
    original = drain.run_profile
    events = []
    handlers = {signal.SIGINT: None, signal.SIGTERM: None}

    def signal_handler(number, handler):
        old = handlers[number]
        handlers[number] = handler
        return old

    def run(profile, options, evidence):
        events.append(profile)
        if profile == "direct":
            evidence["events"] = 24
            return
        original(profile, options, evidence)

    def ready(*args):
        if interrupt == "term":
            drain.managed.terminate_benchmark(signal.SIGTERM, None)
        if interrupt == "keyboard":
            raise KeyboardInterrupt("private")
        if interrupt == "cancel":
            raise asyncio.CancelledError("private")
        raise drain.CheckFailed("original failure")

    def cleanup(engine, root, groups, receipt):
        assert groups == [engine.pid] and root.is_dir()
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        events.append("reaped")
        receipt["groups_gone"] = True
        if interrupt == "ordinary":
            raise RuntimeError("private")

    monkeypatch.setattr(drain, "signal", SimpleNamespace(SIGINT=signal.SIGINT, SIGTERM=signal.SIGTERM,
                                                        signal=signal_handler))
    monkeypatch.setattr(drain, "sys", SimpleNamespace(platform="linux", executable="/synthetic/python"))
    monkeypatch.setattr(drain, "subprocess", SimpleNamespace(Popen=Mock(return_value=SimpleNamespace(pid=1122)),
                                                            DEVNULL=-3, STDOUT=-2))
    monkeypatch.setattr(drain, "inputs", lambda _: {"revision": "a" * 40})
    monkeypatch.setattr(drain.diagnostics.deploy, "free_ports", lambda count: [7878])
    monkeypatch.setattr(drain, "environment", lambda *_: ({}, None))
    monkeypatch.setattr(drain, "run_profile", run)
    monkeypatch.setattr(drain, "ready", ready)
    monkeypatch.setattr(drain, "emergency_stop", cleanup)
    report = drain.measure(SimpleNamespace(edge="edge", curl="curl"))
    assert events == ["direct", "asgi", "reaped"]
    assert report["status"] == "FAIL"
    assert report["reason"] == ("original failure" if interrupt == "ordinary" else "interrupted")
    rows = report["profiles"]
    assert [row["status"] for row in rows.values()] == ["PASS", "FAIL"] + ["NOT TESTED"] * 3
    assert rows["direct"]["evidence"] == {"events": 24}
    cleanup_result = rows["asgi"]["evidence"]["failure_cleanup"]
    assert cleanup_result["groups_gone"]
    assert cleanup_result["error"] == ("RuntimeError" if interrupt == "ordinary" else "SystemExit")
    assert handlers == {signal.SIGINT: None, signal.SIGTERM: None}
    assert "private" not in json.dumps(report) and "1122" not in json.dumps(rows)
