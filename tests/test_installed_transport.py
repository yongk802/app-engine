"""Offline acceptance conditions for the two packaged launch commands."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_installed_transport
    return verify_installed_transport


@pytest.mark.parametrize("failure", [0, OSError("synthetic"), 110])
def test_release_checks_all_known_ports_even_on_first_tcp_failure(installed, monkeypatch, failure):
    from contextlib import nullcontext
    import errno
    import socket
    from types import SimpleNamespace

    attempts = []

    def connect(address):
        attempts.append(("tcp", address))
        if len(attempts) == 1:
            if isinstance(failure, OSError):
                raise failure
            return failure
        return errno.ECONNREFUSED

    def create_socket(family=socket.AF_INET, kind=socket.SOCK_STREAM):
        if kind == socket.SOCK_DGRAM:
            return nullcontext(SimpleNamespace(bind=lambda addr: attempts.append(("udp", addr))))
        return nullcontext(SimpleNamespace(connect_ex=connect, settimeout=lambda _: None))

    monkeypatch.setattr(socket, "socket", create_socket)
    with pytest.raises(ValueError):
        installed.retired([5001, 5002])
    assert attempts == [("tcp", ("127.0.0.1", 5001)), ("tcp", ("127.0.0.1", 5002)),
                        ("udp", ("127.0.0.1", 5001))]


def test_good_response_requires_static_bytes_and_right_protocol(installed):
    expected = b"synthetic bytes"
    done = expected + b'\n200\t3\t0\th3=":3401"; ma=60'
    assert installed.unpack(done, "3", 3401, True) == expected
    assert installed.unpack(expected + b"\n200\t1.1\t0\t", "1.1", 3401, False) == expected
    for bad in (b"500\t3\t0\t", b"200\t2\t0\t", b"200\t3\t1\t", b"200\t3\t0\t",
                b'200\t3\t0\th3=":3400"; ma=60', b'200\t3\t0\th3=":3401"; ma=600'):
        with pytest.raises(ValueError):
            installed.unpack(expected + b"\n" + bad, "3", 3401, True)
    with pytest.raises(ValueError):
        installed.unpack(done, "3", 3401, False)


@pytest.mark.parametrize("case", ["edge", "source", "go_default", "release", "status", "env", "curl"])
def test_drift_in_inputs_rejected_before_starting_the_service(installed, tmp_path, monkeypatch, case):
    root = tmp_path / "fixture"
    root.mkdir()
    binary = root / "darwin-arm64"
    curl = root / "curl"
    for file in (binary, curl):
        file.write_bytes(b"same")
    (root / "env").mkdir()
    sha = installed.stage.sha
    digest = sha(binary)
    rev = "b" * 40
    monkeypatch.setattr(installed.stage, "identity", lambda: rev)
    monkeypatch.setattr(installed.stage, "inventory", lambda *args: None)
    doc = {"schema": "app-engine.switch-inputs.v1", "source": rev, "edge_sha256": digest, "curl_sha256": digest,
           "files": {}}
    path = root / "manifest.json"
    path.write_text(json.dumps(doc))
    result = {"schema": "app-engine.artifacts.v1", "source": rev, "edges": {"darwin-arm64": {"sha256": digest}},
              "manifest_sha256": sha(path), "curl_sha256": digest, "status": "PASS",
              "go_default": False, "release": "BLOCKED", "install": {"env_sha256": installed.stage.env_digest(root / "env")}}
    if case == "source":
        result[case] = "a" * 40
    elif case in ("go_default", "release", "status"):
        result[case] = True
    elif case == "env":
        (root / "env" / "drift").touch()
    else:
        (binary if case == "edge" else curl).write_bytes(b"changed")
    proof = tmp_path / "report.json"
    proof.write_text(json.dumps(result))
    with pytest.raises(ValueError):
        installed.validate(root, proof, sha(proof), curl)


def test_replaced_receipt_cannot_change_the_expected_digests(installed, tmp_path):
    report = tmp_path / "report"
    report.write_text("{}")
    with pytest.raises(ValueError):
        installed.validate(tmp_path, report, "0" * 64, tmp_path / "missing")


def test_signature_is_the_ec_fixture_and_actual_policy_must_match(installed):
    trace = b"* SSL connection using TLSv1.3 / TLS_AES_128_GCM_SHA256 / X25519MLKEM768 / id-ecPublicKey\n"
    trace += b"* ALPN: server accepted h2\n"
    assert installed.ec_handshake(trace, "2")["group"] == "X25519MLKEM768"
    for old, other in ((b"h2", b"http/1.1"), (b"id-ecPublicKey", b"RSASSA-PSS"),
                       (b"X25519MLKEM768", b"X25519"), (b"TLS_AES_128_GCM_SHA256", b"unknown")):
        with pytest.raises(ValueError):
            installed.ec_handshake(trace.replace(old, other), "2")


@pytest.mark.parametrize("startup,reap,closed", [(True, False, True), (False, True, True), (False, False, False)])
def test_error_cleanup_always_observes_owned_group_and_known_ports(
        installed, monkeypatch, startup, reap, closed):
    seen = []

    def retire(owner):
        if not reap:
            raise TimeoutError()

    def observe(ports):
        seen.extend(ports)
        if not closed:
            raise ValueError()

    monkeypatch.setattr(installed.drain, "reap_owner", retire)
    monkeypatch.setattr(installed.drain, "join_groups", lambda *args: True)
    monkeypatch.setattr(installed, "retired", observe)
    from types import SimpleNamespace
    result = {}
    installed.cleanup(SimpleNamespace(pid=45, poll=lambda: 1 if reap else None), [5021] if startup else [5021, 5022],
                      not startup, result)
    assert result["group_gone"] and result["owner_reaped"] is reap
    assert result["ports_released"] is closed and result["ports_known"] is not startup
    assert seen == ([5021] if startup else [5021, 5022])


@pytest.mark.parametrize("phase,reason,expected", [
    ("shutdown", "missing orderly Uvicorn shutdown", "uvicorn_shutdown"),
    ("shutdown", "runtime lifecycle", "engine_lifecycle"),
    ("shutdown", "edge did not drain", "edge_drain"),
    ("shutdown", "sensitive or excessive diagnostic output", "log_policy"),
    ("shutdown", "edge did not drain synthetic-private-marker", "other"),
    ("clients", "edge did not drain", None),
])
def test_failed_install_reports_only_a_known_shutdown_check(installed, monkeypatch, caplog,
                                                             phase, reason, expected):
    from types import SimpleNamespace

    def fail(options, mode, result):
        result.update(stage=phase, owner_reaped=True)
        raise installed.drain.CheckFailed(reason)

    monkeypatch.setattr(installed, "platform", SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"))
    monkeypatch.setattr(installed, "os", SimpleNamespace(getuid=lambda: 501))
    monkeypatch.setattr(installed, "validate", lambda *args: {})
    monkeypatch.setattr(installed, "exercise", fail)
    report = installed.measure(SimpleNamespace(root=None, proof=None, sha256=None, curl=None))
    assert report["status"] == "FAIL" and report["release"] == "BLOCKED" and not report["go_default"]
    assert report["stage"] == "console_default" and report["error"] == "CheckFailed"
    assert report["modes"] == {"console_default": {"stage": phase, "owner_reaped": True}}
    assert report.get("shutdown_check") == expected
    assert reason not in json.dumps(report) and reason not in caplog.text
