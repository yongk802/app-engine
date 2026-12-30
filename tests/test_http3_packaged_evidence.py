"""Replay standalone artifact evidence. Compiling for a target does not qualify it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
PINS = {
    "package-04606fe.json": "2b91dfdb868ef82b1ab9614ad45311e87a781ca5225715ee831b57a01e5a8635",
    "installed-04606fe.json": "ae80355da58307dde436747897d7e8731533d1a0bf9b7f5a05b33d7459772159",
    "switch-04606fe-failed.json": "42206b42e9968f724514a682f7d045ab6d5307a89a37b5ecb7afdf3ff9128ec5",
    "switch-04606fe-diagnostic-1.json": "00a16d9f7039dc135633b2a0de0d7b04e6f588ab86e59d3f9703978b32046c3c",
    "switch-04606fe-diagnostic-2.json": "ddca55d8f02e175ceec4296be06c305b9b925f4147e123fa5fb996772b67b459",
    "switch-04606fe-diagnostic-3.json": "fe210efe7f594032609d0d5ecf67f9fc20f6eb387b4f95b010e0f8eb1dd91a1a",
    "package-773840f.json": "2731d122e00d8e37577e4c9248a52f7ecba6ecfee324d950049ec90d52856984",
    "installed-773840f.json": "2242e96173787011d8eec313814f4bf0e4310cd2af5e8f1876762ac035c594db",
    "switch-773840f.json": "262f84b75cd367d7d0074df0c6a1dd7e1d6bb383e0ec23004777b0c2da2c749c",
    "package-e691a0d.json": "3ad301f5f747c339d2070b2bf7a35c0ebf4c417a48b03c5f3f2dd40062e62165",
    "installed-e691a0d.json": "53ad21781d7f9239e7779259d161183762f1fbd68319fe099056127d5ade377e",
    "switch-e691a0d.json": "c1920a0b36202499acb4fc70c09bb9cf9e1053875e993c482e74c9c18c23b268",
    "go-tests-e691a0d.json": "652fe5947218cae4c20756067670a2600933d93cf992a3af730f169efbd99429",
    "linux-switch-e691a0d-failed.json": "cd2aa5e983b4d92cf7867bc052472638466a0605f38febc454cf6a290cace9b6",
    "linux-switch-e691a0d-diagnostic-1.json": "4c261515a8c083156042e6747bd03a1c3f958d28089eb48c4f926137eab194cf",
    "linux-switch-e691a0d-diagnostic-2.json": "571ef3ad93156c590532f93e4f6eab9ae5c6d4c5fdd23340add95bd615c86019",
    "switch-tests-04606fe.json": "1fb6ac941ab50ba6b4880a04451d7180c664e4e6f7580794ff05e1eb2eff77c5",
    "switch-tests-773840f.json": "8e7f851b6277b6a7589404d1c8928d0f277402ec5e4356f839849e96539a5d14",
    "linux-switch-tests-e2ce496.json": "5dedf2fb662f7273520638394eb8bca0adfa399b306162893ff7052e2fbb3c03",
    "compiler-tests-e691a0d.json": "50093e125167f2d7138e40719c540297fa974b1d29de4040f5ffc992ebe4f10e",
}
REVISIONS = {
    "04606fe": "04606feb86fdadd36f1cb1fac4a96c8fc8ac883b",
    "773840f": "773840f522f6a544bf656d7c4949e0f4f186aa88",
    "e691a0d": "e691a0dc7061a79ac579325860f3573322e479e2",
}
ARMS = {"darwin-arm64", "linux-amd64", "linux-arm64", "windows-amd64"}


def read(key):
    name = key + ".json"
    path = RESULTS / name
    assert not path.is_symlink()
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINS[name]
    return json.loads(data)


def passing(data):
    assert data["status"] == "PASS"
    assert data["go_default"] is False and data["release"] == "BLOCKED"


def inputs(stage):
    return dict(os="darwin", arch="arm64", openssl=[4, 1, 0, 0, 0], python="3.15.2", source=stage["source"],
                files_checked=stage["file_count"], manifest_sha256=stage["manifest_sha256"],
                edge_sha256=stage["edges"]["darwin-arm64"]["sha256"], curl_sha256=stage["curl_sha256"],
                nginx_sha256=stage["nginx_sha256"], curl="8.23.0", nginx="1.31.7")


@pytest.mark.parametrize("rev", REVISIONS)
def test_offline_build_and_installed_launchers(rev):
    stage = read("package-" + rev)
    live = read("installed-" + rev)
    for data in (stage, live):
        passing(data)
        assert data["platform"] == ["Darwin", "arm64"] and data["stage"] == "complete"
    assert stage["source"] == REVISIONS[rev]
    assert stage["tools"]["go"] == ("go1.27.2" if rev in ("04606fe", "773840f") else "go1.27.5")
    assert stage["wheel"]["identical_builds"] == 2
    assert stage["install"]["installed_files_verified"] == 107
    assert len(stage["install"]["distributions"]) == 21
    assert set(stage["edges"]) == ARMS and all(edge["status"] == "BUILT" for edge in stage["edges"].values())
    assert live["inputs"] == {
        "artifact_report_sha256": PINS["package-" + rev + ".json"],
        **{key: inputs(stage)[key] for key in ("source", "manifest_sha256", "curl_sha256", "edge_sha256")},
    }
    assert set(live["modes"]) == {"console_default", "console_strict", "module_default", "module_strict"}
    for name, mode in live["modes"].items():
        strict = name.endswith("_strict")
        assert mode["stage"] == "complete" and mode["runtime_active"] == 0
        assert 0 < mode["exit_ns"] <= mode["cleanup_ns"] <= 10_000_000_000
        assert mode["udp_rebound"] and mode["tcp_refused"] == 1 + strict
        if strict:
            assert mode["edge_observed"] == {"http/1.1": 3, "h2": 3, "h3": 3}
        else:
            assert mode["default_udp_unused"] and "edge_observed" not in mode
        assert set(mode["responses"]) == ({"1.1", "2", "3"} if strict else {"1.1"})
        for proto, row in mode["responses"].items():
            assert row["identity"] and row["launcher"] and row["payload_bytes"] == 1 << 20
            assert row["payload_sha256"] == "07db94279f373ed4ba3dd75f963c557424d204c35d405bbbf63b1a7eb1d6da52"
            if strict:
                handshake = row["handshake"]
                assert handshake["tls"] == "TLSv1.3" and handshake["group"] == "X25519MLKEM768"
                assert handshake["key"] == "id-ecPublicKey"
                if proto != "3":
                    assert handshake["alpn"] == {"1.1": "http/1.1", "2": "h2"}[proto]
            else:
                assert "handshake" not in row


@pytest.mark.parametrize("rev", ["773840f", "e691a0d"])
def test_six_mode_switch_from_independent_pins(rev, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import transport_switch_records as records

    records.require_match(read("switch-" + rev), inputs(read("package-" + rev)))


def test_go_patch_builds():
    old, new = read("package-773840f"), read("package-e691a0d")
    tests = read("go-tests-e691a0d")
    passing(tests)
    assert tests["source"] == new["source"] and tests["compiler"] == "go1.27.5"
    assert tests["compiler_archive_sha256"] == "fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0"
    assert new["wheel"] == old["wheel"]
    assert new["pins"]["scripts/http3-edge/go.sum"] == old["pins"]["scripts/http3-edge/go.sum"]
    assert all(new["edges"][arm]["sha256"] != old["edges"][arm]["sha256"] for arm in ARMS)
    counts = {"scripts/http3-edge": 73, "scripts/http3-candidates/go": 4, "scripts/http3-candidates/alt-client": 3}
    assert set(tests["arms"]) == set(counts)
    for path, record in tests["arms"].items():
        assert record["verify"]["exit"] == 0
        unit = record["tests"]
        assert unit["exit"] == unit["failed"] == unit["skipped"] == 0
        assert unit["passed"] == counts[path]
        assert record["go_sum"] == new["pins"]["scripts/http3-edge/go.sum"]
    assert tests["arms"]["scripts/http3-edge"]["go_mod"] == new["pins"]["scripts/http3-edge/go.mod"]


def test_retained_failures_and_diagnostic_attempts():
    for attempt in ("failed", "diagnostic-1", "diagnostic-2", "diagnostic-3"):
        run = read("switch-04606fe-" + attempt)
        assert run["inputs"] == inputs(read("package-04606fe"))
        assert run["status"] == "FAIL" and run["stage"] == "rollback"
        assert run["modes"]["rollback"]["checkpoint"] == "applications"
    failure = read("linux-switch-e691a0d-failed")
    assert failure["proof_sha256"] == PINS["package-e691a0d.json"] and failure["status"] == "FAIL"
    assert failure["disposition"] == {"stage": "default", "checkpoint": "release"}
    for attempt in (1, 2):
        trace = read(f"linux-switch-e691a0d-diagnostic-{attempt}")
        assert trace["exit"] == 1 and trace["source"] == failure["source"] == REVISIONS["e691a0d"]
        assert trace["observation"] == failure["disposition"] and trace["release"] == "BLOCKED"
        assert "at verify_transport_diagnostics.py 103" in trace["markers"]


def test_focused_checks():
    for key, count in (("switch-tests-04606fe", 50), ("switch-tests-773840f", 118),
                       ("linux-switch-tests-e2ce496", 54), ("compiler-tests-e691a0d", 96)):
        suite = read(key)
        assert suite["source"].startswith(key[-7:]) and suite["unchanged_source"]
        assert suite["result"].startswith(f"{count} passed") and suite["python"] == "3.15.2"
