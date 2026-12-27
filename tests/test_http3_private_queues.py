"""Read-only joint observation with the pinned Linux guest kernel."""
import struct
from pathlib import Path

import pytest


@pytest.fixture
def live(monkeypatch):
    root = Path(__file__).resolve().parents[1] / "scripts"
    for directory in (root, root / "http3-buffer-lab/isolated"):
        monkeypatch.syspath_prepend(str(directory))
    import live_queues

    return live_queues


def reply(local=11, peer=22):
    message = bytearray(72)
    struct.pack_into("=BB", message, 0, 2, 1)
    struct.pack_into("!HH", message, 4, local, peer)
    struct.pack_into("=II", message, 56, 819, 292)
    memory = struct.pack("=HH9I", 40, 7, 901, 32768, 803, 32768, 64, 712, 0, 1, 3)
    info = struct.pack("=HH144xI", 152, 2, 254)
    return bytes(message) + memory + info


def test_live_private_queues_use_distinct_allocation_and_payload_fields(live):
    groups = {}
    hops = {11: ("managed_app", "app", "engine")}
    live.add(groups, hops, reply(), tcp=True)
    live.add(groups, hops, reply(22, 11), tcp=True)
    live.add(groups, hops, reply(4, 8), tcp=True)
    assert groups.keys() == {"managed_app:app", "managed_app:engine"}
    for rows in groups.values():
        item, = rows
        assert [item[k] for k in ("receive_queue_bytes", "transmit_queue_bytes", "transmit_unsent_bytes",
                                  "receive_allocated_bytes", "transmit_allocated_bytes",
                                  "transmit_queued_allocated_bytes", "socket_drops")] == [819, 292, 254, 901, 803, 712, 3]
    live.add(groups, {11: ("public_tcp", "edge", "client")}, reply()[:112], tcp=False)
    assert groups["public_udp:edge"][0]["receive_allocated_bytes"] == 901


def test_incomplete_evidence_is_rejected(live):
    for packet in (reply()[:40], reply()[:72], reply()[:112], reply()[:-1],
                   reply()[:72] + bytes(4), reply() + reply()[72:]):
        with pytest.raises(ValueError):
            live.add({}, {11: ("managed_app", "app", "engine")}, packet, tcp=True)
    for header in ((16, 3, 16, 1, 1), (20, 20, 0, 1, 1), (16, 2, 0, 1, 1), (16, 3, 0, 3, 1)):
        with pytest.raises(ValueError):
            list(live.decode(struct.pack("=IHHII", *header), 1))


def test_sampler_requires_the_networkless_boot(live):
    with pytest.raises(RuntimeError):
        live.check_guest({"lo", "eth0"}, "rdinit=/lab-init")
    with pytest.raises(RuntimeError):
        live.check_guest({"lo"}, "root=/dev/test")
    live.check_guest({"lo"}, "quiet rdinit=/lab-init")


def test_diagnostics_reject_incomplete_or_unsolicited_multipart_data(live):
    first, final = reply(), bytes(4)
    package = struct.pack("=IHHII", 16+len(first), 20, 2, 2, 1) + first
    done = struct.pack("=IHHII", 20, 3, 2, 2, 1) + final
    assert list(live.decode(package + done, 2)) == [first, None]
    for invalid in (done + done, package + b"x", done[:-1] + b"\x01"):
        with pytest.raises(ValueError):
            list(live.decode(invalid, 2))


def test_direct_kernel_diagnostic_is_separate_from_original_trials(live):
    from argparse import ArgumentParser, Namespace

    import verify_http3_resource_policy as verify

    parser = ArgumentParser()
    for mode in ("shared", "wire", "paired", "split", "private-control", None):
        with pytest.raises(SystemExit):
            verify.validate_dedicated_options(Namespace(direct_scan=True, dispatch=mode, cancel_repetitions=0), parser)
    with pytest.raises(SystemExit):
        verify.validate_dedicated_options(Namespace(direct_scan=True, dispatch="private", cancel_repetitions=1), parser)
    verify.validate_dedicated_options(Namespace(direct_scan=True, dispatch="private", cancel_repetitions=0), parser)
