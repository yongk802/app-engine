"""Safety and bounded collection of concurrent MCP discovery."""

import argparse
import asyncio
import importlib
import json
import ssl
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def scripts(monkeypatch):
    root = Path(__file__).resolve().parents[1]/"scripts"
    for folder in (root, root/"http3-buffer-lab", root/"http3-buffer-lab/isolated"):
        monkeypatch.syspath_prepend(str(folder))


@pytest.mark.parametrize("smoke", [True, False])
def test_launcher_enables_only_the_requested_guest_flags(scripts, smoke):
    spec = importlib.util.spec_from_file_location(
        "launch_p04", Path(__file__).resolve().parents[1]/"scripts/http3-buffer-lab/isolated/run.py")
    launch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launch)
    args = argparse.Namespace(smoke=smoke, mode="private", cancel_repetitions=0, direct_scan=False,
                              queue_changes=True, queue_survey=False, queue_periodic=True, queue_fast=True,
                              mcp_discovery=False)
    warm, duration, sample = ("2", "20", "0.5") if smoke else ("300", "1800", "5")
    expected = ["--dispatch", "private", "--warmup", warm, "--measure", duration, "--sample", sample,
                "--queue-changes", "--queue-periodic", "--queue-fast"]
    assert launch.guest_flags(args) == expected
    args.mcp_discovery = True
    assert launch.guest_flags(args) == expected + ["--mcp-discovery"]


