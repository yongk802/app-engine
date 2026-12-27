"""The joint lab correlates live readings without retaining association keys."""
import asyncio
import importlib
import json
import socket
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "scripts" / "http3-buffer-lab"


@pytest.fixture
def joint(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.syspath_prepend(str(LAB))
    return importlib.import_module("joint_probe")


def points():
    return {
        "app": {"version": 15, "slots": {"a": [16384, 16384, 0, 0], "b": [32768, 0, 0, 512]},
                "workers": [1, 9072, 18200000]},
        "edge": {"version": 9, "slots": {"a": [2, 0, 16384], "b": [3, 1200, 64]},
                 "tls": {"version": 17, "bytes": {"h2_data_handler": [16384, 16384]}},
                 "quic": {"version": 32, "bytes": {"stream_send_retained": [512, 128]}}},
        "engine": {"version": 3, "bytes": {"browser_tls_total": [24, 13]}},
    }


def test_private_join_uses_the_same_exchange_without_persisting_identifiers(joint):
    groups = points()
    for name in ("app", "edge"):
        slots = groups[name]["slots"]
        slots["never-export-this-key"] = slots.pop("b")
    row = joint.combine(groups)
    assert "never-export-this-key" not in json.dumps(row)
    assert row["adapter"]["slots"] == [[2, 0, 16384, 16384, 16384, 0, 0],
                                       [3, 1200, 64, 32768, 0, 0, 512]]
    assert row["adapter"]["unmatched"] == [0, 0]
    assert row["adapter"]["workers"][0] == 1
    assert row["tls"] == groups["edge"]["tls"]
    del groups["edge"]["slots"]["never-export-this-key"]
    row = joint.combine(groups)
    assert row["adapter"]["unmatched"] == [0, 1]
    assert row["adapter"]["slots"][0][3] == 32768


@pytest.mark.parametrize("source", ["engine", "edge", "app", "quic", "tls"])
def test_equal_endpoints_are_insufficient_after_any_intervening_transition(joint, source):
    samples = points()
    initial = json.loads(json.dumps(joint.combine(samples)))
    assert joint.stable(initial, initial)
    group = samples if source in samples else samples["edge"]
    group[source]["version"] += 1
    assert not joint.stable(initial, joint.combine(samples))
    group[source]["version"] -= 1
    samples["app"]["slots"]["a"][1] -= 1
    assert not joint.stable(initial, joint.combine(samples))


def test_sequence_and_sources_cannot_be_mixed(joint):
    valid = {}
    joint.receive(valid, "edge", b'12345678{}', b"12345678")
    for source, packet in (("edge", b"12345678{}"), ("app", b"12345677{}"), ("alien", b"12345678{}")):
        with pytest.raises(ValueError):
            joint.receive(valid, source, packet, b"12345678")


def test_loopback_datagram_uses_only_private_directory_and_known_caller(joint, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    directory = Path("j")
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    with pytest.raises(ValueError):
        joint.Responder(directory, "app", dict)
    directory.chmod(0o700)

    async def run():
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind(str(directory / "read"))
            s.setblocking(False)
            endpoint = joint.Responder(directory, "app", lambda: {"version": 5})
            try:
                s.sendto(b"12345678", str(directory / "app"))
                data = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s, 1024), 1)
                assert data[:8] == b"12345678" and json.loads(data[8:]) == {"version": 5}
            finally:
                endpoint.close()

    asyncio.run(run())
    assert not (directory / "app").exists()


def test_kernel_summary_keeps_wire_and_allocation_views_separate(joint):
    sample = {
        "receive_queue_bytes": 13, "transmit_queue_bytes": 42, "transmit_unsent_bytes": 20,
        "transmit_queued_allocated_bytes": 300, "receive_allocated_bytes": 800, "socket_drops": 2,
        "transmit_allocated_bytes": 50,
    }
    stats = joint.kernel_stats({"managed_app:app": [sample, sample]})["managed_app:app"]
    assert stats == [2, 26, 84, 40, 20, 1600, 100, 600, 4]


def test_overlay_rejects_unrecognized_upstream_sources(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    probe = importlib.import_module("joint_overlay")
    for patch in (probe.receive_h2, probe.receive_quic, probe.credit, probe.meter):
        with pytest.raises(ValueError):
            patch("package changed")


def test_selector_can_drain_outside_an_ssl_callback(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "11223")
    monkeypatch.syspath_prepend(str(LAB))
    observer = importlib.import_module("observe_engine")

    class Protocol:
        _transport = SimpleNamespace(get_extra_info=lambda _: ("127.0.0.1", 6010), get_write_buffer_size=lambda: 0)
        _incoming = _outgoing = SimpleNamespace(pending=0)
        _sslobj = SimpleNamespace(pending=lambda: 0)
        _write_buffer_size = 0

    stage = observer.Staging()
    item = Protocol()
    stage.update(item, {"browser_selector_write_buffer": 12557})
    before = stage.version
    refreshed = stage.snapshot()
    assert refreshed["bytes"]["browser_selector_write_buffer"] == [0, 0]
    assert refreshed["version"] > before and not stage.live


def test_only_approved_counter_names_leave_the_network_namespace(joint, tmp_path):
    (tmp_path / "snmp").write_text("Tcp: InSegs OutSegs RetransSegs Private\nTcp: 100 102 2 55\n"
                                   "Udp: InDatagrams OutDatagrams InErrors RcvbufErrors SndbufErrors\nUdp: 11 10 0 0 0\n")
    (tmp_path / "netstat").write_text("TcpExt: TCPBacklogDrop TCPRcvQDrop TCPZeroWindowDrop\nTcpExt: 1 4 2\n")
    counts = joint.network_counters(tmp_path)
    assert counts["TCPRcvQDrop"] == 4 and counts["RetransSegs"] == 2
    assert "Private" not in counts
    (tmp_path / "netstat").write_text("")
    with pytest.raises(ValueError):
        joint.network_counters(tmp_path)
