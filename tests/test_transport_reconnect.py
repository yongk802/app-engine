"""Deterministic reconnect checks. No listeners, subprocesses or OS signals."""
import asyncio
import json
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"scripts"))
    import verify_transport_reconnect

    return verify_transport_reconnect


def test_exact_clocks_and_no_late_or_zero_intervals(lab):
    limits = json.loads((lab.drain.ROOT/"docs/transport/acceptance-gates.v1.json").read_text())["timing"]
    ns = 10**9
    assert lab.FRESH == limits["fresh_client_reconnect_after_link_restoration_ms_max"]*10**6
    timeline = {"started": 1, "first": 2, "active": 3, "cut": 4, "lost": 5, "denied": 6,
                "cancelled": 7, "restored": 8, "authorized": 8+2*ns,
                "release": 9+2*ns, "cleaned": 4+limits["owned_resource_cleanup_seconds_max"]*ns}
    result = lab.timing(timeline)
    assert result["reconnect_ns"] == 2*ns and result["cleanup_ns"] == 10*ns
    assert result["offsets_ns"]["cut"] == 0
    report = {}
    with pytest.raises(lab.CheckFailed):
        lab.timing(timeline | {"cleaned": 5+10*ns}, report)
    assert report["cleanup_ns"] == 10*ns+1
    for key, value in (("first", True), ("restored", 4), ("authorized", 8), ("authorized", 9+2*ns),
                       ("cleaned", 5+10*ns), ("cancelled", 15), ("lost", 0)):
        with pytest.raises(lab.CheckFailed):
            lab.timing(timeline | {key: value})


def test_only_active_stream_and_attributable_cancellation(lab):
    active = {"state": "streaming", "event_count": 1, "observed_ns": 3}
    end = {"state": "cancelled", "event_count": 2, "observed_ns": 7}
    assert lab.activity(active, 1, 4) == 1
    assert lab.terminal(end, 1, 4, 10) == 2
    with pytest.raises(lab.CheckFailed):
        lab.activity(active, 1, 1+920_000_000)
    for extra in ({"state": "completed"}, {"event_count": 24}, {"event_count": True}, {"observed_ns": 0}):
        with pytest.raises(lab.CheckFailed):
            lab.activity(active | extra, 1, 4)
        with pytest.raises(lab.CheckFailed):
            lab.terminal(end | extra, 1, 4, 10)
    with pytest.raises(lab.CheckFailed):
        lab.terminal(end, 3, 4, 10)


def test_truncated_transaction_must_be_verified_h2_and_a_prefix(lab):
    trailer = b"\n200 2 0"
    assert lab.interruption(18, trailer) == len(lab.drain.FRAMES[0])
    assert lab.interruption(56, b"data: "+trailer) > len(lab.drain.FRAMES[0])
    for code, data in ((0, trailer), (28, trailer), (92, b"invalid"+trailer), (18, b"\n200 3 0"),
                       (18, b"\n200 2 1"), (18, b"".join(lab.drain.FRAMES[1:])+trailer)):
        with pytest.raises(lab.CheckFailed):
            lab.interruption(code, data)


def test_healthy_same_child_over_verified_new_connection(lab):
    body = b'{"ok":true,"pid":222}'
    assert lab.health(0, body+b"\n200 2 0", 222) == len(body)
    for code, data in ((0, b'{"ok":true,"pid":223}\n200 2 0'), (0, body+b"\n200 1.1 0"),
                       (0, body+b"\n200 2 60"), (0, body+b"\n403 2 0"), (28, body+b"\n200 2 0")):
        with pytest.raises(lab.CheckFailed):
            lab.health(code, data, 222)
    lab.denied(35, b"\n000 0 0")
    for code, data in ((0, b"\n000 0 0"), (28, b"\n000 0 0"), (35, body+b"\n200 2 0")):
        with pytest.raises(lab.CheckFailed):
            lab.denied(code, data)


def test_new_h2_connection_correlates_with_engine_health(lab):
    def row(key, count, outcome):
        return {"request_id": key, "status": 200, "response_bytes": count,
                "outcome": outcome, "route": "/api/app-engine/*", "ingress": "edge"}

    traces = [row("a", 8200, "peer_lost"), row("b", 21, "terminal_send_returned")]
    first = {"protocol": "h2", "connection_id": 1, "stream_ordinal": 1,
             "frontend": {"alpn": "h2"}, "outcome": "cancelled"}
    fresh = dict(first, connection_id=2, outcome="ok")
    assert lab.correlate(traces, {"a": first, "b": fresh}, 21) == "peer_lost"
    for extra in ({"connection_id": 1}, {"outcome": "cancelled"}, {"protocol": "h3"}, {"stream_ordinal": 2}):
        with pytest.raises(lab.CheckFailed):
            lab.correlate(traces, {"a": first, "b": fresh | extra}, 21)
    with pytest.raises(lab.CheckFailed):
        lab.correlate(traces, {"a": first, "b": fresh}, 22)


