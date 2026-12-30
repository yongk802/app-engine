"""Q-R03 H3 local-close checks with scripted pipes only."""
import asyncio
import json
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_h3_reconnect
    return verify_transport_h3_reconnect


def pipe(*messages):
    source = asyncio.StreamReader()
    source.feed_data(b"".join(messages))
    source.feed_eof()
    return source


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [b'{"first":true}\n', b'{"first":0}\n', b'{"first":1,"first":1}\n',
                                 b'{"first":2,"extra":1}\n', b'{"first":129999999999}\n', b'{"first":1}'])
async def test_exact_bounded_count_markers(lab, bad):
    assert await lab.counts(pipe(b'{"first":35}\n'), "first") == {"first": 35}
    with pytest.raises(lab.CheckFailed):
        await lab.counts(pipe(bad), "first")


def diagnostics():
    hop = {"version": "TLS1.3", "alpn": "h3", "group": "X25519MLKEM768",
           "cipher": "TLS_AES_128_GCM_SHA256", "resumed": False}
    edge = {"schema": "app-engine.edge.diagnostics.v1", "completed": 18,
            "protocols": {"http/1.1": 16, "h2": 0, "h3": 2, "unknown": 0},
            "pressure": {"connections": {"active": 0}, "exchanges": {"active": 0}}, "traces": []}
    traces = []
    for n, outcome, result, size in ((1, "cancelled", "peer_lost", 35), (2, "ok", "terminal_send_returned", 21)):
        key = str(n) * 32
        edge["traces"].append({"request_id": key, "protocol": "h3", "duration_us": 100,
                               "connection_id": n, "stream_ordinal": 1, "outcome": outcome,
                               "frontend": hop.copy(), "backhaul": dict(hop, alpn="http/1.1")})
        traces.append({"request_id": key, "route": "/api/app-engine/*", "ingress": "edge",
                       "status": 200, "outcome": result, "raised": False, "request_bytes": 0, "response_bytes": size})
    return traces, edge


def test_distinct_verified_connections_and_exact_dispatch_counts(lab):
    traces, edge = diagnostics()
    assert lab.correlate(traces, edge, 35, 21) == "peer_lost"
    for edit in (
        lambda t, e: e["traces"][1].update(connection_id=1),
        lambda t, e: e["traces"][1].update(stream_ordinal=2),
        lambda t, e: e["traces"][0].update(outcome="ok"),
        lambda t, e: e["traces"][0]["frontend"].update(resumed=True),
        lambda t, e: e["traces"][0]["backhaul"].update(alpn="h3"),
        lambda t, e: e["protocols"].update(h3=3),
        lambda t, e: e["protocols"].update(h2=1),
        lambda t, e: t[0].update(response_bytes=34),
        lambda t, e: t[1].update(response_bytes=20),
        lambda t, e: t[0].update(response_bytes=lab.BODY_SIZE),
        lambda t, e: t[0].update(outcome="terminal_send_returned"),
        lambda t, e: t[0].update(request_id="a" * 32),
        lambda t, e: t[1].update(raised=True),
        lambda t, e: t[1].update(status=403),
    ):
        traces, edge = diagnostics()
        edit(traces, edge)
        with pytest.raises(lab.CheckFailed):
            lab.correlate(traces, edge, 35, 21)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["", "inactive", "complete", "early_cancel", "multiple_denials", "extra",
                                    "wrong_length", "reused", "stderr", "nonzero"])
async def test_h3_client_close_and_restore_are_ordered_on_one_lease(lab, monkeypatch, fault):
    ticks = iter(range(2, 20))
    monkeypatch.setattr(lab, "now", lambda: next(ticks))
    commands = []
    session, probe = {"session_id": "1" * 32}, "2" * 32

    async def get(path, headers):
        assert path.endswith("probe/" + probe) and commands == []
        return SimpleNamespace(json=lambda: {"state": "completed" if fault == "inactive" else "streaming",
                                             "observed_ns": 1, "event_count": 1})

    async def wait_for_probe(lease, token):
        assert commands == [b"cut\n"] and lease == session and token == probe
        return {"state": "cancelled", "observed_ns": 1 if fault == "early_cancel" else 5, "event_count": 1}

    async def wait():
        return int(fault == "nonzero")

    suite = SimpleNamespace(client=SimpleNamespace(get=get), checked=lambda result, *_: result,
                            wait_for_probe=wait_for_probe, app_headers={})
    stdin = SimpleNamespace(write=commands.append, drain=lambda: asyncio.sleep(0), close=lambda: None)
    prefix = lab.BODY_SIZE if fault == "complete" else lab.FIRST_BYTES
    lines = [
        {"first": lab.FIRST_BYTES}, {"lost": prefix}, {"denied": 2 if fault == "multiple_denials" else 1},
        {"connections": 1 if fault == "reused" else 2, "health": 24 if fault == "wrong_length" else 21},
    ]
    output = b"".join(json.dumps(v, separators=(",", ":")).encode() + b"\n" for v in lines)
    process = SimpleNamespace(stdin=stdin, stdout=pipe(output, b"extra" if fault == "extra" else b""),
                              stderr=pipe(b"unexpected" if fault == "stderr" else b""), wait=wait, returncode=None)
    report, times = {}, {"started": 1}
    trial = lab.trial(process, suite, session, 222, probe, report, times)
    if fault:
        with pytest.raises(lab.CheckFailed):
            await trial
        if fault in ("complete", "multiple_denials", "early_cancel", "inactive"):
            assert b"restore\n" not in commands
        return
    await trial
    assert commands == [b"cut\n", b"restore\n"]
    assert list(times) == list(lab.previous.ORDER[:-2])
    assert report["reconnect_ns"] == lab.previous.timing(dict(times, release=14, cleaned=15))["reconnect_ns"]
    assert report["client_prefix_bytes"] == 35 and report["upstream"] == "cancelled"
    assert report["denied_dials"] == 1 and report["health_bytes"] == 21
    assert all(v not in json.dumps(report) for v in (session["session_id"], probe, "222"))


