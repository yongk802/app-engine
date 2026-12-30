"""Replay the conventional version cross-check and networkless Linux switch."""
import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
SOURCE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
PINS = {
    "conventional-mac-3.10.22-e9502dd.json": "eba9d7df70efd77e1c37c10cb9f034f4a94b5f1b2fab5cd3fd301f5d71d664bd",
    "conventional-mac-3.11.17-e9502dd.json": "3a16a95b63709e3e2233f08c3d5d3d085f2a3eea636bbc73acd3b964db3ab987",
    "conventional-mac-3.12.15-e9502dd.json": "4a41b2280f456cc0f8ec6c795e664b6ea82c57ab796af5c88ea3497f51917180",
    "conventional-mac-3.13.14-e9502dd.json": "173d0c4902fa4c6bd3d0303527d8ae888dec42f9a29e60a540da3497e428cdd2",
    "conventional-mac-3.13.16-e9502dd.json": "649fcdf2f60242c33fecd4e5983f2bcf9f0c990e68933cac8331449f67f74484",
    "guest-switch-e9502dd.json": "86a9baf86468404ceffd682f835a5c11dff085531326164048ac5d01f50cf3c4",
    "package-e9502dd.json": "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc",
    "linux-switch-e9502dd.json": "47fe519a975995378a0a900a3e6c81a5f565ac59021872d32737ce94def9de27",
}


def read(name):
    raw = (RESULTS / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PINS[name]
    return json.loads(raw)


@pytest.mark.parametrize("version", ["3.10.22","3.11.17","3.12.15","3.13.14","3.13.16"])
def test_conventional_host_is_mac_arm64_only(version):
    package = read("package-e9502dd.json")
    result = read(f"conventional-mac-{version}-e9502dd.json")
    assert result["source"] == package["source"] == SOURCE
    assert result["lock"] == package["pins"]["uv.lock"]
    assert (result["machine"], result["os"], result["python"]) == ("arm64", "26.5.1", version)
    assert result["suite_exit"] == result["loopback_exit"] == 0
    assert result["outcomes"] == ["219 passed", "17 warnings" if version.startswith("3.13.") else "1 warning"]
    assert result["status"] == "PASS" and result["release"] == "BLOCKED" and not result["go_default"]
    assert result["versions"]["uvicorn"] == "0.54.0" and result["versions"]["pytest"] == "9.2.0"
    older = version == "3.10.22"
    assert result["versions"]["fastapi"] == ("0.162.5" if older else "0.163.2")
    assert result["versions"]["starlette"] == ("1.7.0" if older else "1.10.0")
    assert result["suite"] == read("conventional-mac-3.12.15-e9502dd.json")["suite"]
    assert result["suite"].count("tests/test_") == 10


def test_guest_switch_matches_independent_container_inputs(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import transport_switch_records

    package = read("package-e9502dd.json")
    control = read("linux-switch-e9502dd.json")
    guest = read("guest-switch-e9502dd.json")
    assert guest["scope"] == "linux-arm64-offline-vz" and guest["role"] == "switch"
    assert guest["source"] == guest["runner"] == control["source"] == package["source"] == SOURCE
    assert guest["proof_sha256"] == PINS["package-e9502dd.json"]
    assert guest["control_sha256"] == PINS["linux-switch-e9502dd.json"]
    assert guest["tools"] == control["tools"] and guest["control_images"] == control["images"]
    assert guest["guest_exit"] == guest["host_exit"] == guest["exit"] == 0
    assert guest["network_devices"] == guest["directory_shares"] == 0
    assert guest["uid"] == 65534 and guest["private_tmpfs"] and guest["no_new_privileges"]
    assert guest["disks"] == "two read-only" and guest["environment"]["host"] == "aarch64"
    assert guest["status"] == "PASS" and not guest["go_default"] and guest["release"] == "BLOCKED"
    assert guest["markers"] == ["guard", "locks", "inputs", "exercise", "finished"]
    proof = guest["evidence"]
    assert proof["inputs"]["edge_sha256"] == package["edges"]["linux-arm64"]["sha256"]
    transport_switch_records.require_match(proof, control["evidence"]["inputs"])
    assert proof["rollback_ns"] == 2_845_965_252 and proof["modes"]["advertised"]["drain_ns"] == 1_376_270_459
