"""Exercise the standalone incumbent resource and TLS benchmark end to end."""
import json
import os
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "benchmark_transport_capacity.py"


@pytest.mark.skipif(os.name != "posix" or not shutil.which("nginx"), reason="requires POSIX and nginx")
def test_transport_capacity_reports_independent_plain_and_verified_tls_cohorts():
    with subprocess.Popen(
        [sys.executable, str(SCRIPT), "--levels", "1,2", "--requests", "3",
         "--repetitions", "1", "--payload-bytes", "65536"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=90)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
        assert process.returncode == 0, (stderr, stdout)

    result = json.loads(stdout)
    assert result["environment"]["engine_sources_clean"]
    assert set(result["cohorts"]) == {"plaintext", "https_tcp"}
    for mode, cohort in result["cohorts"].items():
        tls = mode == "https_tcp"
        static = cohort["static"]
        assert static["engine"]["graceful_shutdown"]
        assert len(static["trials"]) == 12
        assert len(static["connection_resources"]) == 2
        for trial in static["trials"]:
            assert trial["summary"]["successes"] == 3
            assert trial["summary"]["errors"] == 0
            assert trial["connection_mode_verified"]
            assert trial["cpu_seconds"]["engine"] >= 0
            assert ("edge" in trial["cpu_seconds"]) is tls
            for sample in trial["samples"]:
                assert sample["http_version"] == "HTTP/1.1"
                assert (sample["tls_version"] == "TLSv1.3") is tls
                if tls:
                    assert sample["alpn"] == "http/1.1"
                if tls and trial["connection_mode"] == "cold":
                    assert sample["tls_handshake_ms"] > 0 and sample["tls_session_reused"] is False
                else:
                    assert sample["tls_handshake_ms"] is None

        for resources in static["connection_resources"]:
            assert resources["live_connections"] == resources["level"]
            assert resources["rss_kib"]["idle"]["engine"] > 0
            assert resources["rss_kib"]["connected"]["engine"] > 0
            assert "engine" in resources["rss_kib_per_connection"]

        managed = cohort["managed"]
        assert managed["workloads"]["trials"][0]["cancellation"]["same_child_after_abort"]
        assert managed["workloads"]["mcp"]["after_revocation_status"] == 401
        assert managed["engine"]["graceful_shutdown"]
        for resources in managed["active_stream_resources"]:
            assert resources["observed_active_streams"] == resources["level"]
            assert resources["observed_completions"] == resources["level"]
            assert resources["rss_kib"]["active"]["managed_child"] > 0
            assert resources["stream_payload_bytes_per_second"] > 0
        assert managed["reconnect"]["same_child"]
        assert managed["reconnect"]["first_event_ms"] > 0
        assert managed["drain"]["events_received"] == 12
        assert managed["drain"]["child_exited"]
        if tls:
            assert static["edge"]["graceful_shutdown"]
            assert managed["edge"]["graceful_shutdown"]