@pytest.mark.asyncio
async def test_interrupt_during_startup_still_joins_client(lab, monkeypatch):
    actions = []

    @contextmanager
    def defer():
        yield
        if actions == ["created"]:
            raise SystemExit(143)

    async def create(*args, **kwargs):
        assert args == ("client", "--h3-reconnect")
        actions.append("created")
        return SimpleNamespace(returncode=None, kill=lambda: actions.append("killed"), communicate=join)

    async def join():
        actions.append("joined")

    monkeypatch.setattr(lab.drain, "defer_interrupts", defer)
    monkeypatch.setattr(lab.asyncio, "create_subprocess_exec", create)
    with pytest.raises(SystemExit):
        async with lab.client(None, "client", {}):
            pytest.fail("unreaped client")
    assert actions == ["created", "killed", "joined"]


@pytest.mark.parametrize("fault", ["preflight", "drift", "interrupt"])
def test_failed_trials_never_pass_or_expose_details(lab, monkeypatch, fault):
    def inputs(options):
        if fault == "preflight":
            raise lab.CheckFailed("private-detail")
        return next(revisions)

    def run(options, report):
        if fault == "interrupt":
            raise KeyboardInterrupt("private-detail")

    revisions = iter(({"source": "1"*40}, {"source": "2"*40}))
    monkeypatch.setattr(lab.sys, "platform", "linux")
    monkeypatch.setattr(lab.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(lab.cancel, "checked_inputs", inputs)
    monkeypatch.setattr(lab, "run", run)
    report = lab.measure(None)
    assert report["status"] == ("BLOCKED" if fault == "preflight" else "FAIL")
    assert report["go_default"] is report["network_lab_credit"] is report["migration_credit"] is False
    assert report["release"] == "BLOCKED" and "private-detail" not in json.dumps(report)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["", "generation", "live_child", "pending_cancel"])
async def test_generation_and_cancellation_precede_release(lab, monkeypatch, fault):
    session = {"session_id": "1" * 32, "launch_id": "2" * 32}
    events = []
    groups, hidden, report, times = [], [], {}, {}

    class Suite:
        admin_headers = {"X-Admin": "discard-this-value"}

        async def setup_approval(self):
            return {"approved_status": 204, "unapproved_status": 409}

        async def open_session(self):
            return session, 0

        async def child_pid(self, current):
            assert current is session
            return 222

        async def release_sessions(self, sessions, child):
            assert sessions == [session] and child == 222
            assert events == ["ledger", "cancelled", "restored", "ledger"]
            events.append("release")
            return {"closed_sessions": 1, "launch_state": "stopped", "active_launches": 0,
                    "child_exited": fault != "live_child"}

    @asynccontextmanager
    async def dummy(*args, **kwargs):
        yield None

    async def trial(process, suite, current, child, probe, report, times):
        assert current is session and child == 222 and probe in hidden
        if fault == "pending_cancel":
            raise lab.CheckFailed("pending")
        events.extend(["cancelled", "restored"])

    def ledger(root, owner):
        events.append("ledger")
        return b"changed" if fault == "generation" and len(events) > 1 else b"same"

    monkeypatch.setattr(lab.ssl, "create_default_context", lambda **kw: True)
    monkeypatch.setattr(lab.httpx, "AsyncClient", dummy)
    monkeypatch.setattr(lab.managed, "ManagedBenchmark", lambda *args: Suite())
    monkeypatch.setattr(lab.drain, "owned_groups", lambda root, owner, child, edge: (owner, child))
    monkeypatch.setattr(lab.drain.diagnostics, "owned_ledger", ledger)
    monkeypatch.setattr(lab, "client", dummy)
    monkeypatch.setattr(lab, "trial", trial)
    monkeypatch.setattr(lab, "Path", lambda _: SimpleNamespace(read_text=lambda: "fixture-only"))
    exercise = lab.exercise(None, SimpleNamespace(pid=111), 55555, None, None, groups, hidden, report, times)
    if fault:
        with pytest.raises(lab.CheckFailed):
            await exercise
        assert ("release" in events) == (fault == "live_child")
        return
    await exercise
    assert report["same_child"] is report["lease_invalidated"] is report["child_exited"] is True
    assert groups == [111, 222] and events[-1] == "release"
    assert not any(secret in json.dumps(report) for secret in hidden)
