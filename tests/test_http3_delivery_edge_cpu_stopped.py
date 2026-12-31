"""Retain the failed nginx control independently from any native measurements."""
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-2"
PINS = (
    ("plan.json.gz", "3cf3b38687835ff8055e2e0bada64ef82f91535559e7f18ff4a39b70321fdfd8"),
    ("block-01.json.gz", "6c92b8f97296e26e138adfd62ea8a7a55253219731f83d389849b7ba07306f08"),
    ("block-02.json.gz", "fb12aa3742a47682497146d21cefbb97540d97b7adb2c8591d5f0d7e3840f6ff"),
    ("block-03.json.gz", "d6eb6563c662cefa63610b2293351e996b1c8467b7f3d0e7179a789876ecef80"),
    ("block-04.json.gz", "4e692f2de9863258646ee80152070892872fcf4349bcd144a62e8e40531d5af3"),
    ("block-05.json.gz", "a2092ce52bde816bc88d2cb2ff677ae21d51ceb6bdb2e80b87b4b692594f4711"),
    ("block-06.json.gz", "a63e80d385a3203d3834a986d85ec167cc32b35f0edb761be34cf1fe2b7a2331"),
    ("block-07.json.gz", "7524e7216ffcef1e1b2b9576a2b6040ff25fb28cb47df00f8e07d1d4bc61a712"),
    ("block-08.json.gz", "0625b6953f66ff6e9e5e48750a2b608e6cd7e87e7c0dc93ebba8e21a465ef68a"),
    ("block-09.json.gz", "068cf62c79f756a03c1430f7e39b17e7a9f23e57126f963d3b658f71b255f4d3"),
    ("block-10.json.gz", "1b22e937e3b6dbd3b60cb9bd5547516bf46e3087cb919b5e7f448fb52cd8fe9a"),
    ("block-11.json.gz", "37dc5d435839aea023b80a56e9df2d7489d164f298bc773c2f03fd3b72cb69af"),
    ("build.json.gz", "7e4b1c4440eb349395a21d1f8d10c4aac325ce13c8034309e9db313d90203c4d"),
)


def test_incomplete_study_preserves_502_and_rejects_any_verdict(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_edge_cpu as audit

    assert {p.name for p in DIRECTORY.iterdir()} == {name for name, _ in PINS}
    for name, pin in PINS:
        assert sha256((DIRECTORY / name).read_bytes()).hexdigest() == pin
    plan = audit.ref.load(DIRECTORY / "plan.json.gz")
    assert plan["schema"] == audit.SCHEMA
    assert plan["base"]["inputs"]["source"] == "233029ce4180c552d555bb55ee52105774f41a72"
    audit.check_plan(plan)
    with pytest.raises(ValueError):
        audit.check_plan(plan | {"schema": audit.NATIVE})
    block = audit.ref.load(DIRECTORY / "block-11.json.gz")
    assert block["status"] == "stopped" and block["phase"] == "timing"
    arm, = block["arms"]
    assert arm["variant"] == "nginx" and arm["status"] == "FAIL"
    assert arm["cleanup"] == {"app": "absent", "shape": "absent"}
    assert arm["after"]["restored"] and max(arm["after"]["observed_loss_percent"].values()) < 1
    outcome = arm["result"]
    assert outcome["released"] and not any(outcome["engine_errors"].values())
    assert {k: v for k, v in outcome["proxy_errors"].items() if v} == {
        "error": 1, "early_close": 1, "during_headers": 1,
    }
    cell, = outcome["cells"]
    assert cell["workload"] == "file_download" and cell["alpn"] == "h2"
    assert cell["issued"] == 200 and cell["successes"] == 199
    assert cell["failures"] == [{"index": 121, "reason": "status", "status": 502}]
    with pytest.raises(ValueError):
        audit.proof.check_diagnostics(outcome, "nginx")
    with pytest.raises(ValueError):
        audit.replay(DIRECTORY)


def test_socket_probe_stopped_after_completed_work_no_read_credit(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_edge_cpu as audit

    d = ROOT / "benchmarks/results/http3-static-delivery/linux-edge-cpu-native-stopped-1"
    for name, pin in (
        ("plan.json.gz", "26cf3d76fdeabd2d1795aea8b3d0497feb8edf8ae965b3e362d7548cd016cdef"),
        ("block-01.json.gz", "45e138283798e80b43f9b645e08b6acce47da88efa8f74c86c1bc93ad2712c4f"),
    ):
        assert sha256((d / name).read_bytes()).hexdigest() == pin
    plan = audit.ref.load(d / "plan.json.gz")
    assert plan["base"]["inputs"]["source"] == "96f14aba60e934ba71f155282e9c7aedb458f4f9"
    assert plan["schema"] == audit.NATIVE
    block = audit.ref.load(d / "block-01.json.gz")
    assert block["status"] == "stopped" and not (d / "summary.json.gz").exists()
    arm, = block["arms"]
    assert arm["variant"] == "socket" and "observation" not in arm
    assert arm["guest"]["stage"] == "profile" and arm["status"] == "FAIL"
    assert sum(c["successes"] for c in arm["result"]["cells"]) == 64
    assert arm["cleanup"] == {"app": "absent", "shape": "absent"} and arm["after"]["restored"]
