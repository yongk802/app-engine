"""Recorded macOS active-shutdown subcase only."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"


def read(name, sha, revision="d7abe45"):
    path = ROOT / f"drain-{name}-{revision}.json"
    assert not path.is_symlink()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha
    return json.loads(data)


def test_active_streams_survived_shutdown():
    run = read("macos", "d1ab56a436df19a6363a3f2ec8f47ea44a432a1bbd3fedc08ca40507ee26db9a")
    suite = read("tests", "190acccceb702d35d61246487eb34aeb49d6f788fe8d95cea8c3f79bfd2ddf36")
    assert suite["source"] == run["inputs"]["source"] == "d7abe4573decf9252bfbd5136d10b9a64a609834"
    assert suite["unchanged_source"] and suite["result"].startswith("34 passed")
    assert_drained(run)


def test_upgraded_edge_drained_the_same_stream_fixture():
    run = read("macos", "06cd663b1c7e4bae1ce3a3efb9a69a299ffa1184e502d492fded167038429e07", "e9502dd")
    assert run["inputs"]["source"] == run["inputs"]["edge"]["revision"] == "e9502dd0d6167bb3336f3373a328b7415c17e69c"
    assert run["inputs"]["edge"]["sha256"] == "091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1"
    assert_drained(run)


def assert_drained(run):
    assert run["go_enabled_by_default"] is False and run["status"] == "PASS"
    expected = {"direct": "1.1", "asgi": "1.1", "edge-h1": "1.1", "edge-h2": "2", "edge-h3": "3"}
    assert set(run["profiles"]) == set(expected)
    for name, proto in expected.items():
        profile = run["profiles"][name]
        assert profile["status"] == "PASS" and profile["http"] == proto
        row = profile["evidence"]
        assert row["bytes"] == 197462 and row["events"] == 24 and 0 < row["emitted_when_probed"] < 24
        assert row["sha256"] == "31490230671c09032856c2462491bb2e03c4f7e8493ea10e16aed53c7a7f9cba"
        assert len(row["later_events_ns"]) == 23 and row["first_ns"] < 0
        assert 0 <= row["sent_ns"] <= row["later_events_ns"][0] <= row["later_events_ns"][-1]
        assert row["later_events_ns"][-1] <= row["client_eof_ns"] <= row["drain_ns"] <= 5_000_000_000
        assert row["drain_ns"] <= row["cleanup_ns"] <= 10_000_000_000
        resources = row["resources"]
        assert resources["live_process_groups"] == resources["ledger_entries"] == 0
        assert resources["stream_status"] == 200 and resources["runtime_active"] == 0
        edge = name.startswith("edge-")
        # The pinned standalone Uvicorn re-raises SIGTERM after completing lifespan.
        assert row["engine_exit"] == (0 if edge else -15) and resources["launch"] == "stopped"
        assert resources["udp_rebound"] == int(edge) and resources["tcp_refused"] == 2 + int(edge)
        assert resources["processes_exited"] == ["engine", "managed_child"] + (["edge"] if edge else [])
        if edge:
            assert resources["busy_response_buffers"] == resources["edge_active"] == 0
            assert resources["frontend_group"] == resources["private_group"] == "X25519MLKEM768"
