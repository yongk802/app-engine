"""A mismatched trace, provider or attempt cannot substantiate a joined sample."""
import asyncio
import importlib
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("verify_transport_diagnostics")


def synthetic():
    ids = [str(k) * 32 for k in range(1, 4)]
    events = ["write_prepared", "write_committed", "write_reused"]
    engine = {
        "reports": {"completed": 3, "active": 0, "failures": 0}, "by_ingress": {"edge": 3},
        "by_outcome": {"terminal_send_returned": 3},
        "executions": [{"request_id": ids[0], "execution": "launched", "event": name}
                       for name in ("ready", "stopped")]
                      + [{"request_id": rid, "execution": "write", "event": ev}
                         for rid, ev in zip(ids, events, strict=True)],
        "traces": [{"request_id": rid, "outcome": "terminal_send_returned", "status": 200, "route": "/api/mcp"}
                   for rid in ids],
    }
    backhaul = {"version": "TLS1.3", "group": "X25519MLKEM768", "cipher": "TLS_AES_128_GCM_SHA256",
                "resumed": False, "alpn": "http/1.1"}
    edge = {"schema": "app-engine.edge.diagnostics.v1", "pressure": {k: {"active": 0}
            for k in ("connections", "exchanges")}, "traces": [
                {"request_id": rid, "protocol": protocol, "connection_id": int(rid[0]), "stream_ordinal": 1,
                 "outcome": "ok", "duration_us": 50,
                 "frontend": {**backhaul, "alpn": protocol}, "backhaul": dict(backhaul)}
                for rid, protocol in zip(ids, ("http/1.1", "h2", "h3"), strict=True)]}
    return engine, edge


@pytest.mark.parametrize("fault", [
    "duplicate", "wrong_group", "residual", "alpn", "execution", "failed", "missing", "null", "empty",
    "repeated_stream", "protocol_change", "spoof", "backhaul_alpn",
])
def test_evidence_requires_consistent_transport_and_execution(harness, fault):
    engine, edge = synthetic()
    assert len(harness.join(engine, edge, "edge")) == 3
    if fault == "duplicate":
        edge["traces"][0]["request_id"] = edge["traces"][1]["request_id"]
    elif fault == "wrong_group":
        edge["traces"][0]["backhaul"]["group"] = "unknown"
    elif fault == "residual":
        edge["pressure"]["exchanges"]["active"] = 1
    elif fault == "alpn":
        edge["traces"][2]["frontend"]["alpn"] = "h2"
    elif fault == "execution":
        engine["executions"][-1]["execution"] = "other"
    elif fault == "failed":
        edge["traces"][0]["outcome"] = "error"
    elif fault == "null":
        edge = None
    elif fault == "empty":
        edge = {}
    elif fault == "repeated_stream":
        edge["traces"][2]["connection_id"] = 1
    elif fault == "protocol_change":
        edge["traces"][2].update(connection_id=1, stream_ordinal=2)
    elif fault == "spoof":
        edge["traces"][1]["body"] = "secret"
    elif fault == "backhaul_alpn":
        edge["traces"][2]["backhaul"]["alpn"] = "h3"
    else:
        edge["traces"].pop()
    with pytest.raises((harness.CheckFailed, KeyError)):
        harness.join(engine, edge, "edge")


@pytest.mark.asyncio
async def test_failure_of_workload_still_releases_managed_child(harness):
    released = []

    class Suite:
        async def open_session(self):
            return {"session_id": "session", "launch_id": "launch"}, 5

        async def child_pid(self, session):
            return 123

        async def upload(self, session):
            raise RuntimeError("fixture failure")

        async def release_sessions(self, sessions, pid):
            released.append((sessions[0]["session_id"], pid))

    with pytest.raises(RuntimeError, match="fixture failure"):
        await harness.managed_work(Suite(), [])
    assert released == [("session", 123)]


@pytest.mark.parametrize("fault", ["h2", "wrong_alpn", "allowed", "machine_at_edge"])
def test_public_denial_validates_actual_h3_and_role(harness, fault):
    _, edge = synthetic()
    row = edge["traces"][2]
    row["outcome"] = "rejected"
    roles = {("edge", 401): row["request_id"], ("gateway", 200): "7" * 32}
    harness.check_roles(roles, edge)
    if fault == "h2":
        row["protocol"] = row["frontend"]["alpn"] = "h2"
    elif fault == "wrong_alpn":
        row["frontend"]["alpn"] = "h2"
    elif fault == "allowed":
        row["outcome"] = "ok"
    else:
        roles["gateway", 200] = edge["traces"][0]["request_id"]
    with pytest.raises(harness.CheckFailed):
        harness.check_roles(roles, edge)


@pytest.mark.skipif(os.name == "nt", reason="disposable POSIX process ledger")
def test_rejected_parent_does_not_move_a_directory(harness, tmp_path, monkeypatch):
    root = tmp_path / "guest"
    root.mkdir()
    outside = tmp_path / "independent"
    processes = outside / "runtime/processes"
    processes.mkdir(parents=True)
    ledger = processes / ("a" * 32 + ".json")
    ledger.write_bytes(b"untouched")
    (root / "state").symlink_to(outside, target_is_directory=True)

    @contextmanager
    def stand_in(*_):
        yield 123

    monkeypatch.setattr(harness, "serving", stand_in)
    monkeypatch.setattr(harness.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
    with pytest.raises(harness.CheckFailed), harness.launch({}, root, []):
        pass
    assert ledger.is_file() and ledger.read_bytes() == b"untouched"
    assert not (tmp_path / "processes").exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="disposable POSIX process ledger")
async def test_dead_engine_reclaims_its_owned_child_then_fails_the_case(harness, tmp_path):
    from app_engine.lifecycle import _process_started

    previous = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    assert await previous.wait() == 0
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time;time.sleep(20)",
                                                 start_new_session=True)
    try:
        start = _process_started(child.pid)
        assert start
        processes = tmp_path / "state/runtime/processes"
        processes.mkdir(parents=True)
        ledger = processes / ("a" * 32 + ".json")
        ledger.write_text(json.dumps({"engine": {"pid": previous.pid, "started": "expired"},
                                      "groups": {str(child.pid): start}}))
        with pytest.raises(harness.CheckFailed, match="abnormal engine exit"):
            await asyncio.wait_for(harness.recover_fixture(tmp_path, previous.pid), timeout=7)
        assert not ledger.exists()
        assert await asyncio.wait_for(child.wait(), timeout=1) != 0
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


def test_logs_reject_a_lost_shutdown_report(harness, tmp_path):
    path = tmp_path / "operator.log"
    path.write_bytes(harness.ENGINE_PREFIX + json.dumps({"phase": "runtime_ready"}).encode())
    with pytest.raises(harness.CheckFailed, match="runtime lifecycle"):
        harness.parse(path, edge=False)


@pytest.mark.asyncio
async def test_microbenchmark_records_pairs_in_both_orders(harness):
    bench = importlib.import_module("benchmark_transport_observation")
    for app in (bench.finite, bench.stream):
        sample = await bench.pair(app, "asgi", repeats=4, iterations=5)
        assert [block["first"] for block in sample["blocks"]] == ["off", "on"] * 2
        assert sample["observations"] == bench.WARMUP + 20
        for row in sample["blocks"]:
            assert row["delta_ns"] == row["on_ns"] - row["off_ns"]
