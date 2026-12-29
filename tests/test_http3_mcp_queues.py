"""Private MCP observation is opt-in, bounded and independent of discovery semantics."""
import argparse
import importlib
import json
from pathlib import Path

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
LAB = SCRIPTS/"http3-buffer-lab"
GUEST = LAB/"isolated"


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    for folder in SCRIPTS, LAB, GUEST:
        monkeypatch.syspath_prepend(str(folder))


def profile(**changes):
    options = dict(queue_changes=True, queue_fast=True, queue_periodic=True, queue_survey=False,
                   dispatch="private", mode="private", smoke=True, cancel_repetitions=0, direct_scan=False,
                   loss_every=200, joint=True, backpressure=True, live_buffers=True, tcp_unsent=True,
                   mcp_discovery=True, mcp_queues=False, mcp_padded=False)
    return argparse.Namespace(**(options | changes))


@pytest.mark.parametrize("switch", ["mcp_queues", "mcp_padded"])
def test_switches_require_dedicated_discovery(switch):
    from verify_http3_resource_policy import validate_dedicated_options
    parser = argparse.ArgumentParser()
    spec = importlib.util.spec_from_file_location("gateway_vm", GUEST/"run.py")
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    args = profile(**{switch: True})
    assert vm.guest_flags(args) == vm.guest_flags(profile()) + ["--"+switch.replace("_", "-")]
    validate_dedicated_options(args, parser)
    for field in ("mcp_discovery", "queue_periodic", "queue_changes", "queue_fast", "live_buffers"):
        with pytest.raises(SystemExit):
            validate_dedicated_options(profile(**{switch: True, field: False}), parser)


