"""Only synthetic browser reports enter these unit tests."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT / "benchmarks/results/2026-12-30-readiness/package-e9502dd.json"
PIN = "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc"
HOST = "browser.fixture.invalid"
MARKER = "sensitive-test-value"
MODE = "hybrid-required"


def navigate(v, chromium):
    base = dict(http=v, status=200)
    if not chromium:
        return dict(base, name="app-engine")
    return dict(base, tls="TLS 1.3" if v == "h2" else "QUIC",
                group="X25519MLKEM768", cipher="AES_128_GCM", alt_svc=MARKER)


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_browser_evidence as module

    probe = {
        "public_chain_default_browser_http3": "PASS",
        "architecture": "aarch64",
        "browser_certificate": {
            "trust": "Debian public CA bundle and each browser's default trust store",
            "hostname": HOST, "leaf": [MARKER],
        },
        "edge_sha256": json.loads(PROOF.read_bytes())["edges"]["linux-arm64"]["sha256"],
        "lanes": {}, "private": MARKER,
    }
    for mode in ("conventional", "compatibility", MODE):
        required = ["h2"] if mode == "conventional" else ["h2", "h3"]
        browsers = {}
        for name in ("chromium", "firefox_esr"):
            row = dict(
                version="174.7.1", http3_status="NOT EXPECTED" if mode == "conventional" else "PASS",
                navigations=[navigate(v, name == "chromium") for v in required],
            )
            if name == "firefox_esr":
                row["navigation_protocols"] = required.copy()
            browsers[name] = row
        probe["lanes"][mode] = dict(browsers=browsers, debian_curl=["200 1.1", "200 2"])
    return module, probe


def test_cli_exports_a_bounded_projection_and_binds_the_package(lab, monkeypatch):
    checker, raw = lab
    assert checker.valid_lanes(raw["lanes"])
    assert hashlib.sha256(PROOF.read_bytes()).hexdigest() == PIN
    monkeypatch.setenv("LAB_BROWSER_HOST", HOST)
    completed = subprocess.run(
        [sys.executable, "-I", "-B", str(ROOT / "scripts/http3_browser_evidence.py"),
         "--proof", str(PROOF), "--sha256", PIN],
        input=json.dumps(raw).encode(), capture_output=True, timeout=5, check=True,
    )
    assert not completed.stderr and len(completed.stdout) < 8192
    row = json.loads(completed.stdout)
    assert row == checker.export(raw, HOST, PROOF.read_bytes(), PIN)
    assert row["source"] == "e9502dd0d6167bb3336f3373a328b7415c17e69c"
    assert row["package_receipt_sha256"] == PIN and row["edge_sha256"] == raw["edge_sha256"]
    assert row["status"] == "PASS" and row["release"] == "BLOCKED" and row["go_default"] is False
    assert row["default_browser_trust"] and row["public_certificate_preflight"]
    assert row["lanes"][MODE]["firefox_esr"]["path"][-1] == {"http": "h3", "status": 200}
    for forbidden in (HOST, MARKER, "alt_svc", "leaf", "private"):
        assert forbidden.encode() not in completed.stdout


@pytest.mark.parametrize("path,value", [
    ("conventional.browsers.chromium.http3_status", "BLOCKED"),
    ("conventional.browsers.firefox_esr.navigations.0.status", 500),
    ("conventional.browsers.chromium.navigations.0.http", "h3"),
    ("conventional.debian_curl", ["200 1.1", "503 2"]),
    ("compatibility.browsers.chromium.navigations.1.http", "h2"),
    ("compatibility.browsers.firefox_esr.navigation_protocols", ["h2"]),
    ("compatibility.browsers.firefox_esr.navigations.1.name", MARKER),
    ("compatibility.browsers.chromium.error_type", MARKER),
    ("hybrid-required.browsers.chromium.navigations.0.group", "X25519"),
    ("hybrid-required.browsers.chromium.navigations.1.tls", "TLS 1.3"),
    ("hybrid-required.browsers.firefox_esr.version", MARKER),
    ("hybrid-required.debian_curl", ["200 1.1"]),
    ("conventional", None), ("compatibility", {}), ("hybrid-required", []),
])
def test_any_incomplete_lane_blocks_even_with_positive_top_level_status(lab, path, value):
    checker, raw = lab
    target = raw["lanes"]
    *keys, field = path.split(".")
    for key in keys:
        target = target[int(key) if key.isnumeric() else key]
    target[field] = value
    assert not checker.valid_lanes(raw["lanes"])
    with pytest.raises(ValueError):
        checker.export(raw, HOST, PROOF.read_bytes(), PIN)


@pytest.mark.parametrize("change", ["edge", "certificate", "host", "wrong_proof", "result", "wrong_platform"])
def test_no_credit_from_another_identity_or_binary(lab, change):
    checker, raw = lab
    pin = PIN
    if change == "edge":
        raw["edge_sha256"] = "0" * 64
    elif change == "certificate":
        raw["browser_certificate"]["trust"] = "test CA"
    elif change == "host":
        raw["browser_certificate"]["hostname"] = "other.invalid"
    elif change == "wrong_proof":
        pin = "1" * 64
    elif change == "wrong_platform":
        raw["architecture"] = "x86_64"
    else:
        raw["public_chain_default_browser_http3"] = "BLOCKED"
    with pytest.raises(ValueError):
        checker.export(raw, HOST, PROOF.read_bytes(), pin)


@pytest.mark.parametrize("bad", [b'{"lanes":1,"lanes":2}', b'{"raw":NaN}', b"[" * 1100,
                                  MARKER.encode(), b"\xff", b"x" * (1048576 + 1)])
def test_input_fails_closed_without_echoing_private_diagnostics(bad, monkeypatch):
    monkeypatch.setenv("LAB_BROWSER_HOST", HOST)
    out = subprocess.run(
        [sys.executable, "-I", "-B", str(ROOT / "scripts/http3_browser_evidence.py"),
         "--proof", str(PROOF), "--sha256", PIN], input=bad, capture_output=True, timeout=5,
    )
    assert out.returncode != 0 and not out.stderr
    assert json.loads(out.stdout) == {"status": "BLOCKED", "release": "BLOCKED", "go_default": False}

@pytest.mark.parametrize("blocked", [False, True])
def test_live_verifier_uses_conventional_control_in_its_exit_status(lab, monkeypatch, capsys, blocked):
    import verify_http3_deployment_tls as verifier

    _, raw = lab
    rows = raw["lanes"]
    if blocked:
        rows["conventional"]["browsers"].pop("firefox_esr")
    monkeypatch.setattr(sys, "argv", ["deployment", "--edge", "unused"])
    monkeypatch.setattr(verifier, "browser_options", lambda *_: (True, {}))
    monkeypatch.setattr(verifier, "run_metadata", lambda *_: {"lanes": {}})
    monkeypatch.setattr(verifier, "observe", lambda args, mode, root, pair: rows[mode])
    assert verifier.main() == int(blocked)
    report = json.loads(capsys.readouterr().out)
    assert report["public_chain_default_browser_http3"] == ("BLOCKED" if blocked else "PASS")
