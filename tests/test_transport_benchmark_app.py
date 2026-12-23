"""Exercise the standalone managed benchmark app on an ephemeral loopback port."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

APP_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "transport_benchmark_app.py"


@pytest.fixture
def backend(tmp_path):
    assert APP_SCRIPT.is_file(), "the standalone managed benchmark app is missing"
    server = tmp_path / "server.py"
    shutil.copyfile(APP_SCRIPT, server)
    log_path = tmp_path / "backend.log"
    executable = sys.executable
    env = {**os.environ, "PORT": "0"}
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        # Keep the venv imports while making Popen own the actual server PID.
        env["__PYVENV_LAUNCHER__"] = executable
        executable = sys._base_executable
    with log_path.open("w") as log, subprocess.Popen(
        [executable, str(server)],
        cwd=tmp_path,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    ) as process:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process.poll() is None:
                match = re.search(
                    r"Uvicorn running on http://127\.0\.0\.1:(\d+)", log_path.read_text()
                )
                if match:
                    break
                time.sleep(0.02)
            else:
                pytest.fail(f"benchmark app did not start on loopback:\n{log_path.read_text()}")
            with httpx.Client(
                base_url=f"http://127.0.0.1:{match[1]}", timeout=2, trust_env=False
            ) as client:
                yield client, process, log_path
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def test_health_and_short_responses(backend):
    client, process, _ = backend
    assert client.get("/health").json() == {"ok": True, "pid": process.pid}
    assert client.get("/short").json() == {"ok": True}


def test_chunked_upload_returns_byte_count_and_sha256(backend):
    client, _, _ = backend
    chunks = [bytes(range(256)) * 521, b"transport-fixture\x00", b"x" * 100_003]
    response = client.post("/upload", content=iter(chunks))
    payload = b"".join(chunks)
    assert response.json() == {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
    assert client.post("/upload", content=b"").json() == {
        "bytes": 0, "sha256": hashlib.sha256(b"").hexdigest(),
    }


def test_tool_echoes_synthetic_text_without_logging_it(backend):
    client, _, log_path = backend
    text = 'synthetic fixture "\u03bb"\nsecond line'
    assert client.post("/tool", json={"text": text}).json() == {"echo": text}
    assert "synthetic fixture" not in log_path.read_text()


def test_finite_event_stream_frames_and_natural_completion(backend):
    client, _, log_path = backend
    token = "verified-finite-stream"
    assert client.get(f"/probe/{token}").status_code == 404
    before_ns = time.monotonic_ns()
    response = client.get("/events", params={
        "count": 4, "interval_ms": 5, "event_bytes": 65_536, "probe": token,
    })
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = response.text.split("\n\n")
    assert frames.pop() == ""
    assert len(frames) == 4
    for index, frame in enumerate(frames):
        assert frame.startswith("data: ")
        event = json.loads(frame.removeprefix("data: "))
        assert event.keys() == {"index", "payload"}
        assert event["index"] == index
        assert len(event["payload"]) == 65_536
    state = client.get(f"/probe/{token}").json()
    assert state["state"] == "completed"
    assert state["event_count"] == 4
    assert before_ns <= state["observed_ns"] <= time.monotonic_ns()
    assert token not in log_path.read_text()


def test_loopback_disconnect_is_observed_by_the_live_backend(backend):
    client, process, _ = backend
    token = "verified-loopback-disconnect"
    with client.stream("GET", "/events", params={
        "count": 200, "interval_ms": 100, "event_bytes": 32, "probe": token,
    }) as response:
        response.raise_for_status()
        lines = response.iter_lines()
        assert json.loads(next(lines).removeprefix("data: "))["index"] == 0
        assert next(lines) == ""
        initial = client.get(f"/probe/{token}").json()
        assert initial["state"] == "streaming"
        assert 1 <= initial["event_count"] < 200
        assert client.get("/events", params={
            "count": 1, "interval_ms": 0, "event_bytes": 0, "probe": token,
        }).status_code == 409
        before_close_ns = time.monotonic_ns()

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        state = client.get(f"/probe/{token}").json()
        if state["state"] != "streaming":
            break
        time.sleep(0.01)
    assert state["state"] == "cancelled"
    assert initial["event_count"] <= state["event_count"] < 200
    assert before_close_ns <= state["observed_ns"] <= time.monotonic_ns()
    assert client.get("/health").json() == {"ok": True, "pid": process.pid}
    assert process.poll() is None


def test_eviction_at_capacity_preserves_the_active_probe(backend):
    client, _, _ = backend
    with client.stream("GET", "/events", params={
        "count": 200, "interval_ms": 200, "event_bytes": 0, "probe": "held-open",
    }) as stream:
        stream.raise_for_status()
        lines = stream.iter_lines()
        assert next(lines).startswith("data: ")
        params = {"count": 1, "interval_ms": 0, "event_bytes": 0}
        for index in range(256):
            response = client.get("/events", params={**params, "probe": f"receipt-{index}"})
            response.raise_for_status()
        assert client.get("/probe/held-open").json()["state"] == "streaming"
        assert client.get("/probe/receipt-0").status_code == 404
        assert client.get("/probe/receipt-1").json()["state"] == "completed"
        assert client.get("/probe/receipt-255").json()["state"] == "completed"


@pytest.mark.parametrize("invalid", [
    {"count": 0}, {"count": 201}, {"interval_ms": 201}, {"event_bytes": 65_537},
    {"probe": "contains/slash"}, {"probe": "x" * 65},
])
def test_events_reject_values_outside_fixture_bounds(backend, invalid):
    client, _, _ = backend
    params = {"count": 1, "interval_ms": 0, "event_bytes": 0}
    assert client.get("/events", params=params | invalid).status_code == 422
