"""Regression checks for bounded observations at pinned lab revisions."""
import hashlib
import json
import statistics
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
REV = "60731af230feb3bcbc82aa1994a3aac3d877a509"
DIGESTS = {
    "signals": "541f076c07f1848351a4437bd9592d9b8c5c25e39e869605bd1b06108425b0ce",
    "observation": "08e5395d400f2498b5f618348aaf6e7b5db38b5d67e2a46c6908291a0b31aadc",
    "diagnostics-go": "762e8c372648b23834551d2c87f662a68eee0ebf2ba4e2d5687d6cbcddcfa680",
    "policy": "da9c6cd3be9cdba66241bc1ce3524af940f4e4f207995cc97f9a3a0529ed316b",
    "provider": "7a7c6da9ab0afc4d677eac44d6a3ea367c9a1afa3d2a7e8e1406a830b1c038de",
}


def receipt(name):
    file = BASE / f"{name}-60731af.json"
    assert file.is_file() and not file.is_symlink()
    raw = file.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == DIGESTS[name]
    return json.loads(raw)


def test_observed_mcp_join_and_drain():
    data = receipt("signals")
    verify_joins(data, REV)


def test_join_and_drain_on_staged_go_edge():
    raw = (BASE / "signals-e9502dd.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "fc6ddee5f8add970e8644efeeb37ef6da06fe89544727adfb323a615de8bc3f1"
    data = json.loads(raw)
    assert data["edge"]["sha256"] == "091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1"
    verify_joins(data, "e9502dd0d6167bb3336f3373a328b7415c17e69c")


def verify_joins(data, revision):
    assert data["source"] == data["edge"]["revision"] == revision
    assert data["status"] == "PASS" and data["go_enabled_by_default"] is False
    for role in ("direct", "asgi", "edge"):
        lane = data["profiles"][role]
        assert lane["phases"] == ["runtime_ready", "draining", "stopped"]
        assert lane["runtime"]["reports"]["active"] == lane["runtime"]["cleanup"]["incomplete_launches"] == 0
        workload = lane["workload"]
        assert workload["events"] == 10 and workload["verified_upload_bytes"] == 1048576
        assert workload["same_child"] and workload["unchanged_repeat"] and workload["post_revocation"] == 401
        joined = lane["correlated"]
        assert len({item["execution"] for item in joined}) == 1 and joined[0]["execution"]
        assert [item["event"] for item in joined] == ["write_prepared", "write_committed", "write_reused"]
        assert len({item["engine"]["request_id"] for item in joined}) == 3
        if role == "edge":
            assert [item["edge"]["protocol"] for item in joined] == ["http/1.1", "h2", "h3"]
            for item in joined:
                assert item["edge"]["request_id"] == item["engine"]["request_id"]
                assert item["edge"]["outcome"] == "ok"
                for hop in ("frontend", "backhaul"):
                    meta = item["edge"][hop]
                    assert meta["version"] == "TLS1.3" and meta["group"] == "X25519MLKEM768"
                    assert meta["resumed"] is False
            pressure = lane["edge"]["pressure"]
            assert pressure["connections"]["active"] == pressure["exchanges"]["active"] == 0
    gateway = data["profiles"]["gateway"]
    assert gateway["role_separation"] and gateway["dedicated"] == 200 and gateway["browser"] == 401


def test_diagnostic_costs_are_recomputable_and_scoped():
    data, go = receipt("observation"), receipt("diagnostics-go")
    assert data["source"] == go["source"] == REV and go["tests"] == "PASS"
    assert data["go_enabled_by_default"] is False
    for role in ("direct_finite", "direct_stream", "asgi_finite", "asgi_stream"):
        lane = data["profiles"][role]
        assert lane["observations"] == 64 + 256 * 20
        assert [r["first"] for r in lane["blocks"]] == ["off", "on"] * 10
        delta = [r["on_ns"] - r["off_ns"] for r in lane["blocks"]]
        assert statistics.median(delta) == lane["median_incremental_ns"]
    for arm in ("off", "on"):
        samples = go["samples"][arm]
        assert len(samples) == 12
        for key, value in go["medians"][arm].items():
            assert statistics.median(s[key] for s in samples) == value


def test_redacted_policy_results_never_promote_the_lab():
    policy, provider = receipt("policy"), receipt("provider")
    for report in (policy, provider):
        assert report["release"] == "BLOCKED" and report["go_default"] is False
    strict = policy["results"]["hybrid_required"]
    assert strict["x25519_h3"]["dispatches"] == strict["x25519_front"]["dispatches"] == 0
    assert strict["h3"]["private"]["mtls"] is True
    assert strict["h3"]["private"]["group"] == strict["h3"]["front"]["group"] == "X25519MLKEM768"
    assert provider["results"]["idle"]["reconnect"] == 200
    for version in ("quic_v1", "quic_v2"):
        row = provider["results"]["simulated_early_data"][version]
        assert row["sent_packets"] > 0 and row["processed_packets"] == 0
