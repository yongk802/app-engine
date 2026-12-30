"""Offline records and archive checks. No containers, mounts or sockets."""
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    import importlib

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("run_linux_switch")


def bundle(lab, changes=None):
    data = io.BytesIO()
    with tarfile.open(mode="w", fileobj=data) as archive:
        for name in lab.linux.CURL:
            row = tarfile.TarInfo(name)
            row.size = 1
            if changes:
                changes(row, archive)
            archive.addfile(row, io.BytesIO(b"x"))
    data.seek(0)
    return data


def test_fixed_executable_set(lab):
    tools = lab.tools(bundle(lab))
    assert set(tools) == set(lab.linux.CURL)
    assert all(x == b"x" for x in tools.values())
    assert lab.WRAPPER.startswith(b"#!/bin/sh\nexec /tmp/lib/")
    for corrupt in [lambda row, a: setattr(row, "name", "../x"),
                    lambda row, a: setattr(row, "type", tarfile.SYMTYPE),
                    lambda row, a: setattr(row, "name", lab.linux.CURL[0])]:
        with pytest.raises(ValueError):
            lab.tools(bundle(lab, corrupt))


def test_release_proof_is_independently_bound(lab, tmp_path):
    proof = tmp_path / "proof.json"
    source = "a" * 40
    data = {"schema": "app-engine.artifacts.v1", "source": source, "go_default": False, "release": "BLOCKED",
            "status": "PASS", "stage": "complete", "manifest_sha256": "c" * 64,
            "edges": {"linux-arm64": {"sha256": "d" * 64, "status": "BUILT", "bytes": 12288}}}
    raw = json.dumps(data).encode()
    proof.write_bytes(raw)
    pin = hashlib.sha256(raw).hexdigest()
    assert lab.load_proof(proof, pin)["source"] == source
    with pytest.raises(ValueError):
        lab.load_proof(proof, "e" * 64)
    for change in ({"source": "../x"}, {"go_default": True}, {"status": "FAIL"}, {"release": "PASS"}):
        proof.write_text(json.dumps({**data, **change}))
        with pytest.raises(ValueError):
            lab.load_proof(proof, lab.linux.digest(proof))
    proof.write_bytes(raw[:-1] + b', "source": "' + source.encode() + b'"}')
    with pytest.raises(ValueError):
        lab.load_proof(proof, lab.linux.digest(proof))


def test_auxiliary_artifacts_are_executable_but_no_path_escape(lab, tmp_path):
    with tarfile.open(tmp_path / "out", "w") as archive:
        lab.add(archive, "wrapper", lab.WRAPPER, True)
        lab.add(archive, "manifest.json", b"{}")
        lab.add(archive, "ae/scripts/systemd/app-engine-runner@.service", b"unit")
        for name in ("../other", "/tmp/item", "file/../thing", "./dir", "a//b", "a\\b"):
            with pytest.raises(ValueError):
                lab.add(archive, name, b"")
    with tarfile.open(tmp_path / "out") as archive:
        assert [(m.name, m.mode) for m in archive] == [
            ("wrapper", 0o700), ("manifest.json", 0o600), ("ae/scripts/systemd/app-engine-runner@.service", 0o600)]


def test_no_raw_failures_or_unreviewed_stages(lab):
    secret = "synthetic-marker"
    raw = {"stage": "rollback", "modes": {"rollback": {"checkpoint": "applications"}}, "reason": secret}
    assert lab.disposition(json.dumps(raw).encode()) == {"stage": "rollback", "checkpoint": "applications"}
    raw["stage"] = secret
    assert lab.disposition(json.dumps(raw).encode()) == {}
    assert lab.disposition(b"[]") == {}
    assert lab.disposition(b"{") == {}


def test_expected_switch_has_six_modes_and_independent_times(lab):
    check = lab.records
    data = {key: 1 + (index + 1) * 100 for index, key in enumerate(check.switch.STEPS)}
    observations = {mode: {"release_ns": 50} for mode in check.switch.MODES}
    observations["advertised"].update(release_ns=400, drain_ns=300, events_at_probe=2)
    observations["tcp_only"]["udp_attempts"] = 4
    observations["rollback"]["prior_udp_attempts"] = 2
    report = {"modes": observations, "timeline_ns": data}
    expected = check.expected(report, {"source": "b" * 40})
    assert set(expected["modes"]) == set(check.switch.MODES)
    assert expected["modes"]["rollback"]["cached"]["http"] == "2"
    assert expected["modes"]["advertised"]["cached"]["http"] == "3"
    assert expected["rollback_ns"] == 900
    check.require_match(expected, {"source": "b" * 40})
    for path, replacement in [(("rollback", "prior_udp_attempts"), 0), (("tcp_only", "udp_attempts"), True),
                              (("rollback", "prior_udp_attempts"), 128), (("tcp_only", "udp_attempts"), 128),
                              (("hidden_h3", "tcp_closed"), 0), (("advertised", "events_at_probe"), 24),
                              (("advertised", "drain_ns"), 100), (("rollback", "extra"), "unexpected"),
                              (("default", "managed_child_released"), 1), (("default", "release_ns"), 10**11)]:
        damaged = json.loads(json.dumps(expected))
        damaged["modes"][path[0]][path[1]] = replacement
        with pytest.raises(ValueError):
            check.require_match(damaged, {"source": "b" * 40})
    with pytest.raises(ValueError):
        check.require_match(expected, {"source": "c" * 40})


def test_only_an_ordered_marker_trace_qualifies(lab):
    nginx = b"a" * 64
    good = (b"AE_SWITCH guard\nAE_SWITCH locks\nAE_SWITCH inputs\nAE_NGINX " + nginx
            + b"\nAE_SWITCH exercise\nAE_SWITCH finished\n")
    assert lab.markers(good) == nginx
    early = good.splitlines(keepends=True)
    early[2], early[3] = early[3], early[2]
    for bad in (good + b"extra\n", b"extra\n" + good, good[1:], good[:-1], good + good, b"".join(early),
                good.replace(b"locks", b"guard"), good.replace(nginx, nginx[:-1])):
        with pytest.raises(ValueError):
            lab.markers(bad)


@pytest.mark.parametrize("stage", ["fixture", "integrity", "advertised", "rollback"])
def test_inner_failures_remain_failures(lab, stage):
    raw = json.dumps({"stage": stage, "status": "FAIL"}).encode()
    report = {"exit": 1, "status": "BLOCKED"}
    with pytest.raises(ValueError):
        lab.accepted(raw, b"unverified\n", {}, {}, report)
    assert report["status"] == "FAIL"
    assert "unverified" not in json.dumps(report)


def test_sensitive_stderr_is_never_published(lab):
    report = {"exit": 0, "status": "BLOCKED"}
    with pytest.raises(ValueError):
        lab.accepted(b"{}", b"authorization: synthetic", {}, {}, report)
    assert report["status"] == "FAIL" and "synthetic" not in json.dumps(report)