def test_fixture_control_rejects_other_clients_and_closes_both_ends(lab):
    class End:
        def __init__(self):
            self.closed = False

        def shutdown(self, how):
            self.closed = True

    link = lab.Link(None, 40000)
    for peer in (("192.0.2.1", 50600), ("127.0.0.1", 50000)):
        with pytest.raises(lab.CheckFailed):
            link.admit(peer, 50600)
    link.admit(("127.0.0.1", 50600), 50600)
    ends = End(), End()
    link.active = ends
    link.cut()
    assert all(e.closed for e in ends) and link.down
    with pytest.raises(lab.CheckFailed):
        link.restore()
    link.active = None
    link.admit(("127.0.0.1", 50601), 50601)
    link.restore()
    assert not link.down
    with pytest.raises(lab.CheckFailed):
        link.admit(("127.0.0.1", 50600), 50600)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(143), asyncio.CancelledError(), RuntimeError("secret")])
def test_failed_receipt_never_leaks_or_credits_link(lab, monkeypatch, error):
    monkeypatch.setattr(lab.sys, "platform", "linux")
    monkeypatch.setattr(lab.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(lab.drain, "inputs", lambda _: {"source": "a"*40})

    def fail(options, report):
        raise error

    monkeypatch.setattr(lab, "run", fail)
    report = lab.measure(None)
    assert report["status"] == "FAIL" and report["release"] == "BLOCKED"
    assert report["network_lab_credit"] is False and report["go_default"] is False
    assert "secret" not in json.dumps(report)


@pytest.mark.asyncio
async def test_deferred_startup_interrupt_reaps_the_owned_client(lab, monkeypatch, tmp_path):
    calls = []

    @contextmanager
    def defer():
        yield
        if calls == ["created"]:
            raise SystemExit(143)

    async def communicate():
        calls.append("joined")

    async def create(*args, **kwargs):
        calls.append("created")
        return SimpleNamespace(returncode=None, kill=lambda: calls.append("killed"), communicate=communicate)

    source = SimpleNamespace(bind=lambda address: None, getsockname=lambda: (lab.LOCAL, 55001))
    link = lab.Link(SimpleNamespace(getsockname=lambda: (lab.LOCAL, 55000)), 55555)
    monkeypatch.setattr(lab, "socket", SimpleNamespace(socket=lambda: nullcontext(source)))
    monkeypatch.setattr(lab.drain, "defer_interrupts", defer)
    monkeypatch.setattr(lab.asyncio, "create_subprocess_exec", create)
    with pytest.raises(SystemExit):
        async with link.request("curl", tmp_path, b""):
            pytest.fail("a deferred signal may not enter the exchange")
    assert calls == ["created", "killed", "joined"]


@pytest.mark.asyncio
async def test_three_ordered_attempts_on_one_session_without_any_network(lab, monkeypatch, tmp_path):
    ticks = iter(range(1, 30))
    monkeypatch.setattr(lab, "now", lambda: next(ticks))
    monkeypatch.setattr(lab.drain, "time", SimpleNamespace(monotonic_ns=lab.now))
    calls = []
    session = {"session_id": "1"*32}
    probe = "2"*32
    first = b"HTTP/2 200\r\nContent-Type: text/event-stream; charset=utf-8\r\n\r\n"+lab.drain.FRAMES[0]
    responses = iter(((18, first+lab.TRAILER), (35, b"\n000 0 0"), (0, b'{"ok":true,"pid":222}'+lab.TRAILER)))
    link = lab.Link(None, 45000)

    @asynccontextmanager
    async def request(curl, root, recipe, *, stream=False):
        assert session["session_id"].encode() in recipe
        calls.append((stream, link.down))
        port = 50000+len(calls)
        link.admit((lab.LOCAL, port), port)
        code, body = next(responses)
        reader = asyncio.StreamReader()
        reader.feed_data(body)
        reader.feed_eof()

        async def wait():
            return code

        if stream:
            link.active = [SimpleNamespace(shutdown=lambda how: None)]*2
        yield SimpleNamespace(returncode=None, stdout=reader, wait=wait)
        link.active = None

    async def get(path, headers):
        assert path.endswith(probe)
        return SimpleNamespace(json=lambda: {"state": "streaming", "event_count": 1, "observed_ns": 2})

    async def wait_for_probe(lease, key):
        assert lease == session and key == probe and link.down
        return {"state": "cancelled", "event_count": 1, "observed_ns": 5}

    link.request = request
    suite = SimpleNamespace(client=SimpleNamespace(get=get), app_headers={"Host": "transport-managed.localhost:45000"},
                            checked=lambda data, *_: data, wait_for_probe=wait_for_probe)
    report, times = {}, {}
    await lab.trial(link, suite, session, 222, probe, tmp_path, "ca.pem", "curl", report, times)
    assert calls == [(True, False), (False, True), (False, False)]
    assert list(times) == list(lab.ORDER[:-2]) and report["fresh_status"] == 200
    assert report["upstream"] == "cancelled" and report["interrupted"] == "incomplete"
    assert all(value not in json.dumps(report) for value in (session["session_id"], probe, "222", "ca.pem"))
