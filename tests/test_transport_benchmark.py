"""Exercise the benchmark through the real standalone Uvicorn entry point."""
import hashlib
import json
import os
import signal
import time
import subprocess
import sys
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "benchmark_transport.py"


@contextmanager
def benchmark_process(*arguments, env=None):
    with subprocess.Popen(
        [sys.executable, str(SCRIPT), *arguments], cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    pass
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@pytest.mark.skipif(os.name != "posix", reason="benchmark shutdown uses POSIX signals")
def test_transport_benchmark_reports_repeated_loopback_measurements():
    with benchmark_process(
        "--requests", "4", "--concurrency", "2", "--repetitions", "2",
        "--payload-bytes", "65536",
    ) as process:
        stdout, stderr = process.communicate(timeout=45)
        assert process.returncode == 0, stderr
    report = json.loads(stdout)
    assert report["schema_version"] == 1
    assert len(report["environment"]["engine_revision"]) == 40
    assert len(report["environment"]["uv_lock_sha256"]) == 64
    assert report["environment"]["dependencies"]["uvicorn"]
    assert report["environment"]["engine_sources_clean"]
    assert report["environment"]["harness_sha256"] == hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
    assert report["engine"]["graceful_shutdown"] is True
    assert report["engine"]["cpu_seconds"] > 0
    assert report["parameters"] == {
        "requests": 4, "concurrency": 2, "repetitions": 2, "payload_bytes": 65536,
    }

    trials = report["trials"]
    assert len(trials) == 12
    assert {
        (trial["workload"], trial["connection_mode"], trial["repetition"])
        for trial in trials
    } == {
        (workload, mode, repetition)
        for workload in ("small_json", "large_json", "file_download")
        for mode in ("warm", "cold")
        for repetition in (1, 2)
    }
    for trial in trials:
        assert trial["connection_mode_verified"] is True
        assert trial["summary"]["successes"] == 4
        assert trial["summary"]["errors"] == 0
        assert trial["summary"]["requests_per_second"] > 0
        assert trial["summary"]["latency_ms"]["p50"] > 0
        assert trial["summary"]["latency_ms"]["p99"] is None
        assert trial["summary"]["latency_ms"]["p99_9"] is None
        assert len(trial["samples"]) == 4
        for sample in trial["samples"]:
            assert sample["http_version"] == "HTTP/1.1"
            assert sample["status"] == 200
            assert 0 < sample["first_byte_ms"] <= sample["latency_ms"]
            if trial["connection_mode"] == "cold":
                assert 0 < sample["tcp_connect_ms"] <= sample["first_byte_ms"]
            else:
                assert sample["tcp_connect_ms"] is None
            if trial["workload"] != "small_json":
                assert sample["response_bytes"] == 65536


def test_transport_benchmark_rejects_concurrency_above_request_count():
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--requests", "1", "--concurrency", "2"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=10,
    )
    assert run.returncode == 2
    assert "concurrency must not exceed requests" in run.stderr


@pytest.mark.skipif(os.name != "posix", reason="benchmark shutdown uses POSIX signals")
def test_transport_benchmark_fails_when_cold_connects_are_unverified(monkeypatch, capsys):
    from scripts import benchmark_transport

    original_stream = benchmark_transport.httpx.AsyncClient.stream

    def without_trace(self, *args, **kwargs):
        kwargs.pop("extensions", None)
        return original_stream(self, *args, **kwargs)

    monkeypatch.setattr(benchmark_transport.httpx.AsyncClient, "stream", without_trace)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--requests", "2", "--concurrency", "1",
        "--repetitions", "1", "--payload-bytes", "1024",
    ])
    assert benchmark_transport.main() == 1
    cold_trials = [
        trial for trial in json.loads(capsys.readouterr().out)["trials"]
        if trial["connection_mode"] == "cold"
    ]
    assert all(not trial["connection_mode_verified"] for trial in cold_trials)


@pytest.mark.skipif(os.name != "posix", reason="benchmark shutdown uses POSIX signals")
def test_terminating_benchmark_cleans_up_the_live_engine(tmp_path):
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    with benchmark_process(
        "--requests", "1000", "--concurrency", "2", "--repetitions", "2", env=env,
    ) as process:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and process.poll() is None:
            logs = list(tmp_path.glob("app-engine-benchmark-*/uvicorn.log"))
            if logs and "Uvicorn running on http://127.0.0.1:" in logs[0].read_text():
                break
            time.sleep(.02)
        else:
            pytest.fail("benchmark did not start an isolated engine")
        process.terminate()
        process.communicate(timeout=20)
        assert process.returncode == 128 + signal.SIGTERM
        assert not list(tmp_path.glob("app-engine-benchmark-*"))
        with pytest.raises(ProcessLookupError):
            os.killpg(process.pid, 0)
