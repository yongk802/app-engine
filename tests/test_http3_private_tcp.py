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
    assert template.splitlines().count("proxy_http_version 1.1;") == 1
    for directive in ("tcp_nodelay on;", "proxy_ssl_session_reuse on;", "proxy_ssl_verify on;",
                      "proxy_ssl_protocols TLSv1.3;"):
        assert directive in template.splitlines()


def test_cancel_observer_preserves_primary_and_reports_only_missing_role(monkeypatch, tmp_path):
    import asyncio
    import json

    joint = importlib.import_module("joint_probe")
    verifier = importlib.import_module("verify_http3_resource_policy")
    monkeypatch.chdir(tmp_path)
    tmp_path.chmod(0o700)
    reader = joint.Reader(Path("."))
    try:
        class Missing:
            def __init__(self):
                self.pending = ["app", "edge"]

            def sendto(self, packet, address):
                self.query = packet

            def recvfrom(self, _):
                if not self.pending:
                    raise TimeoutError("never copy this text")
                return self.query + b"{}", self.pending.pop()

        with monkeypatch.context() as patch:
            patch.setattr(reader, "sock", Missing())
            with pytest.raises(joint.SampleTimeout) as err:
                reader.group()
    finally:
        reader.close()

    async def stalled():
        raise err.value

    receipt = {}
    primary = RuntimeError("pressure client exited with status 1")
    asyncio.run(verifier.finish_observer(stalled(), receipt, primary))
    assert receipt == {"observer_failure": "SampleTimeout", "missing_sources": ["engine"]}
    assert "never copy" not in json.dumps(receipt)
    with pytest.raises(joint.SampleTimeout):
        asyncio.run(verifier.finish_observer(stalled(), {}, None))


