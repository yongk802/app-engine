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
    stages = "".join(f"AE_GUEST_STAGE {step}\n" for step in ("init", "disks", "image", "payload", "systemd", "services"))
    return ("kernel noise hidden\r\n" + stages + "AE_GUEST_META " + json.dumps(meta or inventory())
            + "\r\nAE_GUEST_STAGE provision\nAE_GUEST_STAGE permissions\nAE_V3_RESULT "
            + json.dumps(message or result()) + f"\nAE_GUEST_EXIT {end}\n").encode()


def test_markers_require_exact_order_unique_fields_and_matching_role(vm):
    raw = output()
    inv = raw.partition(b"AE_GUEST_STAGE provision")[0] + b"AE_GUEST_EXIT 0\n"
    assert vm.parse(inv, "inventory")["status"] == "PASS"
    prefixed = inv.replace(b"AE_GUEST_STAGE services", b"bannerAE_GUEST_STAGE services")
    blocked = vm.parse(prefixed, "inventory")
    assert blocked["status"] == "BLOCKED" and "services" not in blocked["markers"]
    assert "AE_GUEST_META" in blocked["markers"] and "banner" not in json.dumps(blocked)
    assert vm.parse(prefixed.replace(b"bannerAE_", b"banner\nAE_"), "inventory")["status"] == "PASS"
    assert vm.parse(raw, "inventory")["status"] == "BLOCKED"
    assert vm.parse(inv, "permissions")["status"] == "BLOCKED"
    for invalid in (
        raw.replace(b"AE_GUEST_STAGE permissions\n", b""),
        raw.replace(b"AE_GUEST_STAGE permissions", b"AE_GUEST_STAGE provision"),
        raw.replace(b"AE_GUEST_STAGE image", b"AE_GUEST_STAGE bogus"),
        raw.replace(b'{"kernel":', b'{"kernel": "0.0.0", "kernel":'),
        raw.replace(b'{"status":', b'{"status": "FAIL", "status":'),
        b"AE_GUEST_EXIT 0\n" + raw.split(b"AE_GUEST_EXIT")[0],
        raw + b"AE_GUEST_STAGE provision\n",
    ):
        assert vm.parse(invalid, "permissions")["status"] == "BLOCKED"


def test_guest_checks_prerequisites_before_provisioning():
    spec = importlib.util.spec_from_file_location("guest_inventory", GUEST / "platform_probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    assert probe.supported(inventory())
    for key, value in (("landlock", 3), ("seccomp", False), ("locked", False), ("cgroup", False),
                       ("shares", 1), ("network_devices", 1), ("bpf", False)):
        assert not probe.supported({**inventory(), key: value})
    shell = (GUEST / "service.sh").read_text()
    assert shell.index("platform_probe.py") < shell.index("groupadd")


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
    staged = tmp_path / "pinned"
    with pytest.raises(ValueError):
        vm.stage_input(marker, staged, "1" * 64)
    assert not staged.exists()
    alias = tmp_path / "link"
    try:
        alias.symlink_to(marker)
    except OSError:
        pytest.skip("filesystem lacks symlinks")
    with pytest.raises(ValueError):
        vm.stage_input(alias, staged, vm.digest(marker))
    vm.stage_input(marker, staged, vm.digest(marker))
    marker.write_bytes(b"changed")
    assert staged.read_bytes() == b"test"
    assert staged.stat().st_mode & 0o777 == 0o400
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