@pytest.mark.parametrize("change", [
    {"queue_fast": False}, {"queue_periodic": False}, {"queue_changes": False}, {"dispatch": "shared"},
    {"direct_scan": True}, {"loss_every": 100}, {"dispatch": "private-control"}, {"queue_survey": True},
])
def test_discovery_requires_the_private_fast_periodic_workload(scripts, change):
    verifier = importlib.import_module("verify_http3_resource_policy")
    profile = dict(queue_changes=True, queue_fast=True, queue_periodic=True, queue_survey=False,
                   dispatch="private", cancel_repetitions=0, direct_scan=False, loss_every=200,
                   joint=True, backpressure=True, live_buffers=True, tcp_unsent=True, mcp_discovery=True)
    parser = argparse.ArgumentParser()
    verifier.validate_dedicated_options(argparse.Namespace(**profile), parser)
    with pytest.raises(SystemExit):
        verifier.validate_dedicated_options(argparse.Namespace(**(profile | change)), parser)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [
    "none", "id", "protocol", "shape", "error", "http", "large", "redirect", "wrong_type", "tool", "empty",
])
async def test_list_checks_correlation_shape_and_size_without_retaining_replies(scripts, fault):
    probe = importlib.import_module("mcp_discovery")
    requests = []

    def respond(request):
        requests.append(request)
        data = json.loads(request.content)
        assert data == {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        assert request.url.path == "/api/mcp"
        assert request.headers["MCP-Protocol-Version"] == probe.VERSIONS[0]
        result = {"tools": [{"name": "do-not-persist", "inputSchema": {"type": "object"}}]}
        body = {"id": 1, "jsonrpc": "2.0", "result": result}
        if fault == "id":
            body["id"] = True
        if fault == "protocol":
            body["jsonrpc"] = "1.0"
        if fault == "shape":
            result["tools"] = {}
        if fault == "tool":
            result["tools"][0].pop("inputSchema")
        if fault == "empty":
            result["tools"].clear()
        if fault == "error":
            body["error"] = {"data": "do-not-persist"}
        if fault == "large":
            result["tools"][0]["name"] = "x" * (256 * 1024)
        headers = {"content-type": "text/html" if fault == "wrong_type" else "application/json"}
        return httpx.Response({"http": 403, "redirect": 302}.get(fault, 200), headers=headers,
                              stream=httpx.ByteStream(json.dumps(body).encode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="https://localhost",
                                 trust_env=False) as client:
        if fault == "none":
            assert 0 < await probe.discover(client, 0) < 256*1024
        else:
            with pytest.raises(ValueError) as error:
                await probe.discover(client, 0)
            assert "do-not-persist" not in str(error.value)
    assert len(requests) == 1


def test_gateway_record_only_accepts_negotiated_parameters(scripts, tmp_path):
    probe = importlib.import_module("mcp_discovery")
    path = tmp_path/"tls.log"
    path.write_bytes(b"old preflight\n")
    start = path.stat().st_size
    line = b"15701 TLSv1.3 TLS_AES_256_GCM_SHA384 0x11ec HTTP/1.1 200\n"
    with path.open("ab") as f:
        f.write(line + line.replace(b"0x11ec", b"X25519MLKEM768"))
    assert probe.gateway_counts(path, start, 15701, 2) == {
        "TLSv1.3 TLS_AES_256_GCM_SHA384 0x11ec HTTP/1.1 200": 1,
        "TLSv1.3 TLS_AES_256_GCM_SHA384 X25519MLKEM768 HTTP/1.1 200": 1,
    }
    for field, bad in ((b"0x11ec", b"X25519"), (b"15701", b"15702"), (b"200", b"401"),
                       (b"HTTP/1.1", b"HTTP/2"), (b"TLSv1.3", b"TLSv1.2"), (b"TLS_AES_256_GCM_SHA384", b"secret")):
        path.write_bytes(line.replace(field, bad))
        assert probe.gateway_counts(path, 0, 15701, 1) == {"unverified": 1}
    path.write_bytes(line*2)
    assert probe.gateway_counts(path, 0, 15701, 1)["unverified"] == 1


def test_gateway_uses_a_single_verified_hybrid_only_client(scripts, monkeypatch, tmp_path):
    probe = importlib.import_module("mcp_discovery")
    calls = []

    class Context:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED

        def set_groups(self, group):
            calls.append(group)

    ctx = Context()

    def context(ca, identity):
        assert ca == tmp_path/"atrium/ca.crt"
        assert identity == (tmp_path/"atrium/atrium-client.crt", tmp_path/"atrium/atrium-client.key")
        return ctx

    monkeypatch.setattr(probe.deployment, "tls_context", context)
    monkeypatch.setattr(probe.httpx, "AsyncClient", lambda **kw: kw)
    client = probe.lab_client(1234, tmp_path, "disposable")
    assert client["verify"] is ctx and ctx.minimum_version == ssl.TLSVersion.TLSv1_3
    assert calls == ["X25519MLKEM768"] and client["timeout"] == 0.75
    assert not client["follow_redirects"] and not client["trust_env"]
    assert client["limits"].max_connections == client["limits"].max_keepalive_connections == 1
    assert client["base_url"] == "https://mcp.deployment.test:1234"
    assert client["headers"]["Authorization"] == "Bearer disposable"
    ctx.check_hostname = False
    with pytest.raises(ValueError, match="verification"):
        probe.lab_client(1234, tmp_path, "disposable")
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="verification"):
        probe.lab_client(1234, tmp_path, "disposable")


@pytest.mark.asyncio
async def test_schedule_preserves_missed_and_late_slots_and_redacts_errors(scripts, monkeypatch):
    probe = importlib.import_module("mcp_discovery")
    now = 0
    calls = []

    async def wait(seconds):
        nonlocal now
        now += round(seconds * 1e9)
        if not calls and now < 1_000_000_000:
            now += 900_000_000

    async def attempt(client, index):
        nonlocal now
        calls.append(index)
        if index == 1:
            now += 800_000_000
        if index == 2:
            raise httpx.ConnectError("PRIVATE")
        if index == 3:
            raise ValueError("PRIVATE")
        return 100

    monkeypatch.setattr(probe, "monotonic_ns", lambda: now)
    monkeypatch.setattr(probe, "sleep", wait)
    monkeypatch.setattr(probe, "discover", attempt)
    results = []
    await probe.collect(None, results, 0, 5)
    assert [r[4] for r in results] == ["missed", "late", "transport", "invalid", "ok"]
    assert [r[1] for r in results] == [0, 1, 2, 0, 1]
    assert calls == [1, 2, 3, 4] and "PRIVATE" not in json.dumps(results)


@pytest.mark.asyncio
async def test_premature_load_exit_cancels_discovery_and_closes_client(scripts, monkeypatch, tmp_path):
    probe = importlib.import_module("mcp_discovery")
    task = None
    client = httpx.AsyncClient(trust_env=False)

    async def pending(*_):
        nonlocal task
        task = asyncio.current_task()
        await asyncio.Event().wait()

    monkeypatch.setattr(probe, "lab_client", lambda *args: client)
    monkeypatch.setattr(probe, "collect", pending)
    gateway = tmp_path/"tls.log"
    gateway.touch()
    report = {}
    with pytest.raises(RuntimeError, match="managed exit"):
        async with probe.observe((12645, tmp_path, "PRIVATE", gateway), 22, report):
            await asyncio.sleep(0)
            raise RuntimeError("managed exit")
    assert task and task.cancelled() and client.is_closed
    assert "PRIVATE" not in json.dumps(report)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_only_the_sustained_phase_can_launch_concurrent_discovery(scripts, tmp_path, monkeypatch, enabled):
    probe = importlib.import_module("mcp_discovery")
    verifier = importlib.import_module("verify_http3_resource_policy")
    phases = []
    client = httpx.AsyncClient(trust_env=False)
    report = {"elapsed": {}}
    gateway = tmp_path/"tls.log"
    gateway.touch()

    async def traffic(client, results, origin, seconds):
        phases.append(("discovery", seconds))

    async def load(*args, mode, **kwargs):
        phases.append((mode, "mcp_discovery" in report))
        await asyncio.sleep(0)
        return 1

    monkeypatch.setattr(probe, "lab_client", lambda *args: client)
    monkeypatch.setattr(probe, "collect", traffic)
    monkeypatch.setattr(verifier, "load", load)
    args = argparse.Namespace(incumbent=False, live_buffers=True, backpressure=True, producer_queues=False,
                              saturate_credits=False, warmup=2, measure=20, cancel_repetitions=0)
    options = {"discovery": (1234, tmp_path, "PRIVATE", gateway)} if enabled else {}
    try:
        await verifier.pressure_and_sustained(args, {}, {}, report, {}, **options)
        assert phases[:4] == [("pressure-"+p, False) for p in ("h2", "h3", "aggregate", "duplex")]
        assert phases[4:] == ([("sustained", True), ("discovery", 22)] if enabled else [("sustained", False)])
        assert ("mcp_discovery" in report) is enabled and "PRIVATE" not in json.dumps(report)
        if enabled:
            assert report["mcp_discovery"]["closed"] and client.is_closed
    finally:
        await client.aclose()
