"""Check grant changes, an interrupted stream and contract cases offline."""
import hashlib
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
SHA = {
    "principal-c26b85b.json": "62fd4554e88aa101da6186dbe9c85969e9494ae4d83e56d58d63ef55b9099eec",
    "reconnect-0d73380.json": "f518d6dd67d9bdc2e554a9f1df65531d7cd771ea2eb7cb13ae6bc006f1a3cafe",
    "mcp-revocation-305f5ad.json": "f4eef0beed1a175c761f51be7a011fa2e8900c2996b170c38ed705e5c7144918",
    "asgi-manifest-af6cfad.json": "fb1a63d2188aae5e3f489061b5fd1b86073c3e792a3a0b500e4ae20a001a8a03",
    "asgi-first-af6cfad.json": "8ea9ac64b61d60cf7e9d2ad4384a4d6f581535d816a3810b6669066656621409",
    "asgi-second-af6cfad.json": "8ea9ac64b61d60cf7e9d2ad4384a4d6f581535d816a3810b6669066656621409",
    "asgi-contract-tests-af6cfad.json": "d4c9646759a547819872457523bd591bf0ade2a96e13d48d0864c5489c1cbbb7",
}


def saved(name):
    raw = (RESULTS / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SHA[name]
    data = json.loads(raw)
    if "release" in data:
        assert data["go_default"] is False
        assert data["release"] == "BLOCKED"
    return data


def test_player_revocation_while_waiting_for_first_chunk():
    row = saved("principal-c26b85b.json")
    assert row["status"] == "PASS" and row["qualification"] == "BLOCKED"
    assert row["source"]["revision"] == "c26b85b134f227959c7d827e43ff5b50e5e41544"
    assert row["scope"] == "app_asgi" and row["test"] == "Q-S02"
    assert row["principals"] == row["app_origins"] == 2
    assert row["shared_child"] and row["owner_after"] == 200
    for phase, status, effects in (("allowed", 200, 1), ("revoked", 404, 0)):
        trial = row[phase]
        assert trial["first_chunk_bytes"] == 4096 and trial["owner_update_before_release"]
        assert trial["status"] == status
        assert trial["dispatches"] == trial["effects"] == effects
    assert row["other_lease"] == row["subsequent_denied"] == 404
    assert row["other_origin"] == 403 and row["restored_same_lease"] == 200
    assert row["total_effects"] == row["total_dispatches"] == 2
    assert all(row[k] for k in ("orderly_exit", "ledger_empty", "managed_child_released", "removed"))


def test_mcp_grant_is_checked_on_next_call():
    row = saved("mcp-revocation-305f5ad.json")
    assert row["status"] == "PASS" and row["test_id"] == "Q-S03"
    assert row["inputs"]["source"] == "305f5ade48ddfc1c0f62eb28df91c4e105803bc6"
    assert row["owner_http"] == "3" and row["owner_requests"] == 10
    assert row["mcp_http"] == "1.1" and row["gateway_requests"] == 8
    assert row["outer_group"] == "X25519" and row["private_group"] == "X25519MLKEM768"
    assert row["target_before"] == row["sibling_before"] == row["sibling_after"] == 200
    assert row["owner_delete"] == 204 and row["revoked_call"] == 401
    assert row["role_controls"] == [400, 403, 401] and row["discovery_only_denials"] == 2
    assert row["revoked_dispatches"] == row["control_dispatches"] == row["revoked_effects"] == 0
    assert row["effects_before"] == 2 and row["total_effects"] == row["total_dispatches"] == 3
    assert row["rebound_udp"] == 1 and row["released_tcp"] == 5
    assert 0 < row["cleanup_ns"] <= 10_000_000_000


def test_reconnect_timing_and_scope():
    row = saved("reconnect-0d73380.json")
    assert row["status"] == "PASS" and row["test_id"] == "Q-R03"
    assert row["inputs"]["source"] == row["inputs"]["edge"]["revision"] == "0d73380739bc2321676b67fea5dd4ee53fc2db48"
    assert row["h3"] == "NOT TESTED" and row["network_lab_credit"] is False
    assert row["h2_connections"] == row["h2_exchanges"] == 2
    assert row["same_child"] and row["fresh_status"] == 200 and row["refused_handshakes"] == 1
    assert row["interrupted"] == "incomplete" and row["upstream"] == "cancelled"
    assert row["automatic_replays"] == 0 and row["stream_asgi"] == "peer_lost"
    offsets = row["offsets_ns"]
    assert offsets["first"] < offsets["cut"] < offsets["denied"] < offsets["restored"]
    assert offsets["cut"] < offsets["lost"] <= offsets["cancelled"] < offsets["restored"]
    assert 0 < offsets["authorized"] - offsets["restored"] == row["reconnect_ns"] <= 2_000_000_000
    assert row["child_exited"] and row["relay_released"] and row["lease_invalidated"]
    assert 0 < row["shutdown_ns"] < row["cleanup_ns"] == offsets["cleaned"] <= 10_000_000_000
    assert all(row["resources"][k] == 0 for k in (
        "busy_buffers", "edge_active", "ledger_entries", "live_process_groups",
        "recovery_attempts", "runtime_active",
    ))


def test_every_asgi_case_matches_the_registered_outcome():
    tests = saved("asgi-contract-tests-af6cfad.json")
    assert tests["source"] == "af6cfadca069ccb6ae11a1e613685375a1bd5a8b"
    assert tests["unchanged_source"] and tests["result"].startswith("10 passed")
    plan = saved("asgi-manifest-af6cfad.json")
    record = saved("asgi-first-af6cfad.json")
    assert record == saved("asgi-second-af6cfad.json")
    assert SHA["asgi-first-af6cfad.json"] == SHA["asgi-second-af6cfad.json"]
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    assert hashlib.sha256(encoded).hexdigest() == record["manifest_sha256"]
    assert record["manifest"] == plan and plan["test_id"] == "Q-S07"
    assert record["result"] == "PASS" and record["gate"] == "BLOCKED"
    assert not any(record[k] for k in ("qualification_credit", "production", "provider_conformance"))
    expected = {(p, c["name"]): c["expect"] for p in plan["profiles"] for c in plan["cases"]}
    assert len(expected) == len(record["rows"]) == 96
    for row in record["rows"]:
        assert row["result"] == "PASS" and row["cleanups"] == 1
        assert row["status"] == expected.pop((row["profile"], row["case"]))
        assert row["cancelled"] is (row["status"] is None)
        assert row["effects"] == int(row["status"] == 200)
    assert not expected
    assert record["totals"] == {
        "allowed": 69, "refused": 24, "cancelled": 3, "deadline_refusals": 3, "effects": 69,
        "cancelled_effects": 0, "refused_effects": 0, "mismatches": 0, "not_tested": 0,
        "unexpected_exceptions": 0, "watchdog_timeouts": 0,
    }
