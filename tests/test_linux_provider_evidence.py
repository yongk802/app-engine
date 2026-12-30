"""Offline replay of the two ARM64 policy runs and their retained controls."""
import hashlib
import json
from pathlib import Path

from scripts import run_linux_provider as linux

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
PIN = {
    "linux-policy-b946952-1": "a6c3cfbddca9f6710b27be462041397d167809edb9f9049dbec0cb3443201a20",
    "linux-policy-b946952-2": "2da8994ba91e3b8aa3f4f573df6d2375ff8aee024154115e5824849f9b02ac1d",
    "linux-provider-b946952-1": "5bfa5b3ae3b41fd6ce5c38f28ceb426170a277db88bda8fbfaf7e3b3295811b6",
    "linux-policy-2a3df21-1": "ee75137b3dfe124b46eaf0af82ea5aa6acc33663a6caac47e79476dc036b5571",
    "macos-policy-2a3df21": "0049ea78bbb700bb3ad4615c1cf4a2904cc2ed5535eb01c74e92bb4bbb8ff9e4",
    "linux-runner-tests-b946952": "d0e3e5afd9153aee5048cc29129ed888dc190a66a1f7a5936338baccf08c0757",
    "policy-tests-2a3df21": "ca978d68fa66d5b02b6a81274d217739fa9c173f6ed5ceffe1d2aac74e0b606e",
}
BEFORE = "b946952ae0f80b49e285193bcbe32d5b2397c36b"
AFTER = "2a3df21319d62e2f8cb7dafeaf0ae667d2c253d8"


def receipt(name):
    raw = (RESULTS / f"{name}.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PIN[name]
    assert not linux.SECRET.search(raw)
    data = json.loads(raw, object_pairs_hook=linux.unique)
    if "go_default" in data:
        assert data["go_default"] is False and data["release"] == "BLOCKED"
    return data


def test_incomplete_runs_remain_blocked_even_with_a_clean_child_exit():
    for trial, stage in ((1, "preflight"), (2, "receipt")):
        report = receipt(f"linux-policy-b946952-{trial}")
        assert report["source"] == BEFORE
        assert (report["status"], report["stage"]) == ("BLOCKED", stage)
        assert "evidence" not in report
    assert report["exit"] == 0


def test_both_hosts_keep_the_same_role_and_handshake_decisions():
    assert receipt("policy-tests-2a3df21")["source"] == AFTER
    mac = receipt("macos-policy-2a3df21")
    report = receipt("linux-policy-2a3df21-1")
    original = {**linux.IMAGES, "go": "sha256:70a9a9d1429b04747ba42c11bd9927904f51443a4d3c4bfd0b0e87166c755f54"}
    assert report["source"] == AFTER and report["images"] == original
    assert (report["stage"], report["status"], report["exit"]) == ("complete", "PASS", 0)
    deb = report["evidence"]
    linux.verify_private(deb, AFTER, report["binaries"], compiler="1.27.2")
    assert mac["source_sha256"] == deb["source_sha256"]
    assert mac["versions"]["host"] == ["Darwin", "arm64"]
    assert (mac["versions"]["nginx"], deb["versions"]["nginx"]) == ("1.31.7", "1.26.3")
    for data in (mac, deb):
        linux.schema(data, "policy")
        assert data["versions"]["edge"]["revision"] == data["versions"]["h3_probe"]["revision"] == AFTER
        for mode in data["results"].values():
            machine = mode["listing"]
            assert machine["machine"]["machine_accepted"] is True
            assert machine["private"]["http"] == "1.1" and machine["private"]["role"] == "gateway"
            assert machine["private"]["mtls"] is True and machine["private"]["status"] == 200
        strict = data["results"]["hybrid_required"]
        assert strict["go_h3"]["front"]["alpn"] == "h3"
        assert strict["go_h3"]["front"]["early_data"] is False
        for role in ("edge", "gateway"):
            assert strict["socket_pair_controls"][role]["X25519"] == {"rejected": "NO_SUITABLE_KEY_SHARE"}
        assert strict["x25519_front"]["dispatches"] == strict["x25519_h3"]["dispatches"] == 0
    linux.equivalent(deb["results"], mac["results"])


def test_linux_provider_verified_separately_from_the_gateway():
    assert receipt("linux-runner-tests-b946952")["source"] == BEFORE
    report = receipt("linux-provider-b946952-1")
    assert report["source"] == BEFORE and report["mode"] == "provider"
    assert (report["stage"], report["status"], report["exit"]) == ("complete", "PASS", 0)
    linux.verify_provider(report["evidence"], compiler="1.27.2")
    linux.schema(report["evidence"], "provider")
