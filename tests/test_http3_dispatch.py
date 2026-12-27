"""Bounded, opt-in scheduling evidence in the disposable transport lab."""
import asyncio
import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "scripts" / "http3-buffer-lab"


@pytest.fixture(autouse=True)
def observer_paths(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))


def test_overlay_requires_the_joint_observer_and_anchors(tmp_path):
    overlay = importlib.import_module("build_overlay")
    with pytest.raises(ValueError):
        overlay.create_overlay(tmp_path, dispatch=True)
    patch = importlib.import_module("dispatch_overlay")
    with pytest.raises(ValueError):
        patch.client("package main")
    with pytest.raises(ValueError):
        patch.bridge("package main")


@pytest.mark.asyncio
async def test_asgi_stamps_only_the_authentic_managed_span_and_removes_untrusted_values():
    trace = importlib.import_module("dispatch_engine")

    async def exchange(path, status, upstream):
        sent = []

        async def app(scope, receive, send):
            if upstream:
                with trace.upstream():
                    await asyncio.sleep(0)
            await send({"type": "http.response.start", "status": status,
                        "headers": [(trace.HEADER, b"untrusted"), (b"content-length", b"2")]})
            await send({"type": "http.response.body", "body": b"ok"})

        async def record(msg):
            sent.append(msg)

        await trace.instrument(app)({"path": path, "type": "http"}, None, record)
        assert sent[-1]["body"] == b"ok"
        return sent[0]["headers"]

    a, b = await asyncio.gather(*(exchange("/api/app-engine/sessions/lab/proxy/short", 200, True) for _ in range(2)))
    for result in a, b:
        assert len(result) == 2
        assert result[0] == (b"content-length", b"2")
        times = [int(n) for n in dict(result)[trace.HEADER].split(b",")]
        assert times == sorted(times) and len(times) == 4 and min(times) > 0
    assert a != b
    for suffix, status, upstream in (("other", 200, True), ("short", 401, False), ("upload", 200, False)):
        result = await exchange("/api/app-engine/sessions/lab/proxy/" + suffix, status, upstream)
        assert trace.HEADER not in dict(result)


def test_placement_rejects_missing_or_shared_cpu_in_split():
    vm = importlib.import_module("dispatch_vm")
    assert vm.masks("shared", {0, 1, 2, 3}) == ({0, 1, 2, 3}, {0, 1, 2, 3})
    assert vm.masks("wire", {0, 1, 2, 3}) == vm.masks("shared", {0, 1, 2, 3})
    assert vm.masks("split", {0, 1, 2, 3}) == ({3}, {0, 1, 2})
    with pytest.raises(ValueError):
        vm.masks("split", {0, 1, 2})
    with pytest.raises(ValueError):
        vm.masks("unknown", {0, 1, 2, 3})


def test_deadline_probe_skips_lost_ticks_without_a_catch_up_burst():
    vm = importlib.import_module("dispatch_vm")
    assert vm.next_tick(100, 100, 20) == 120
    assert vm.next_tick(100, 159, 20) == 160
    assert vm.next_tick(100, 160, 20) == 180
