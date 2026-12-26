"""Exercise managed transport measurements through standalone App Engine."""
import json
import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "benchmark_managed_transport.py"


@pytest.mark.skipif(os.name != "posix", reason="benchmark shutdown uses POSIX signals")
def test_managed_baseline_records_real_gateway_and_mcp_workloads():
    # Use the normal 275 ms stream span. With only 45 ms the second
    # session can still be connecting when the first one finishes.
    event_count = 12
    with subprocess.Popen(
        [sys.executable, str(SCRIPT), "--repetitions", "2", "--sessions", "2",
         "--upload-bytes", "65536", "--event-count", str(event_count), "--event-interval-ms", "25",
         "--slow-read-ms", "40"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=55)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
        assert process.returncode == 0, (stderr, stdout)

    report = json.loads(stdout)
    assert report["schema_version"] == 1
    assert report["engine"]["graceful_shutdown"]
    assert report["engine"]["process_isolation"] == "legacy"
    assert report["approval"]["unapproved_status"] == 409
    assert report["mcp"]["initialize"]["status"] == 200
    assert report["mcp"]["initialize"]["protocol_version"] == "2025-11-25"
    assert report["mcp"]["get_events_status"] == 405
    assert report["mcp"]["unauthenticated_status"] == 401
    assert report["mcp"]["after_revocation_status"] == 401
    assert report["mcp"]["ungranted_tool_denied"]
    assert "Bearer " not in stdout

    assert len(report["trials"]) == 2
    for trial in report["trials"]:
        assert trial["launch"]["cold_verified"]
        assert trial["launch"]["warm_verified"]
        assert len(trial["launch"]["warm_ms"]) == 1
        assert trial["upload"]["bytes"] == 65536
        assert trial["upload"]["digest_verified"]
        assert trial["finite_stream"]["event_count"] == event_count
        assert trial["finite_stream"]["first_event_ms"] > 0
        assert trial["slow_reader"]["event_count"] == event_count
        assert [s["event_count"] for s in trial["concurrent_streams"]["streams"]] == [event_count] * 2
        assert trial["concurrent_streams"]["overlap_ms"] > 0
        assert trial["mixed"]["short_finished_before_long"]
        assert trial["cancellation"]["upstream_state"] == "cancelled"
        assert trial["cancellation"]["upstream_cancel_ms"] >= 0
        assert trial["cancellation"]["session_responsive_after_abort"]
        assert trial["cancellation"]["same_child_after_abort"]
        assert trial["mcp"]["discovery"]["active_launches_before_and_after"] == [0, 0]
        assert trial["mcp"]["discovery"]["only_granted_tool"]
        assert trial["mcp"]["invocation"]["echo_verified"]
        assert trial["mcp"]["invocation"]["media_type"] == "application/json"
        assert not trial["mcp"]["invocation"]["session_header_present"]
        assert trial["cleanup"]["closed_sessions"] == 2
        assert trial["cleanup"]["launch_state"] == "stopped"
        assert trial["cleanup"]["child_exited"]
        assert trial["cleanup"]["active_launches"] == 0
