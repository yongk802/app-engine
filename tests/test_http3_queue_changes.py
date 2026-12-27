"""Conservation and cross-checks for the opt-in private queue observer."""
import importlib
import os
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
LAB = SCRIPTS/"http3-buffer-lab"


@pytest.fixture
def q(monkeypatch):
    for folder in (SCRIPTS, LAB, LAB/"isolated"):
        monkeypatch.syspath_prepend(str(folder))
    return importlib.import_module("queue_changes")


@pytest.fixture
def table(q, tmp_path):
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as table:
        yield table


def test_fixed_private_table_never_exports_association_tags(q, table, tmp_path):
    token = b"0123456789abcdef"
    with q.Table(tmp_path) as other:
        other.app("open", token, 0, 0, 1)
        other.app("move", token, 100, 0, 101)
        snapshot = q.describe(table.capture())
        assert snapshot["unmatched"] == [0, 1]
        assert snapshot["slots"] == [[0, 0, 0, 100, 0, 0, 0]]
        assert token.decode() not in str(snapshot) and token.hex() not in str(snapshot)
        other.app("move", token, 100, 160, 102)
        other.app("move", token, 100, 0, 103)
        other.app("close", token, 0, 0, 104)
    row = q.describe(table.capture())
    assert row["steps"] == 5 and row["versions"] == [0, 104, 0, 0, 0]
    assert row["peak"] == [100, 100]
    assert row["gauges"][2] == [0, 0, 2, 100, 100, 100, 100]
    assert row["gauges"][3] == [0, 0, 2, 160, 160, 160, 160]
    assert row["opens"] == [0, 0, 1, 1]
    assert row["slots"] == []
    assert (tmp_path/q.FILE).stat().st_size == q.SIZE


def test_a_return_to_the_same_level_between_samples_is_a_change(q, table):
    before = table.capture()
    table.engine("browser_bio_input", 0, 51, 51, 51, 1)
    table.engine("browser_bio_input", 51, 0, 0, 0, 2)
    after = table.capture()
    assert q.describe(before)["versions"] != q.describe(after)["versions"]
    assert q.describe(after)["gauges"][q.INDEX["browser_bio_input"]] == [0, 0, 2, 51, 51, 51, 51]


def test_readers_never_block_or_relabel_a_partial_update(q, table, tmp_path):
    with q.Table(tmp_path) as reader:
        with table.write():
            assert reader.capture() is None
        with pytest.raises(ValueError):
            table.engine("browser_tls_total", 0, 1, 2, 1, 1)
        with pytest.raises(ValueError):
            reader.capture()


def test_no_unbounded_slots_unmatched_removals_or_invalid_queue_sizes(q, table):
    def tag(n):
        return n.to_bytes(16, "little")
    for n in range(1, 65):
        table.app("open", tag(n), 0, 0, n)
    assert len(q.describe(table.capture())["slots"]) == 64
    with pytest.raises(ValueError):
        table.app("open", tag(65), 0, 0, 65)


@pytest.mark.parametrize("action", ["close", "move", "other"])
def test_missing_owner_fails_closed(table, action):
    with pytest.raises(ValueError):
        table.app(action, bytes(range(16)), 0, 0, 1)


def test_symlink_or_world_readable_table_cannot_join(q, table, tmp_path):
    path = tmp_path/q.FILE
    path.chmod(0o644)
    with pytest.raises(ValueError):
        q.Table(tmp_path)
    saved = path.with_suffix(".bak")
    path.rename(saved)
    saved.chmod(0o600)
    path.symlink_to(saved)
    with pytest.raises(OSError):
        q.Table(tmp_path)
    if os.name == "posix":
        tmp_path.chmod(0o755)
        with pytest.raises(ValueError):
            q.Table(tmp_path)


def test_overlay_needs_a_complete_preexisting_joint_measurement(q):
    overlay = importlib.import_module("changes_overlay")
    with pytest.raises(ValueError):
        overlay.meter("unrecognized version")
    with pytest.raises(ValueError):
        overlay.edge("no credit slots")
    builder = importlib.import_module("build_overlay")
    with pytest.raises(ValueError):
        builder.create_overlay(Path("."), changes=True)


def test_engine_update_accounts_for_owner_reduction_without_an_export(q, table, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "7777")
    wrapper = importlib.import_module("observe_engine")
    staging = wrapper.Staging()
    staging.changes = table
    one, two = object(), object()
    field = "browser_tls_total"
    staging.update(one, {field: 500})
    staging.update(two, {field: 400})
    staging.clear(one)
    row = q.describe(table.capture())
    assert row["gauges"][q.INDEX[field]] == [400, 400, 3, 900, 500, 900, 500]
    staging.clear(two)
    assert q.describe(table.capture())["versions"][4] == staging.version == 4


