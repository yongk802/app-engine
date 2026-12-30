"""Offline ARM guest envelope, package pins and isolation. Never start a VM or container."""
import base64
import io
import json
from pathlib import Path
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

GUEST = Path(__file__).resolve().parents[1] / "scripts/transport-guest"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(GUEST.parent))
    monkeypatch.syspath_prepend(str(GUEST))
    import run_switch

    def forbidden(*args, **kwargs):
        pytest.fail("offline test attempted a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    return run_switch


@pytest.fixture
def sample(lab, tmp_path):
    switch = lab.switch
    tools = {name: switch.sha(name.encode()) for name in (*switch.linux.CURL, "manifest.json", "edge", "payload")}
    tools.update({"wrapper": switch.sha(switch.WRAPPER), "run-switch.sh": switch.sha(switch.SCRIPT.read_bytes())})
    proof = {"source": "a" * 40, "file_count": 31, "edges": {"linux-arm64": {"sha256": tools["edge"]}}}
    package = "b" * 64
    nginx = "d" * 64
    inputs = {"source": proof["source"], "files_checked": 31, "arch": "aarch64", "os": "linux",
              "python": "3.15.2", "openssl": [3, 5, 0, 10, 0], "nginx": "1.26.3", "curl": "8.23.0",
              "manifest_sha256": tools["manifest.json"], "edge_sha256": tools["edge"],
              "curl_sha256": tools["wrapper"], "nginx_sha256": nginx}
    modes = {mode: {"release_ns": 50} for mode in switch.records.switch.MODES}
    modes["advertised"].update(events_at_probe=2)
    modes["tcp_only"]["udp_attempts"] = 3
    modes["rollback"]["prior_udp_attempts"] = 4
    times = {name: n * 100 for n, name in enumerate(switch.records.switch.STEPS, 1)}
    evidence = switch.records.expected({"modes": modes, "timeline_ns": times}, inputs)
    stdout = (json.dumps(evidence, indent=2, sort_keys=True) + "\n").encode()
    stderr = (b"AE_SWITCH guard\nAE_SWITCH locks\nAE_SWITCH inputs\nAE_NGINX " + nginx.encode()
              + b"\nAE_SWITCH exercise\nAE_SWITCH finished\n")
    control = {"schema": "app-engine.linux-switch.v1", "scope": "linux-arm64-offline-container",
               "stage": "complete", "go_default": False, "release": "BLOCKED", "status": "PASS", "exit": 0,
               "runner": "e" * 40, "source": proof["source"], "proof_sha256": package, "tools": tools,
               "markers": switch.STAGES, "evidence": evidence, "images": switch.IMAGES, "elapsed_s": 12.3,
               "stdout_sha256": switch.sha(stdout), "daemon": "linux aarch64 29.1.2",
               "disposition": {"stage": "complete"}}
    path = tmp_path / "control"
    raw = json.dumps(control).encode()
    path.write_bytes(raw)
    pins = lab.load_control(path, switch.sha(raw), proof, package)
    return SimpleNamespace(**locals())


def test_control_bound_to_package_complete_approval_and_exact_tools(lab, sample):
    s = sample
    with pytest.raises(ValueError):
        lab.load_control(s.path, "f" * 64, s.proof, s.package)
    for delta in ({"source": "f" * 40}, {"runner": "bad"}, {"go_default": True}, {"release": "OK"},
                  {"extra": "unapproved"}, {"elapsed_s": 0}, {"daemon": "linux amd64 29.1.2"},
                  {"markers": s.switch.STAGES[:-1]}, {"exit": False}, {"images": {}}, {"proof_sha256": "c" * 64},
                  {"status": "FAIL"}, {"tools": {**s.tools, "wrapper": "a" * 64}},
                  {"tools": {**s.tools, "unknown": "a" * 64}}, {"stdout_sha256": "0" * 64}):
        encoded = json.dumps({**s.control, **delta}).encode()
        s.path.write_bytes(encoded)
        with pytest.raises(ValueError):
            lab.load_control(s.path, s.switch.sha(encoded), s.proof, s.package)
    s.evidence["modes"]["rollback"]["same_authority"] = False
    altered = (json.dumps(s.evidence, sort_keys=True, indent=2) + "\n").encode()
    raw = json.dumps({**s.control, "stdout_sha256": s.switch.sha(altered)}).encode()
    for bad in (raw, s.raw[:-1] + b', "exit": 0}'):
        s.path.write_bytes(bad)
        with pytest.raises(ValueError):
            lab.load_control(s.path, s.switch.sha(bad), s.proof, s.package)


def transcript(lab, rows, code=0):
    meta = {"kernel": "6.18.60-0-virt", "python": "3.15.2", "host": "aarch64", "landlock": 6, "systemd": 257,
            "bpf": True, "cgroup": True, "seccomp": True, "locked": True, "shares": 0, "network_devices": 0}
    return b"\r\n".join([b"private boot noise", *(b"AE_GUEST_STAGE " + s.encode() for s in lab.vm.BOOT),
                          b"AE_GUEST_META " + json.dumps(meta).encode(), b"AE_GUEST_STAGE switch",
                          *rows, f"AE_GUEST_EXIT {code}".encode(), b""])


def test_full_output_and_markers_rechecked_at_host(lab, sample, monkeypatch):
    s = sample
    calls = []
    original = lab.switch.accepted

    def checked(stdout, stderr, *args):
        calls.append((stdout, stderr))
        return original(stdout, stderr, *args)

    monkeypatch.setattr(lab.switch, "accepted", checked)
    full = s.stdout.ljust(16384, b" ")
    rows, _ = lab.wire.success(full, s.stderr, 0, s.pins)
    assert len(rows) > 10 and max(map(len, rows)) < 2048
    raw = transcript(lab, rows)
    report = lab.parse(raw, s.pins)
    assert report["status"] == "PASS" and report["evidence"] == s.evidence
    assert report["stdout_sha256"] == lab.switch.sha(full)
    assert calls == [(full, s.stderr), (full, s.stderr)]
    assert "private boot noise" not in json.dumps(report)
    for role in ("inventory", "permissions", "separation"):
        assert lab.vm.parse(raw, role)["status"] == "BLOCKED"


def test_truncation_cross_role_replay_and_unknown_bytes_cannot_pass(lab, sample):
    s = sample
    rows, _ = lab.wire.success(s.stdout, s.stderr, 0, s.pins)
    raw = transcript(lab, rows)
    for corrupted in (transcript(lab, rows[:-1]), transcript(lab, rows + rows[-1:]),
                      transcript(lab, [*rows[:1], *reversed(rows[1:])]), transcript(lab, rows, 1),
                      raw.replace(b"AE_GUEST_STAGE switch", b"AE_GUEST_STAGE separation"),
                      raw.replace(b'"shares": 0', b'"shares": 1'), raw.replace(b'"locked": true', b'"locked": false'),
                      raw.replace(b'"python": "3.15.2"', b'"python": "3.15.1"'),
                      raw.replace(b"AE_GUEST_STAGE systemd", b"AE_GUEST_STAGE services"),
                      raw.replace(b"AE_GUEST_EXIT 0", b"AE_GUEST_EXIT 0\nAE_GUEST_EXIT 0"),
                      raw.replace(rows[-1], rows[-1][:-4] + b"zzzz"),
                      raw + b"AE_PRIVATE synthetic\n", raw + bytes(262144)):
        report = lab.parse(corrupted, s.pins)
        assert report["status"] != "PASS" and "synthetic" not in json.dumps(report)
    changed = {**s.pins, "tools": {**s.tools, "payload": "a" * 64}}
    assert lab.parse(raw, changed)["status"] != "PASS"


def test_never_relay_invalid_or_private_streams(lab, sample):
    s = sample
    secret = b"/tmp/synthetic"
    for stdout, stderr, code in ((s.stdout, s.stderr + secret, 0), (s.stdout, s.stderr + b"\n", 0),
                                 (s.stdout, s.stderr.replace(b"locks", b"guard"), 0),
                                 (s.stdout, s.stderr, 1), (s.stdout.ljust(16385), s.stderr, 0),
                                 (s.stdout, s.stderr.replace(s.nginx.encode(), b"f" * 64), 0),
                                 (s.stdout.replace(b'"go_default": false', b'"go_default": true'), s.stderr, 0)):
        with pytest.raises(ValueError):
            lab.wire.success(stdout, stderr, code, s.pins)
    bad = b'{"stage":"rollback","reason":"/tmp/synthetic","modes":{"rollback":{"checkpoint":"applications"}}}'
    row = lab.wire.failure("receipt", bad, secret)
    assert secret not in row and base64.b64encode(secret) not in row
    failed = lab.parse(transcript(lab, [row], 1), s.pins)
    assert failed["status"] == "FAIL" and "synthetic" not in json.dumps(failed)
    assert failed["disposition"] == {"stage": "rollback", "checkpoint": "applications"}
    assert lab.parse(transcript(lab, [row]), s.pins)["status"] != "PASS"
    assert "synthetic" not in json.dumps(lab.parse(transcript(lab, [row.replace(b"receipt", secret)], 1), s.pins))


def test_single_additional_opaque_blob_on_private_disk_and_no_shared_directories(lab, sample, tmp_path, monkeypatch):
    archives = []

    def archive(args, **kwargs):
        archives.append(args)
        with tarfile.open(fileobj=kwargs["stdout"], mode="w") as bundle:
            lab.switch.add(bundle, "requirements.txt", b"pinned")

    monkeypatch.setattr(subprocess, "run", archive)
    path = tmp_path / "disk"
    data = io.BytesIO(b"payload")
    lab.vm.source_disk(path, "switch", switch=(data, sample.pins))
    assert path.stat().st_size % 512 == 0
    with tarfile.open(path) as bundle:
        assert bundle.getnames() == ["requirements.txt", "switch.tar", "switch-pins.json"]
        assert bundle.extractfile("switch.tar").read() == b"payload"
        assert json.load(bundle.extractfile("switch-pins.json")) == sample.pins
        assert all(m.isfile() for m in bundle)
    assert all("security_tests" not in str(arg) and "/opt/home" not in str(arg) for arg in archives[0])
    with pytest.raises(ValueError):
        lab.vm.source_disk(tmp_path / "bad", "switch", switch=(io.BytesIO(b"changed"), sample.pins))
    with pytest.raises(ValueError):
        lab.vm.source_disk(tmp_path / "absent", "switch")
    for role in ("inventory", "permissions", "separation"):
        with pytest.raises(ValueError):
            lab.vm.source_disk(tmp_path / role, role, switch=(data, sample.pins))


def test_unprivileged_switch_precedes_all_provisioning(lab):
    swift = (GUEST / "guest.swift").read_text()
    for expected in ('"switch"', "config.networkDevices = []", "config.directorySharingDevices = []",
                     "fileHandleForReading: nil", "args[2...3]", "readOnly: true"):
        assert expected in swift
    init = (GUEST / "init.sh").read_text()
    assert "ae_disposable=switch" in init and "TimeoutStartSec=170" in init
    assert "TemporaryFileSystem=/tmp:" in init and "mode=0700,uid=65534,gid=65534" in init
    service = (GUEST / "service.sh").read_text()
    section = service[service.index("if [[ $role == switch ]]"):service.index("AE_GUEST_STAGE provision")]
    for expected in ("cd /tmp", "--reuid=65534", "--regid=65534", "--clear-groups", "--no-new-privs",
                     "--bounding-set=-all", "switch_guest.py", "3>&-", "exit 0"):
        assert expected in section
    assert "groupadd" not in section and "useradd" not in section


def test_identity_requires_all_ids_no_groups_no_caps_and_no_new_privileges(lab):
    fields = {"Uid": "65534 65534 65534 65534", "Gid": "65534 65534 65534 65534",
              "Groups": "", "NoNewPrivs": "1",
              **dict.fromkeys(("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"), "0000000000000000")}

    def status(values):
        return "\n".join(f"{k}:\t{v}" for k, v in values.items())

    lab.wire.credentials(status(fields))
    for name in fields:
        replacement = "65534 65534 0 65534" if name in ("Uid", "Gid") else "0" if name == "NoNewPrivs" else "1"
        with pytest.raises(ValueError):
            lab.wire.credentials(status({**fields, name: replacement}))
        with pytest.raises(KeyError):
            lab.wire.credentials(status({k: v for k, v in fields.items() if k != name}))


def test_switch_role_must_be_unique_and_only_valid_at_disposable_boot(lab):
    args = ["console=hvc0", "rdinit=/lab-init", "ae_disposable=switch"]
    lab.wire.check_role(args)
    for extra in ("rdinit=/lab-init", "rdinit=/init", "ae_disposable=switch", "ae_disposable=permissions"):
        with pytest.raises(ValueError):
            lab.wire.check_role([*args, extra])
    for missing in (args[:2], args[2:]):
        with pytest.raises(ValueError):
            lab.wire.check_role(missing)


def test_only_sealed_client_stage_and_every_hash_bound_before_vm(lab, sample, tmp_path, monkeypatch):
    s = sample
    seen = []
    options = SimpleNamespace(root=tmp_path, proof=s.path, sha256=s.package)
    monkeypatch.setattr(lab.switch, "load_proof", lambda path, sha: s.proof)
    monkeypatch.setattr(lab.linux, "output", lambda *args: "unix:///local")
    monkeypatch.setattr(lab.switch, "check_image", lambda docker, role: seen.append(role))
    current = s.tools.copy()

    def stage(docker, private, payload, proof, root):
        assert docker == ("docker", "--host", "unix:///local") and proof is s.proof and root == tmp_path
        payload.write(b"payload")
        return current

    def disk(scratch, private, role, *, switch):
        payload, pins = switch
        assert role == "switch" and pins == s.pins
        payload.seek(0)
        assert payload.read() == b"payload"
        seen.append("vm")
        return {"verified": True}

    monkeypatch.setattr(lab.switch, "stage", stage)
    monkeypatch.setattr(lab.vm, "stage", disk)
    for key, digest in s.tools.items():
        current[key] = "0" * 64
        with pytest.raises(ValueError):
            lab.stage(options, tmp_path, tmp_path, s.pins)
        current[key] = digest
    assert seen == ["client"] * len(s.tools)
    assert lab.stage(options, tmp_path, tmp_path, s.pins) == {"verified": True}
    assert seen[-2:] == ["client", "vm"]


def test_guest_capture_has_no_console_input_and_never_truncates_to_a_pass(lab, monkeypatch):
    def run(argv, **kwargs):
        assert argv == ["/bin/bash", "/tmp/run-switch.sh", "guest"]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["close_fds"] is True
        assert kwargs["timeout"] < 170
        kwargs["stdout"].write(b"x" * 30000)
        kwargs["stderr"].write(b"y" * 30000)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(lab.wire.tempfile, "TemporaryFile", lambda **kwargs: io.BytesIO())
    stdout, stderr, code = lab.wire.capture()
    assert len(stdout) == 16385 and len(stderr) == 1024 and code == 1
    failed = lab.parse(transcript(lab, [lab.wire.failure("receipt", stdout, stderr)], 1), {})
    assert failed["status"] == "FAIL" and failed["capture_over_limit"] is True
    assert failed["captured_stdout_sha256"] == lab.switch.sha(stdout)
    assert failed["captured_stderr_sha256"] == lab.switch.sha(stderr)
    assert "stdout_sha256" not in failed and "stderr_sha256" not in failed


def test_timed_out_guest_reports_only_bounded_partial_digests(lab, sample, monkeypatch):
    from unittest.mock import Mock

    partial = b'{"stage":"default","modes":{"default":{"checkpoint":"release"}}}'
    sensitive = b"private canary " * 200

    def run(argv, **kwargs):
        if argv[0] == "/usr/bin/tar":
            return
        kwargs["stdout"].write(partial)
        kwargs["stderr"].write(sensitive)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    out = io.BytesIO()
    monkeypatch.setattr(lab.wire, "sys", SimpleNamespace(stdout=SimpleNamespace(buffer=out)))
    monkeypatch.setattr(lab.wire, "os", SimpleNamespace(umask=Mock()))
    monkeypatch.setattr(lab.wire, "guard", lambda: None)
    monkeypatch.setattr(lab.wire, "checked_payload", lambda: sample.pins)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(lab.wire.tempfile, "TemporaryFile", lambda **kwargs: io.BytesIO())
    assert lab.wire.main() == 1
    raw = out.getvalue()
    assert b"private" not in raw and len(raw.splitlines()) == 1
    status = lab.parse(transcript(lab, raw.splitlines(), 1), sample.pins)
    assert status["status"] == "FAIL" and status["stage"] == "timeout"
    assert status["disposition"] == {"stage": "default", "checkpoint": "release"}
    assert status["capture_over_limit"] is True
    assert status["captured_stdout_sha256"] == lab.switch.sha(partial)
    assert status["captured_stderr_sha256"] == lab.switch.sha(sensitive[:lab.wire.MAX_ERR + 1])


def test_incomplete_claim_after_valid_boot_is_a_failed_attempt(lab, sample):
    rows, _ = lab.wire.success(sample.stdout, sample.stderr, 0, sample.pins)
    result = lab.parse(transcript(lab, rows[:-1]), sample.pins)
    assert result["status"] == "FAIL" and result["stage"] == "switch" and "evidence" not in result


def test_guard_refusal_never_reads_payload_or_leaks_error(lab, monkeypatch):
    output = io.BytesIO()
    monkeypatch.setattr(lab.wire, "sys", SimpleNamespace(stdout=SimpleNamespace(buffer=output)))
    monkeypatch.setattr(lab.wire, "os", SimpleNamespace(umask=lambda mask: None))
    monkeypatch.setattr(lab.wire, "checked_payload", lambda: pytest.fail("must refuse before loading"))

    def stop():
        raise ValueError("private-test-path")

    monkeypatch.setattr(lab.wire, "guard", stop)
    assert lab.wire.main() == 1
    assert b"private-test-path" not in output.getvalue()
    assert lab.parse(transcript(lab, output.getvalue().splitlines(), 1), {})["status"] == "BLOCKED"


def test_shutdown_and_timeout_cannot_convert_valid_transcript_to_success(lab, sample, monkeypatch, tmp_path):
    s = sample
    rows, _ = lab.wire.success(s.stdout, s.stderr, 0, s.pins)
    for code in (0, 1, "timeout"):
        def run(args, *, outcome=code, **kwargs):
            assert len(args) == 5 and args[-1] == "switch" and kwargs["timeout"] == 210
            assert args[2:4] == [tmp_path / "root.tar", tmp_path / "stage.tar"]
            assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
            kwargs["stdout"].write(transcript(lab, rows))
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(args, 210)
            return SimpleNamespace(returncode=outcome)

        monkeypatch.setattr(subprocess, "run", run)
        result = lab.boot(tmp_path, tmp_path / "launcher", s.pins)
        assert result["host_exit"] == code and (result["status"] == "PASS") == (code == 0)
        assert "private boot noise" not in json.dumps(result)