def test_failed_pressure_client_keeps_primary_stage_and_observer(monkeypatch, tmp_path):
    import asyncio
    import json
    from types import SimpleNamespace

    joint = importlib.import_module("joint_probe")
    verifier = importlib.import_module("verify_http3_resource_policy")

    class Process:
        returncode = 1

        def write(self, _):
            pass

        async def drain(self):
            pass

        def close(self):
            pass

        async def wait(self):
            return self.returncode

    async def launch(*args, **kwargs):
        process = Process()
        process.stdin = process
        return process

    async def scan(*args):
        return {}

    async def stall(*args):
        raise joint.SampleTimeout(["edge"])

    args = SimpleNamespace(incumbent=False, loss_every=200, live_buffers=True, phases={}, dispatch="private",
                           out=tmp_path, client="fake", wide_receiver=False, joint=True, joint_reader=None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(verifier, "resource_row", scan)
    monkeypatch.setattr(joint, "observe", stall)
    with pytest.raises(RuntimeError, match="pressure-h2 client exited with status 1"):
        asyncio.run(verifier.load(args, {"config": {}}, {}, mode="pressure-h2", hops={}))
    phase = json.loads(json.dumps(args.phases["pressure-h2"]))
    assert phase["client_exit"] == 1 and phase["missing_sources"] == ["edge"]
    assert phase["start_ns"] <= phase["end_ns"]


def test_cancel_series_uses_fresh_bounded_labels_and_keeps_original_phases(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    verify = importlib.import_module("verify_http3_resource_policy")
    calls = []

    async def run(args, auth, pids, *, mode, hops, label=None):
        calls.append((mode, auth["config"].get("Repetition"), label))
        return 1

    monkeypatch.setattr(verify, "load", run)
    args = SimpleNamespace(incumbent=False, live_buffers=True, backpressure=True, producer_queues=False,
                           saturate_credits=False, cancel_repetitions=2)
    auth, report = {"config": {}}, {"elapsed": {}}
    asyncio.run(verify.pressure_and_sustained(args, auth, {}, report, {}))
    assert auth == {"config": {}}
    assert calls[:2] == [("pressure-h2", None, None), ("pressure-h3", None, None)]
    assert calls[2:6] == [(f"pressure-h{p}", i, f"repeat-{i:02}-h{p}") for i in [1, 2] for p in [2, 3]]
    assert [c[0] for c in calls[-3:]] == ["pressure-aggregate", "pressure-duplex", "sustained"]
    assert len(report["elapsed"]) == len(calls)


def test_producer_terminal_does_not_depend_on_confirming_poll_or_store_arbitrary_names(tmp_path):
    import json
    from types import SimpleNamespace

    audit = importlib.import_module("private_tcp").Audit(True)
    observed = SimpleNamespace(observed_ns=321, event_count=1, state="cancelled")
    audit.probes = {"resource-pressure-h2": observed, "unrelated": observed,
                    "resource-pressure-h3-32": observed, "resource-pressure-h2-1-suffix": observed}
    path = tmp_path / "app-cancel.json"
    audit.terminals(path)
    assert json.loads(path.read_text()) == [[2, 0, 321, 1, True], [3, 32, 321, 1, True]]


def test_preboot_host_samples_preserve_calibration_and_order():
    schedule = importlib.import_module("http3_dispatch_scheduling")

    def convert(point):
        return point - 103

    rows = [[95, 3], [101, 2], [103, 5], [111, 4]]
    assert schedule.relative_host(rows, convert) == [(0, 5), (8, 4)]
    for malformed in ([[98, 1], *rows], [[94, -1], *rows], [*rows, [111, 9]]):
        with pytest.raises(ValueError):
            schedule.relative_host(malformed, convert)


def test_socket_receipt_requires_both_private_directions_and_separate_gateway():
    import copy

    check = importlib.import_module("http3_private_backhaul")
    meter = {
        "app": {"managed_listener": [1, 1], "managed_server": [10, 10]},
        "edge": {"probe": [1, 1], "browser_client": [82, 82]},
        "engine": {"managed_client": [9, 9], "health_client": [1, 1],
                   "browser_listener": [1, 1], "browser_server": [83, 83],
                   "mcp_listener": [1, 1], "mcp_server": [7, 7]},
    }
    assert check.socket_policy(meter, enabled=True)
    assert not check.socket_policy(meter, enabled=False)
    for role, counts in meter.items():
        for name in counts:
            private = copy.deepcopy(meter)
            private[role][name][1] -= 1
            assert not check.socket_policy(private, enabled=True)
            private[role].pop(name)
            assert not check.socket_policy(private, enabled=True)
    meter["engine"]["browser_server"] = [82, 82]
    assert not check.socket_policy(meter, enabled=True)


def test_real_cancellation_replay_rejects_independent_or_unmatched_evidence():
    import gzip
    import json

    check = importlib.import_module("http3_private_backhaul")
    folder = ROOT / "benchmarks/results/2026-12-27-http3-private-tcp/cancel-on"
    releases = json.loads((folder/"edge-cancel.json").read_text())
    events = json.loads((folder/"app-cancel.json").read_text())
    with gzip.open(folder / "pressure-h2.jsonl.gz") as stream:
        row = json.loads(stream.readline())
    result = check.cancellation(row, releases[0], events[0])
    assert result["confirmed"] == result["producer"] + result["poll"]
    for bad in ([*events[0][:-1], False], events[1]):
        with pytest.raises(ValueError):
            check.cancellation(row, releases[0], bad)
    for change in ({"client_cancel_ns": 1}, {"poll_finished_ns": 5}, {"cancel_stage": "poll_deadline"},
                   {"verified_upload_bytes": 1}, {"probe": "resource-pressure-h2-3"}):
        with pytest.raises(ValueError):
            check.cancellation({**row, **change}, releases[0], events[0])
    with pytest.raises(ValueError):
        check.cancellation(row, releases[1], events[0])
    with pytest.raises(ValueError):
        check.serial(folder, 31)


def test_cancel_receipts_are_diagnostics_with_verified_mcp_workload_and_loss():
    summary = importlib.import_module("summarize_http3_private_tcp")
    root = ROOT / "benchmarks/results/2026-12-27-http3-private-tcp"
    for name in ("cancel-on", "cancel-control"):
        record = summary.trial(root/name)
        assert record["role"] == "repetitions" and record["failed_checks"] == []
        assert record["serial"]["both"]["count"] == 66
        assert record["checks"]["socket_policy"] and record["checks"]["repeated_loss"]
        assert record["checks"]["placement"] and record["checks"]["joint_queue_checks"]
        assert record["outcomes"]["all_unexpected"] == 0


def test_moving_bytes_and_data_waiting_for_ack_cannot_fill_stable_bins():
    helper = importlib.import_module("http3_private_backhaul")

    def sample(stamp, unread, unsent, *, moving=False):
        return {"elapsed_s": stamp, "stable": not moving, "kernel": {
            "browser_backhaul:engine": [1, unread, 2400, unsent, 120, 8192, 0, 0, 0],
            "public_tcp:edge": [1, 100, 0, 0, 0, 0, 0, 0, 0],
        }}

    rows = [sample(299.9, 100, 0), sample(300, 0, 0), sample(420, 0, 1, moving=True),
            sample(600, 20, 0), sample(2099, 0, 50), sample(2100, 20, 0)]
    observed = helper.backlog_counts(rows)
    assert observed["moving"] == [1, 0, 0, 0, 0, 0]
    assert observed["stable"] == [0, 1, 0, 0, 0, 1]
    assert observed["moving_by_hop"] == {"browser_backhaul:engine": 1}


def test_negative_controls_cannot_be_silently_counted_as_matches():
    summary = importlib.import_module("summarize_http3_private_tcp")
    assert summary.LONG == ("control-1", "on-1", "on-2", "control-2")
    for name in ("timeout-before", "timeout-after", "direct-sustained", "other"):
        with pytest.raises(ValueError):
            summary.trial(Path(name))


def test_primary_observer_error_keeps_its_original_sampling_frame():
    import asyncio
    import traceback

    verifier = importlib.import_module("verify_http3_resource_policy")

    async def reject_kernel_reading():
        raise ValueError("omitted")

    async def exercise():
        task = asyncio.create_task(reject_kernel_reading())
        await asyncio.wait({task})
        phase = {}
        try:
            task.result()
        except ValueError as exc:
            await verifier.finish_observer(task, phase, exc)
            assert phase == {"observer_failure": "ValueError"}
            assert traceback.extract_tb(exc.__traceback__)[-1].name == "reject_kernel_reading"
            return
        pytest.fail("primary observer failure expected")

    asyncio.run(exercise())
