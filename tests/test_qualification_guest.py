"""Offline checks of the private guest contract. Never boot from unit tests."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUEST = ROOT / "scripts/transport-guest"


@pytest.fixture
def vm():
    spec = importlib.util.spec_from_file_location("qualification_vm", GUEST / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def result():
    return {"status": "PASS", "phase": "complete", "no_grant": True, "approval_required": True, "approved": True,
            "proxied": True, "active_units": 1, "systemd": True, "cgroup": True, "revoked": True,
            "prior_session": True, "remaining_units": 0}


def inventory():
    return {"kernel": "6.18.60-0-virt", "systemd": 257, "python": "3.15.2", "host": "aarch64", "landlock": 6,
            "cgroup": True, "seccomp": True, "bpf": True, "network_devices": 0, "shares": 0, "locked": True}


def output(meta=None, message=None, end=0):
    return ("kernel noise hidden\r\nAE_GUEST_STAGE services\nAE_GUEST_META " + json.dumps(meta or inventory())
            + "\r\nAE_V3_RESULT " + json.dumps(message or result()) + f"\nAE_GUEST_EXIT {end}\n").encode()


def test_guest_success_needs_both_result_and_exit(vm):
    actual = vm.parse(output(), "permissions")
    assert actual["status"] == "PASS"
    assert actual["permissions"] == result() and actual["environment"] == inventory()
    assert "kernel noise" not in json.dumps(actual)
    for noise in (b"", b"AE_GUEST_EXIT 0\n", output(end=1), output().split(b"AE_GUEST_EXIT")[0],
                  output() + output(), output(message={**result(), "remaining_units": 1}),
                  output(message={**result(), "active_units": True})):
        assert vm.parse(noise, "permissions")["status"] != "PASS"


@pytest.mark.parametrize("key,bad", [("network_devices", 1), ("shares", 1), ("landlock", 3),
                                     ("cgroup", False), ("host", "PRIVATE"), ("locked", False),
                                     ("seccomp", False), ("bpf", False), ("details", "PRIVATE")])
def test_bad_inventory_cannot_pass_or_escape(vm, key, bad):
    data = vm.parse(output(meta={**inventory(), key: bad}), "permissions")
    assert data["status"] != "PASS" and "PRIVATE" not in json.dumps(data)


def test_guard_failure_stays_blocked_and_malformed_error_is_suppressed(vm):
    safe = {"status": "BLOCKED", "phase": "guard"}
    assert vm.parse(output(message=safe, end=1), "permissions")["status"] == "BLOCKED"
    for change in ({"phase": "sensitive-text"}, {"secret": "sensitive-text"}):
        data = vm.parse(output(message={**safe, **change}, end=1), "permissions")
        assert data["status"] != "PASS" and "sensitive-text" not in json.dumps(data)


def test_unchanged_source_only_and_read_only_disks(vm, tmp_path):
    marker = tmp_path / "kernel"
    marker.write_bytes(b"test")
    with pytest.raises(ValueError):
        vm.check_input(marker, "1" * 64)
    alias = tmp_path / "link"
    try:
        alias.symlink_to(marker)
    except OSError:
        pytest.skip("filesystem lacks symlinks")
    with pytest.raises(ValueError):
        vm.check_input(alias, vm.digest(marker))
    swift = (GUEST / "guest.swift").read_text()
    for control in ("config.networkDevices = []", "config.directorySharingDevices = []", "readOnly: true",
                    "fileHandleForReading: nil"):
        assert control in swift
    assert "readOnly: false" not in swift


@pytest.mark.parametrize("name", ["init.sh", "service.sh"])
def test_guest_entrypoints_are_guarded_and_parse_without_execution(name):
    path = GUEST / name
    script = path.read_text()
    assert "ae_disposable" in script and "/proc/cmdline" in script
    assert "rdinit=/lab-init" in script and "systemctl restart" not in script
    if os.name == "posix":
        subprocess.run(["bash" if name == "service.sh" else "sh", "-n", path], check=True, timeout=4)
