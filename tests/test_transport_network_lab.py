"""Validate transport lab profiles and inspect receipts from a real isolated run."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "transport_network_lab.py"
LAB_IMAGE = os.environ.get("APP_ENGINE_NETWORK_LAB_IMAGE")
requires_live_lab = pytest.mark.skipif(
    not LAB_IMAGE or not shutil.which("docker"), reason="disposable network lab image is required",
)


def load_lab():
    spec = importlib.util.spec_from_file_location("transport_network_lab", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_primary_uses_half_rtt_and_independent_seeded_packet_loss():
    lab = load_lab()
    assert lab.PRESETS["clean"].netem(20) == []
    assert lab.PRESETS["primary"].netem(20) == [
        "limit", "2048", "delay", "25ms", "loss", "random", "1%", "seed", "20",
    ]
    assert lab.PRESETS["primary"].netem(21)[-2:] == ["seed", "21"]
    assert lab.PRESETS["burst"].netem(10)[-8:] == [
        "loss", "gemodel", "2%", "30%", "70%", "0.1%", "seed", "10",
    ]


def test_worker_refuses_direct_execution_outside_a_dedicated_container():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--worker"], input="{}", text=True,
        capture_output=True, check=False, timeout=10,
    )
    assert result.returncode != 0
    assert "dedicated Docker lab" in result.stderr


def run_lab(profile, *options):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--image", LAB_IMAGE, "--profile", profile,
         "--seed", "90210", "--probe-packets", "400", *options],
        capture_output=True, text=True, check=False, timeout=90,
    )
    return result, json.loads(result.stdout) if result.stdout else {}


@requires_live_lab
@pytest.mark.parametrize("profile", [
    "clean", "primary", "burst", "jitter-bandwidth", "disconnect", "udp-blocked", "nat-rebind", "path-migration",
])
def test_real_network_lab_has_isolated_measured_profile(profile):
    result, report = run_lab(profile)
    assert result.returncode == 0, (result.stderr, report.get("error"), report.get("checks"))
    assert report["status"] == "PASS"
    assert report["isolation"]["outer_interfaces"] == ["lo"]
    assert report["isolation"]["default_routes"] == 0
    assert report["checks"]["tcp_echo"]
    assert report["routes"]["primary"]["device"] == "ae-client0"
    assert report["cleanup"]["namespaces_removed"]
    if profile == "primary":
        assert report["shape_receipts"]["client"]["seed"] == 90210
        assert report["shape_receipts"]["server"]["seed"] == 90211
        assert report["checks"]["rtt_measured"]
    if profile == "udp-blocked":
        assert report["checks"]["udp_blocked_tcp_available"]
    if profile in {"nat-rebind", "path-migration"}:
        assert report["checks"]["same_client_socket"]
        assert report["checks"]["peer_tuple_changed"]
    if profile == "path-migration":
        assert report["routes"]["alternate"]["device"] == "ae-client1"


@requires_live_lab
@pytest.mark.parametrize("profile", ["primary", "disconnect"])
def test_real_network_lab_runs_unprivileged_test_workload_and_reaps_both_roles(profile, tmp_path):
    fixture = tmp_path / "workload.json"
    probe_path = "/lab/transport_network_probe.py"
    client_code = (
        "import json, os, subprocess, sys; "
        "assert os.getuid() == os.getgid() == 65534; "
        "observed = json.loads(subprocess.check_output([sys.executable, sys.argv[1], 'observe', '60'])); "
        "print(json.dumps({'tcp_echoes': len(observed['tcp']['samples_ms']), 'uid': os.getuid()}))"
    )
    expected = {"tcp_echoes": 6, "uid": 65534}
    if profile == "disconnect":
        client_code = """import json, os, subprocess, sys, time
assert os.getuid() == os.getgid() == 65534
statuses = []
until = time.monotonic() + 2
while time.monotonic() < until:
    statuses.append(subprocess.run([sys.executable, sys.argv[1], 'ready'], check=False).returncode)
    time.sleep(.03)
assert statuses[0] == statuses[-1] == 0 and 1 in statuses
print(json.dumps({'before_and_after': True, 'uid': os.getuid()}))
"""
        expected = {"before_and_after": True, "uid": 65534}
    fixture.write_text(json.dumps({
        "schema_version": 1,
        "server": ["python3", probe_path, "server"],
        "client": ["python3", "-c", client_code, probe_path],
    }), encoding="utf-8")
    result, report = run_lab(profile, "--workload", str(fixture))
    assert result.returncode == 0, (result.stderr, report.get("error"), report.get("checks"), report.get("workload"))
    assert report["workload"]["client_receipt"] == expected
    assert report["cleanup"] == {"clients_and_servers_reaped": True, "namespaces_removed": True}
    if profile == "disconnect":
        assert report["workload"]["client_spanned_interruption"]