@pytest.mark.asyncio
async def test_larger_workload_keeps_same_read_only_rpc_and_versions():
    import mcp_discovery as mcp
    sizes = []

    def check(request):
        data = json.loads(request.content)
        i = len(sizes)
        assert data == dict(id=i+1, jsonrpc="2.0", method="tools/list", params={})
        assert request.headers["content-type"] == "application/json"
        assert request.headers["mcp-protocol-version"] == mcp.VERSIONS[i % 3]
        plain = json.dumps(data, separators=(",", ":")).encode()
        assert request.content == (plain.ljust(144*1024) if i % 4 == 0 else plain)
        sizes.append(len(request.content))
        reply = {"id": i+1, "jsonrpc": "2.0", "result": {"tools": [{"name": "private", "inputSchema": {}}]}}
        return httpx.Response(200, headers={"content-type": "application/json"},
                              stream=httpx.ByteStream(json.dumps(reply).encode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(check), base_url="https://example.invalid") as client:
        for i in range(12):
            assert await mcp.discover(client, i, padded=True) > 0
    assert sizes.count(144*1024) == 3


def test_module_pinning_rejects_an_unrelated_binary(tmp_path):
    import mcp_gateway as gateway
    module = tmp_path/gateway.MODULE
    module.write_bytes(b"different")
    with pytest.raises(ValueError, match="module"):
        gateway.verify_module(module)


def test_gateway_rejects_non_guest_and_unexpected_configuration(tmp_path):
    import mcp_gateway as gateway
    path = tmp_path/"nginx.conf"
    path.write_text("events {}\nhttp {\n}\n")
    for interfaces, boot in [({"lo", "en0"}, "rdinit=/lab-init"), ({"lo"}, "host")]:
        with pytest.raises(ValueError):
            gateway.instrument(path.read_text(), interfaces, boot)
    updated = gateway.instrument(path.read_text(), {"lo"}, "rdinit=/lab-init")
    assert updated.startswith("load_module /tools/") and "p04_queues " in updated
    assert updated.endswith("}\n")
    with pytest.raises(ValueError):
        gateway.instrument(updated, {"lo"}, "rdinit=/lab-init")


def test_engine_brackets_direct_reads_and_never_exports_socket_key(monkeypatch, tmp_path):
    import mcp_engine as engine
    from types import SimpleNamespace

    seen = []
    class Table:
        def capture(self):
            seen.append("copy")
            return b"private"

    class Reader:
        def close(self):
            seen.append("closed")

    monkeypatch.setattr(engine.kernel, "netlink", Reader)
    monkeypatch.setattr(engine, "ledger", lambda raw: [40, 4, 16, 1, 1, 0, 3])
    monkeypatch.setattr(engine, "tcp", lambda sock: seen.append("direct") or [1, 9, 4, 0, 0, 0, 64, 0, 0])
    monkeypatch.setattr(engine.kernel, "key_for", lambda sock: b"never-export-key")
    monkeypatch.setattr(engine.kernel, "exact", lambda *args: seen.append("exact") or [1, 9, 4, 0, 0, 0])
    probe = engine.Probe(Table(), tmp_path)
    caught = SimpleNamespace(_transport=SimpleNamespace(_sock=SimpleNamespace(fileno=lambda: 5)))
    values = dict(zip(engine.NAMES, (3, 0, 0, 0, 3, 0)))
    probe.observe(caught, values)
    probe.close()
    assert seen == ["copy", "direct", "exact", "direct", "copy", "closed"]
    trace = (tmp_path/"mcp-engine.jsonl").read_bytes()
    assert b"never-export-key" not in trace and b"private" not in trace
    row, end = map(json.loads, trace.splitlines())
    assert row[0] == 1 and row[1] <= row[2] and row[3] == [3, 0, 0, 0, 3, 0]
    assert row[4] == row[6] and len(row[5]) == 3 and end == [0, 1, 0, 0]


def test_engine_on_an_unavailable_socket_preserves_counts_and_errors(monkeypatch, tmp_path):
    import mcp_engine as engine
    from types import SimpleNamespace

    table = SimpleNamespace(capture=lambda: None)
    monkeypatch.setattr(engine.kernel, "netlink", lambda: SimpleNamespace(close=lambda: None))
    probe = engine.Probe(table, tmp_path)
    values = dict(zip(engine.NAMES, (3, 0, 0, 0, 3, 0)))
    probe.observe(SimpleNamespace(_transport=None), values)
    monkeypatch.setattr(engine, "tcp", lambda sock: 1/0)
    probe.observe(SimpleNamespace(_transport=SimpleNamespace(_sock=SimpleNamespace(fileno=lambda: 4))), values)
    probe.close()
    row, end = map(json.loads, (tmp_path/"mcp-engine.jsonl").read_bytes().splitlines())
    assert row[5] == [] and row[4] is None and row[6] is None
    assert end == [0, 1, 1, 0]


def test_only_padded_body_spool_moves_and_root_stays_private(tmp_path):
    import mcp_gateway as gateway
    cfg = f"events {{}}\nhttp {{\n    client_body_temp_path {tmp_path}/body;\n    proxy_temp_path {tmp_path}/proxy;\n}}"
    mode = tmp_path.stat().st_mode
    actual = gateway.body_path(cfg, tmp_path, {"lo"}, "rdinit=/lab-init")
    assert actual == cfg.replace(str(tmp_path)+"/body;", "/var/lib/nginx/p04-body;")
    assert tmp_path.stat().st_mode == mode
    for changed in ("", actual, cfg+cfg):
        with pytest.raises(ValueError):
            gateway.body_path(changed, tmp_path, {"lo"}, "rdinit=/lab-init")
    with pytest.raises(ValueError):
        gateway.body_path(cfg, tmp_path, {"lo", "eth0"}, "rdinit=/lab-init")


@pytest.mark.parametrize("failure", ["disconnected", "listen"])
def test_close_during_read_requires_a_new_tcp_state(monkeypatch, failure):
    import errno
    import mcp_engine as engine
    from queue_kernel import SocketGone
    live = [1, 640, 0, 0, 24, 0, 0, 128, 0]
    closed = [7, 664, 0, 0, 24, 0, 0, 0, 0]

    def failed(*args):
        if failure == "listen":
            raise SocketGone("listener")
        raise OSError(errno.ENOTCONN, "closed")

    monkeypatch.setattr(engine.kernel, "key_for", (lambda _: bytes(36)) if failure == "listen" else failed)
    monkeypatch.setattr(engine.kernel, "exact", failed)
    values = iter([live, closed, live, live])
    monkeypatch.setattr(engine, "tcp", lambda _: next(values))
    assert engine.series(object(), object(), 5) == [live, [], closed]
    with pytest.raises((OSError, SocketGone)):
        engine.series(object(), object(), 6)


def test_bad_diagnostic_is_never_treated_as_a_close():
    import queue_kernel as kernel
    import socket
    data = bytearray(kernel.diag.MESSAGE_SIZE)
    data[0] = socket.AF_INET
    data[1] = 10
    key = b"\x01"*8 + bytes(12) + b"\x01"*4 + bytes(12)
    data[4:6], data[8:12] = key[:2], key[4:8]
    with pytest.raises(kernel.SocketGone):
        kernel.exact_data(data, key)
    data[1] = 1
    with pytest.raises(ValueError) as info:
        kernel.exact_data(data, key)
    assert not isinstance(info.value, kernel.SocketGone)
    with pytest.raises(ValueError) as info:
        kernel.exact_data(data[:12], key)
    assert not isinstance(info.value, kernel.SocketGone)


def test_earlier_failure_keeps_the_available_trace(tmp_path):
    import mcp_gateway as gateway
    target = tmp_path/"output"
    target.mkdir()
    (tmp_path/"dispatch").mkdir()
    (tmp_path/gateway.GATEWAY).write_bytes(b"[0,0,0,0]\n")
    gateway.collect(tmp_path, target, complete=False)
    assert (target/gateway.GATEWAY).read_bytes() == b"[0,0,0,0]\n"
    with pytest.raises(ValueError):
        gateway.collect(tmp_path, target, complete=True)
