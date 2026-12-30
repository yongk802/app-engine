"""Replay timing and correctness claims from the isolated macOS lab."""
import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
SHA = {
    "ack-e9502dd": "888553cec6246b7d35e7d2aef23c616e181a19088edebf7a3ae20d6ee588fbc2",
    "cancel-smoke-e9502dd": "ffff95dec014ade29256d93baa7dcb588b32ddda381b85177d8a7dbd0f3499f5",
    "cancel-e9502dd": "7ea71da111a3fb0ef295ed5d65726e4f81896cc3ac89954cdf0df303e1edbb13",
    "restart-e9502dd": "4a9ee75b8edbe446a4561651a21d7f1699626500bc78d37ae0b3a0616aca10c3",
    "restart-preflight-e9502dd": "100804a32d00d294eb9f60d3b1f7b2e74f9aab8ccef1833330ec08250515f5aa",
    "cancel-smoke-e5af2e8": "f18e935205568aab857ad86f5ea9cbcfa6ed32b0138ff060b12218cfe6dfe215",
    "cancel-e5af2e8": "d5f8f14b98b0503a779bec927ae43cb0bf6e72964273f4a233f9ddcd66884c4a",
    "ack-c6aa4b6": "32d3e3812c563cbc3312733b5fa76db5fc47bb1e5415c05049aae75116b49fb0",
    "restart-bd6f64a": "26a951fd25f0db0af4af1a7c98335867d5303437c4926e5de83ca23f9f195df6",
    "restart-preflight-bd6f64a": "70cb80cf6528fa7a070075f638ffcd73101e3f34ea5e70124bfc1d288847175b",
    "cancel-tests-e5af2e8": "9b826c7ee3c99c05a47d0ee598b47c7918c3ecf7d48a2d3cb2b74aceeef5d113",
    "ack-tests-c6aa4b6": "cb5d5be834029b346275ce4feb4bc89bb234fb5be32c68781d3bace35d4510b6",
    "restart-tests-bd6f64a": "590007db89046da5be2c9fa0a8aed95386f3bf2ee0d08d7ccc34b9b35161bfb7",
    "cancel-tests-1fc1aab": "524ab6af2155e5e2ab41b7fc454df6b95cb2defe3a2939accf994304297807d4",
}


