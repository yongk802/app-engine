"""Frozen arm64 inventory and permission reports from single-use guests."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
PIN = "3a409935113338d6bea64b7758a81449bfe4e351"
FILES = {
    "linux-inventory-1": "f2a5e622da5e204d4d36cb9b7c0217eac3eb1a1f164ec3679eebd31a908bec99",
    "linux-inventory-2": "02a8334dcd81a9657b09d792c20737d5b3ef3e6132bd8feab052cb84826b47b0",
    "linux-permissions-1": "04c26ec1a2fbd8f563c76a7cc2dfb7ae72ca52266fc061a1fb8aaf87379e2359",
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