def test_credit_shifts_and_release_do_not_leave_a_live_slot(q, table):
    import asyncio

    credit = importlib.import_module("credited_app")
    joint = importlib.import_module("joint_probe")
    monitor = joint.Producer.__new__(joint.Producer)
    monitor.live, monitor.queues, monitor.changes = {}, None, table
    meter = monitor.meter = credit.ProducerMeter()

    async def exercise():
        reader = asyncio.StreamReader()
        window = meter.open(reader)
        upload = credit.UploadReceiver(None, None, meter)
        monitor.attach(window, b"a"*32, upload)
        window.charge(16384)
        reader.feed_data(credit.ACK.pack(16384))
        await window.finish()
        window.charge(9)
        monitor.detach(window)
        window.close()

    asyncio.run(exercise())
    row = q.describe(table.capture())
    assert row["gauges"][2] == [0, 0, 4, 16393, 16393, 16384, 16384]
    assert row["versions"][1] == 2+16393+16384
    assert not row["slots"]


def test_changes_require_the_fixed_isolated_profile(q):
    import argparse

    run = importlib.import_module("verify_http3_resource_policy")
    parser = argparse.ArgumentParser()
    base = {"queue_changes": True, "dispatch": "private", "direct_scan": False, "cancel_repetitions": 0,
                "joint": True, "backpressure": True, "live_buffers": True, "tcp_unsent": True, "loss_every": 200}
    run.validate_dedicated_options(argparse.Namespace(**base), parser)
    for bad in ({"dispatch": "private-control"}, {"dispatch": None}, {"loss_every": 100},
                {"direct_scan": True}, {"cancel_repetitions": 1}, {"joint": False}):
        with pytest.raises(SystemExit):
            run.validate_dedicated_options(argparse.Namespace(**(base | bad)), parser)


def test_scan_captures_even_short_lived_changes_but_keeps_old_fences(q, table, tmp_path, monkeypatch):
    joint = importlib.import_module("joint_probe")
    monkeypatch.setattr(joint, "network_counters", dict)
    folder = tmp_path / "joint"
    folder.mkdir(mode=0o700)
    # AF_UNIX path lengths vary by platform. This check doesn't need a live peer.
    reader = joint.Reader.__new__(joint.Reader)
    reader.seq, reader.changes = 2, table
    other = {"adapter": {"versions": [0, 0], "slots": [], "unmatched": [0, 0]},
             "engine": {}, "tls": {}, "quic": {}}
    reader.group = lambda: other
    reader.direct_scan = lambda hops: {}
    table.engine("browser_tls_total", 0, 8, 8, 8, 1)
    table.engine("browser_tls_total", 8, 0, 0, 0, 2)
    assert reader.scan({}, 0)["changes"]["steps"] == 2
    with q.Table(tmp_path) as another, another.write():
        assert reader.scan({}, 0)["changes"] is None
    reader.changes = None
    assert "changes" not in reader.scan({}, 0)


def test_finalize_saves_a_clean_anonymous_receipt(q, tmp_path):
    import json
    from types import SimpleNamespace

    vm = importlib.import_module("dispatch_vm")
    tmp_path.chmod(0o700)
    (tmp_path/"dispatch").mkdir()
    (tmp_path/"out").mkdir()
    args = SimpleNamespace(queue_changes=True, dispatch="private", dispatch_root=tmp_path/"dispatch",
                           out=tmp_path/"out")
    report = {}
    vm.begin_changes(args, tmp_path, report)
    (args.dispatch_root/"queue-probe.json").write_text(json.dumps({"callbacks": 3}))
    (args.dispatch_root/"queue-kernel.jsonl").write_text("{}\n")
    vm.end_changes(args, report, complete=True)
    assert report["queue_changes"]["final"]["steps"] == 0
    assert report["queue_changes"]["probe"]["callbacks"] == 3
    assert (args.out/"queue-kernel.jsonl").read_text() == "{}\n"
    assert not (args.out/q.FILE).exists()


def test_kernel_read_requires_consistent_independent_counters(q):
    kernel = importlib.import_module("queue_kernel")
    # TCP state, cumulative received, unread, notsent, total send, tcp_info notsent.
    row = [1, 6000, 1000, 14, 20, 14]
    assert kernel.status([row]*3, 5000) == "ok"
    assert kernel.status([row]*3, 4999) == "disagree"
    for i in (2, 3, 4, 5):
        bad = row.copy()
        bad[i] += 1
        assert kernel.status([row, bad, row], 5000) == "disagree"
    for i in (0, 1):
        moving = row.copy()
        moving[i] += 1
        assert kernel.status([row, moving, row], 5000) == "moving"


def test_anyio_remainders_are_counted_once_on_the_wire_and_drained(q, table):
    kernel = importlib.import_module("queue_kernel")
    pending = kernel.Pending(table)
    owner = kernel.ManagedQueue(pending)
    owner.append(b"x"*60)
    delivered = owner.popleft()
    owner.appendleft(delivered[18:])
    owner.append(b"y"*10)
    assert owner.delivered == 70
    assert owner.popleft() == b"x"*42
    assert owner.popleft() == b"y"*10
    state = q.describe(table.capture())
    read = state["gauges"][q.INDEX["managed_read_queue"]]
    assert read == [0, 0, 6, 112, 112, 60, 60]
    assert state["managed"] == 6
    assert not pending.live


