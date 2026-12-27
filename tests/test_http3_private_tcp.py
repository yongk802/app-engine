"""Standalone private TCP experiment, independent of the service profile."""
import gzip
import importlib
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "scripts" / "http3-buffer-lab"


@pytest.fixture(autouse=True)
def paths(monkeypatch):
    for directory in (ROOT / "scripts", LAB, LAB / "isolated"):
        monkeypatch.syspath_prepend(str(directory))


def test_guest_requires_a_real_arm64_kernel_and_no_truncated_payload():
    boot = importlib.import_module("private_vm")
    image = bytes(56)+b"ARMd"+bytes(4096)
    data = gzip.compress(image)
    prefix = struct.pack("<8sII8x8s", b"MZ\0\0zimg", 32, len(data), b"gzip")
    assert boot.image_from_kernel(prefix+data) == image
    for value in (data, prefix+data[:-4], prefix+gzip.compress(bytes(8192)), bytes(64)):
        with pytest.raises(ValueError):
            boot.image_from_kernel(value)


def test_guest_initramfs_overlay_contains_only_the_approved_bootstrap():
    boot = importlib.import_module("private_vm")
    payload = b"#!/bin/sh\nexit 1\n"
    record = boot.entrypoint(payload)
    assert record.startswith(b"070701")
    assert record.count(b"lab-init\0") == record.count(b"TRAILER!!!\0") == 1
    assert payload in record and len(record) % 512 == 0
    with pytest.raises(ValueError):
        boot.entrypoint(b"echo not-an-init")


@pytest.mark.parametrize("profile", ["private", "private-control"])
def test_single_cpu_per_role_including_all_threads_and_off_path_helpers(profile):
    vm = importlib.import_module("dispatch_vm")
    scheduling = importlib.import_module("http3_dispatch_scheduling")
    assert vm.masks(profile, {0, 1, 2, 3}) == ({3}, {0})
    with pytest.raises(ValueError):
        vm.masks(profile, {0, 1, 2})
    observed = {"edge": [2, 2], "app": [4], "engine": [8, 8], "client": [1, 1], "sampler": [1],
                "nginx": [1, 1], "heartbeat": [1]}
    assert scheduling.placed(observed, profile)
    for role, values in observed.items():
        assert not scheduling.placed({**observed, role: [*values, 15]}, profile)
        assert not scheduling.placed({**observed, role: []}, profile)
        assert not scheduling.placed({k: v for k, v in observed.items() if k != role}, profile)


def test_host_requires_new_trial_and_owner_only_regular_key(tmp_path):
    isolated = importlib.import_module("private_vm")
    lab = tmp_path / "lab"
    lab.mkdir()
    secret = tmp_path / "key"
    secret.write_text("test-only")
    secret.chmod(0o644)
    hardlink = lab / "key"
    with pytest.raises(ValueError):
        isolated.link_input(secret, hardlink, secret=True)
    secret.chmod(0o600)
    alias = tmp_path / "alias"
    alias.symlink_to(secret)
    with pytest.raises(ValueError):
        isolated.link_input(alias, hardlink, secret=True)
    isolated.link_input(secret, hardlink, secret=True)
    assert secret.samefile(hardlink)
    with pytest.raises(FileExistsError):
        isolated.link_input(secret, hardlink, secret=True)
    for name in ("", "../file", "a.b", "a\n", "CAPS", "lab"):
        with pytest.raises(ValueError):
            isolated.destination(tmp_path, name)
    assert isolated.destination(tmp_path, "trial-1") == tmp_path / "trial-1"


@pytest.mark.parametrize("enabled", [False, True])
def test_private_listener_policy_at_bind_and_accept(enabled):
    import socket
    from contextlib import ExitStack

    from app_engine import http3_lab

    option = (socket.IPPROTO_TCP, socket.TCP_NODELAY)
    with ExitStack() as stack:
        listener = http3_lab._bind(stack, 0, nodelay=enabled)
        assert bool(listener.getsockopt(*option)) is enabled
        listener.listen(1)
        caller = stack.enter_context(socket.create_connection(listener.getsockname(), timeout=1))
        private = stack.enter_context(listener.accept()[0])
        assert bool(private.getsockopt(*option)) is enabled
        assert not caller.getsockopt(*option)  # no change to the unrelated caller
        assert listener.getsockname()[0] == "127.0.0.1"


def test_private_listener_reasserts_after_inheritance_and_closes_on_failure(monkeypatch):
    import socket

    from app_engine.http3_private_tcp import PrivateListener

    class RefusesOption:
        closed = False

        def setsockopt(self, *args):
            assert args == (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            raise OSError("test")

        def close(self):
            self.closed = True

    refused = RefusesOption()
    monkeypatch.setattr(socket.socket, "accept", lambda _: (refused, ("127.0.0.1", 1)))
    with PrivateListener() as listener, pytest.raises(OSError):
        listener.accept()
    assert refused.closed


def test_audit_detects_an_unset_private_socket_without_fixing_the_observation():
    import socket

    audit = importlib.import_module("private_tcp").Audit(True)
    with socket.socket() as connection:
        with pytest.raises(RuntimeError, match="TCP_NODELAY"):
            audit.record("managed_client", connection)
        assert audit.counts == {"managed_client": [1, 0]}
        assert connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) == 0


def test_mcp_location_uses_the_private_tls_nodelay_branch():
    template = (ROOT / "scripts/http3-edge/nginx-mcp-backhaul.conf.example").read_text()
    for directive in ("tcp_nodelay on;", "proxy_ssl_session_reuse on;", "proxy_ssl_verify on;",
                      "proxy_ssl_protocols TLSv1.3;"):
        assert directive in template.splitlines()
