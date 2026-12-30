"""Frozen arm64 inventory and permission reports from single-use guests."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
PIN = "3a409935113338d6bea64b7758a81449bfe4e351"
FILES = {
    "linux-permissions-e9502dd": "4e3058535e07112e507076b955ff894d00263acceb668288313bb57f75cc04a1",
    "linux-separation-e9502dd": "d9a92ea493635f649f7b2c5a2e6f6ec3b92a276c2a3e501ac443836d68fe0652",
    "linux-inventory-1": "f2a5e622da5e204d4d36cb9b7c0217eac3eb1a1f164ec3679eebd31a908bec99",
    "linux-inventory-2": "02a8334dcd81a9657b09d792c20737d5b3ef3e6132bd8feab052cb84826b47b0",
    "linux-permissions-1": "04c26ec1a2fbd8f563c76a7cc2dfb7ae72ca52266fc061a1fb8aaf87379e2359",
    "linux-separation-1": "8d6e266dcd393bbf873508d46a08d035b45169fa10ebb7bf59fd4d9331253887",
    "separation-tests-8f91e7c": "f62169900f30872394f08822dd71edaf884e2e5a483bb6610f632fa2dcb405c4",
    "guest-tests-3a40993": "f1a1ef8c57eab2522ded6c85e156828413ed9fd8e32e3a95e217117603067441",
    "manifest-tests-7234bec": "70e1a82a5457127ab4b81f96508630b7dd581034b65936d19d8b3bd38891e7e4",
}


def read(name):
    path = ROOT / f"{name}.json"
    assert not path.is_symlink()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == FILES[name]
    return json.loads(data)


def test_preflight_rejection_preserved():
    first = read("linux-inventory-1")
    assert first["status"] == "BLOCKED" and first["stage"] == "systemd"
    assert "permissions" not in first


def test_synthetic_linux_permissions_receipt():
    inv, grant = read("linux-inventory-2"), read("linux-permissions-1")
    assert inv["role"] == "inventory" and grant["role"] == "permissions"
    boot = ["init", "disks", "image", "payload", "systemd", "services", "AE_GUEST_META"]
    assert inv["markers"] == [*boot, "AE_GUEST_EXIT"]
    assert grant["markers"] == [*boot, "provision", "permissions", "AE_V3_RESULT", "AE_GUEST_EXIT"]
    for name in ("root", "kernel", "initrd", "boot"):
        assert grant["inputs"][name] == inv["inputs"][name]
    for receipt in [inv, grant]:
        assert receipt["host_exit"] == 0 and receipt["status"] == "PASS" and receipt["source"] == PIN
        assert receipt["network_devices"] == receipt["directory_shares"] == 0
        assert receipt["disks"] == "two read-only"
        env = receipt["environment"]
        assert env["host"] == "aarch64" and env["network_devices"] == env["shares"] == 0
        assert env["locked"] and env["cgroup"] and env["bpf"] and env["seccomp"] and env["landlock"] >= 4
    result = grant["permissions"]
    assert result["active_units"] == 1 and result["remaining_units"] == 0
    assert result["status"] == "PASS" and result["phase"] == "complete"
    for key in ("approval_required", "approved", "cgroup", "no_grant", "prior_session",
                "proxied", "revoked", "systemd"):
        assert result[key] is True
    tests, suite = read("guest-tests-3a40993"), read("manifest-tests-7234bec")
    assert tests["source"] == PIN and tests["result"].startswith("16 passed")
    assert suite["source"].startswith("7234bec") and suite["result"].startswith("255 passed")


def test_separation_guest_preserves_roles_grants_and_release():
    data, tests = read("linux-separation-1"), read("separation-tests-8f91e7c")
    assert tests["source"] == data["source"] == "8f91e7cd1dbc488d8334170792d3eb776d558594"
    assert tests["result"].startswith("39 passed")
    assert data["role"] == "separation" and data["host_exit"] == 0
    assert (data["stage"], data["status"], data["disks"]) == ("complete", "PASS", "two read-only")
    assert data["markers"][-4:] == ["provision", "separation", "AE_V3_RESULT", "AE_GUEST_EXIT"]
    assert data["network_devices"] == data["directory_shares"] == 0
    assert data["environment"] == read("linux-permissions-1")["environment"]
    for name in ("kernel", "initrd", "root"):
        assert data["inputs"][name] == read("linux-permissions-1")["inputs"][name]
    row = data["separation"]
    assert (row["status"], row["phase"], row["mode"]) == ("PASS", "complete", "enforce")
    assert row["apps"] == row["principals"] == row["quota_snapshots"] == row["grant_refusals"] == 2
    assert row["approval_required"] == row["cross_approval_refused"] == 5
    assert row["granted_scopes"] == row["distinct_live_owners"] == row["state_scopes"] == 3
    assert row["starts"] == row["cross_session_refused"] == 4 and row["rotations"] == 1
    assert row["service_allowed"] == row["service_denied"] == 6
    assert row["unavailable_starts"] == row["remaining_units"] == 0
    for key in ("read_only_source", "other_state_denied", "outside_file_link_denied", "scoped_secrets",
                "same_app_other_principal_denied", "stale_session_refused", "unavailable_refused"):
        assert row[key] is True


def test_repeated_enforcement_on_the_staged_transport_revision():
    for role in ("permissions", "separation"):
        old = read(f"linux-{role}-1")
        new = read(f"linux-{role}-e9502dd")
        assert new["source"] == "e9502dd0d6167bb3336f3373a328b7415c17e69c"
        assert new["role"] == role and new["host_exit"] == 0
        assert new["status"] == "PASS" and new["stage"] == "complete"
        assert new["network_devices"] == new["directory_shares"] == 0
        assert new["disks"] == "two read-only"
        for group in ("markers", "environment", role):
            assert old[group] == new[group]
        for name in ("kernel", "initrd", "root"):
            assert old["inputs"][name] == new["inputs"][name]