def receipt(name):
    raw = (RESULTS / f"{name}.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SHA[name]
    for field in (b"PRIVATE KEY", b"CLIENT_RANDOM", b"TRAFFIC_SECRET", b"Bearer ", b"/Users/",
                  b"cookie:", b"ae_scoped_", b'"execution_id"', b'"session_id"', b'"request_id"'):
        assert field not in raw
    obj = json.loads(raw)
    if "release" in obj:
        assert obj["go_default"] is False and obj["release"] == "BLOCKED"
    return obj


@pytest.mark.parametrize("revision", ["e5af2e88d8a89a1fe824c3dbcb39d89c3627727d", STAGED])
def test_cancel_observations_match_each_predeclared_block(revision):
    trial, full = receipt("cancel-smoke-" + revision[:7]), receipt("cancel-" + revision[:7])
    assert trial["status"] == "SMOKE" and trial["samples"] == 2
    assert all(p["p95_ns"] is None and p["count"] == 2 for p in trial["profiles"].values())
    assert full["status"] == "PASS" and full["samples"] == 200
    assert full["primary_impairment"] == "NOT TESTED"
    assert trial["inputs"] == full["inputs"]
    assert full["inputs"]["source"] == full["inputs"]["edge"]["revision"] == revision
    assert full["inputs"]["client"]["revision"] == revision
    assert full["platform"] == ["Darwin", "arm64"]
    assert set(full["profiles"]) == {"direct", "asgi", "edge-h1", "edge-h2", "edge-h3"}
    for profile, result in full["profiles"].items():
        rows = []
        assert result["status"] == "PASS" and result["unproved_overlap"] == 0
        blocks = result["blocks"]
        assert [b["ordinal"] for b in blocks] == [1, 2, 3, 4, 5]
        for block in blocks:
            assert block["stage"] == "complete"
            assert block["same_child_before_release"] and block["lease_invalidated"] and block["stopped"]
            assert 0 < block["shutdown_ns"] <= block["cleanup_ns"] <= block["all_work_ns"] <= 10_000_000_000
            client, resources = block["client"], block["resources"]
            assert not client["reason"] and client["denied"] > 0 and 0 < client["reconnect_ns"] <= 2_000_000_000
            if profile in ("edge-h2", "edge-h3"):
                assert client["connections"] == 1
            else:
                assert client["connections"] > 1
            assert resources["ledger_entries"] == resources["live_process_groups"] == 0
            assert resources["runtime_active"] == resources["recovery_attempts"] == 0
            if profile.startswith("edge-"):
                assert resources["edge_active"] == resources["busy_buffers"] == 0
                assert resources["alpn"] == {"edge-h1": "http/1.1", "edge-h2": "h2", "edge-h3": "h3"}[profile]
                assert resources["udp_rebound"] == 1 and resources["tcp_refused"] == 3
            assert len(client["observations"]) == 40
            for item in client["observations"]:
                assert item["sibling_later"] and 0 < item["events"] < 200 and item["polls"] > 0
                rows.append(item["upper_ns"])
        assert len(rows) == result["count"] == 200
        assert max(b["client"]["reconnect_ns"] for b in blocks) == result["reconnect_ns"]
        assert max(b["all_work_ns"] for b in blocks) == result["all_work_ns_max"]
        assert 0 < min(rows) <= sorted(rows)[189] == result["p95_ns"] <= 100_000_000


@pytest.mark.parametrize("revision", ["c6aa4b602033405fa7aca7587cb5e037b360826e", STAGED])
def test_ack_is_one_write_and_a_second_distinct_race(revision):
    report = receipt("ack-" + revision[:7])
    assert report["status"] == "PASS" and report["inputs"]["source"] == revision
    assert report["authority_controls"] == [400, 403, 401]
    assert report["foreign_credential_refusals"] == 3 and report["other_app_refusals"] == 1
    assert report["lost_ack"] == report["late_cancel"] == report["race"] == "committed"
    assert report["effects"] == 2 and report["race_effects"] == 1
    assert report["retry_effects"] == 0 and report["retries"] == 1
    timeline = report["timeline_ns"]
    assert 0 < timeline["publication"] <= timeline["drop_start"] < timeline["dropped"] < timeline["recovered"]
    assert 0 < report["reconnect_ns"] == timeline["recovered"] - timeline["drop_start"] <= 2_000_000_000
    assert 0 < report["cleanup_ns"] == timeline["removed"] - timeline["shutdown"] <= 10_000_000_000
    assert report["edge_completed"] == report["edge_active_connections"] == report["edge_active_exchanges"] == 0
    assert report["incomplete_launches"] == report["recovery_attempts"] == report["busy_response_buffers"] == 0


@pytest.mark.parametrize("revision", ["bd6f64a420a11b22fb0537c31cb8ea70b62b0c46", STAGED])
def test_restart_reports_loss_and_unknown_outcomes_and_preserved_state(revision):
    name = "restart-" + revision[:7]
    run = receipt(name)
    manifest = receipt("restart-preflight-" + revision[:7])
    assert manifest["receipt_sha256"] == SHA[name]
    assert manifest["inputs"]["source"] == manifest["inputs"]["edge"]["revision"] == revision
    assert run["status"] == "PASS" and run["cleanup"] == "verified"
    data = run["evidence"]
    app, edge, runtime, final = (data[k] for k in ("managed_child", "go_edge", "execution", "final"))
    assert app["effects"] == edge["effects"] == 1
    assert app["http"] == 502 and app["outcome"] == "unknown" and app["stale"] == 409
    assert edge["supervisor_exit"] == 1 and edge["outcome"] == "lost"
    assert runtime["stale"] == edge["stale"] == 404
    assert runtime["retries"] == runtime["committed"] == 1 and runtime["outcome"] == "unknown"
    assert runtime["unchanged_save"] and runtime["revoke_http"] == 401
    for item in (app, edge, runtime):
        assert 0 < item["retired_ns"] <= 10_000_000_000
        assert 0 < item["reconnect_ns"] == item["recovered_ns"] - item["ready_ns"] <= 2_000_000_000
    assert final["ledger_entries"] == final["live_groups"] == final["active_exchanges"] == 0
    assert 0 < final["drain_ns"] <= final["cleanup_ns"] <= 10_000_000_000


def test_focused_results_keep_their_own_sources():
    for key, n in (("ack-tests-c6aa4b6", 19), ("restart-tests-bd6f64a", 41),
                   ("cancel-tests-e5af2e8", 57), ("cancel-tests-1fc1aab", 64)):
        row = receipt(key)
        assert row["unchanged_source"] and row["result"].startswith(f"{n} passed")
        assert row["source"].startswith(key.rsplit("-", 1)[-1])