def test_bad_or_stale_socket_evidence_is_not_accepted(q):
    kernel = importlib.import_module("queue_kernel")
    import struct

    key = bytes(range(36))
    data = struct.pack("=BB2x", 2, 1) + key + bytes(32)
    with pytest.raises(ValueError):
        kernel.exact_data(data, key)
    with pytest.raises(ValueError):
        kernel.exact_data(data, bytes(36))
    with pytest.raises(ValueError):
        kernel.exact_data(b"broken", key)


def test_event_read_rules_out_fill_and_drain_during_kernel_read(q, table, tmp_path, monkeypatch):
    import io
    import json

    kernel = importlib.import_module("queue_kernel")
    row = [1, 73, 23, 0, 0, 0]
    probe = kernel.Probe.__new__(kernel.Probe)
    probe.events = io.StringIO()
    probe.reader = object()
    probe.count = 0
    monkeypatch.setattr(kernel, "direct", lambda sock: row)
    monkeypatch.setattr(kernel, "key_for", lambda sock: object())

    def moving(reader, key, seq):
        table.engine("browser_tls_total", 0, 1, 1, 1, 1)
        table.engine("browser_tls_total", 1, 0, 0, 0, 2)
        return row

    monkeypatch.setattr(kernel, "exact", moving)
    with q.Table(tmp_path) as reader:
        probe.changes = reader
        probe.sample(None, 50)
        monkeypatch.setattr(kernel, "exact", lambda *args: row)
        probe.sample(None, 50)
        with table.write():
            probe.sample(None, 50)
    busy, good, contended = map(json.loads, probe.events.getvalue().splitlines())
    assert [busy["state"]["steps"], busy["end"], busy["same"]] == [0, 2, False]
    assert good["state"]["steps"] == good["end"] == 2 and good["same"]
    assert contended["state"] is contended["end"] is None
    assert not contended["same"]


def test_every_managed_read_checks_wire_delivery_and_flags_races(q, monkeypatch):
    kernel = importlib.import_module("queue_kernel")
    from types import SimpleNamespace

    class Socket:
        def getsockopt(self, *args):
            return self.raw

    sock = Socket()
    sock.raw = bytearray(256)
    sock.raw[0] = sock.raw[kernel.RECEIVED] = 1
    monkeypatch.setattr(kernel.socket, "TCP_INFO", 11, raising=False)
    ticks = SimpleNamespace(delivered=0)
    monkeypatch.setattr(kernel, "ioctl", lambda *args: 1)
    assert kernel.conservation(sock, ticks) == ("ok", 1)
    ticks.delivered = 1
    assert kernel.conservation(sock, ticks) == ("disagree", 1)
    sock.raw[0] = 8
    assert kernel.conservation(sock, ticks) == ("moving", 1)


def test_selector_drains_and_sample_failures_never_hide_payload(q, table, monkeypatch):
    from asyncio import selector_events
    from types import SimpleNamespace

    class Fake:
        def _read_ready(self):
            self.reads += 1

    kernel = importlib.import_module("queue_kernel")
    monkeypatch.setattr(selector_events, "_SelectorSocketTransport", Fake)
    probe = kernel.Probe.__new__(kernel.Probe)
    probe.pending = kernel.Pending(table)
    probe.failures = kernel.Counter()
    kernel.install_selector(probe, lambda t: None)
    transport = Fake()
    transport._conn_lost, transport._sock, transport.reads = False, None, 0
    transport._lab_managed = SimpleNamespace(owner=object())
    transport._buffer_size = 123
    transport._buffer_size = 14
    transport._read_ready()
    assert transport.reads == 1 and sum(probe.failures.values()) == 2
    transport._buffer_size = 0
    state = q.describe(table.capture())
    name = q.INDEX["managed_selector_write"]
    assert state["gauges"][name] == [0, 0, 3, 123, 123, 123, 123]


def test_ssl_reads_report_each_bio_change_even_inside_a_read_loop(q, monkeypatch):
    import ssl
    from asyncio import sslproto

    class Record:
        def read(self):
            self.live -= 10
            return self.live

    class FakeProtocol:
        def __init__(self):
            self._sslobj = Record()
            self._sslobj.live = 20

    kernel = importlib.import_module("queue_kernel")
    monkeypatch.setattr(ssl, "SSLObject", Record)
    monkeypatch.setattr(sslproto, "SSLProtocol", FakeProtocol)
    seen = []
    kernel.install_bio(lambda obj: seen.append(obj._sslobj.live), methods=("read",))
    protocol = FakeProtocol()
    assert protocol._sslobj.read() == 10
    assert protocol._sslobj.read() == 0
    assert seen == [20, 10, 10, 0]
