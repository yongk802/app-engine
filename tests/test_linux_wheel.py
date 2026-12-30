"""Verify Linux ARM64 installation receipts without launching binaries, Docker or sockets."""

import ast
import base64
import csv
import hashlib
import importlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
SITE = Path("lib/python3.15/site-packages")
APP = "app_engine-0.3.6-py3-none-any.whl"
PIN = "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("run_linux_wheel")


@pytest.fixture
def guest(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("linux_wheel_guest")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(image):
    lib = image / SITE
    meta = lib / "uvicorn-0.54.0.dist-info"
    meta.mkdir(parents=True)
    (image / "bin").mkdir()
    rows = []
    for name, raw in {"../../../bin/uvicorn": b"launcher", "uvicorn.py": b"fixture",
                      meta.name + "/METADATA": b"Name: uvicorn\nVersion: 0.54.0\n"}.items():
        (lib / name).write_bytes(raw)
        value = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        rows.append([name, "sha256=" + value, str(len(raw))])
    rows.extend([["__pycache__/uvicorn.cpython-315.pyc", "", ""], [meta.name + "/RECORD", "", ""]])
    return meta / "RECORD", rows


def write_rows(record, rows):
    with record.open("w", newline="") as out:
        csv.writer(out).writerows(rows)


@pytest.mark.parametrize("name,command", [("cffi", "cffi-gen-src"), ("idna", "idna"),
                                          ("httpx", "httpx"), ("uvicorn", "uvicorn"), ("fastapi", "fastapi")])
def test_only_the_image_owner_can_install_each_helper(guest, name, command):
    row = "../../../bin/" + command
    assert guest.dependency_path(name, row) == Path("bin") / command
    for wrong in ("pip", "app-engine", "httpx" if name != "httpx" else "idna"):
        with pytest.raises(ValueError):
            guest.dependency_path(wrong, row)
    with pytest.raises(ValueError):
        guest.dependency_path(name, row + "-other")


def test_copy_verified_dependencies_excludes_only_generated_cache(guest, tmp_path):
    import transport_install_records as records

    image, target = tmp_path / "src", tmp_path / "fresh"
    record, rows = fixture(image)
    write_rows(record, rows)
    before = record.read_bytes()
    result = guest.dependencies(image, target, {"uvicorn": "0.54.0"})
    assert result["omitted_bytecode"] == 1 and result["counts"] == {"uvicorn": 3}
    assert (target / SITE / "uvicorn.py").read_bytes() == b"fixture"
    assert (target / "bin/uvicorn").read_bytes() == b"launcher"
    copied = target / record.relative_to(image)
    assert list(csv.reader(copied.read_text().splitlines())) == rows[:3] + rows[-1:]
    assert before == record.read_bytes()
    dist = guest.metadata.Distribution.at(copied.parent)
    checked = {Path(entry.locate()).resolve() for entry in dist.files}
    records.check_library(target / SITE, checked)
    assert len(checked) == 4 and target / "bin/uvicorn" in checked
    (target / SITE / "unowned.py").write_bytes(b"extra")
    with pytest.raises(ValueError):
        records.check_library(target / SITE, checked)


@pytest.mark.parametrize("bad", ["hash", "size", "duplicate", "missing", "empty", "unhashed", "wrong_version",
                                 "escape", "cache-escape", "extra-command", "link", "record", "occupied"])
def test_no_invalid_record_can_become_an_installed_dependency(guest, tmp_path, bad):
    image, target = tmp_path / "src", tmp_path / "fresh"
    record, rows = fixture(image)
    module = image / SITE / "uvicorn.py"
    if bad == "hash":
        module.write_bytes(b"changed")
    if bad == "size":
        rows[1][2] = "999"
    if bad == "duplicate":
        rows.append(rows[1])
    if bad == "missing":
        module.unlink()
    if bad == "empty":
        rows = []
    if bad == "unhashed":
        rows[1][1:] = ["", ""]
    if bad == "escape":
        rows[0][0] = "../../../../escaped"
    if bad == "cache-escape":
        rows[-2][0] = "../../../../__pycache__/evil.pyc"
    if bad == "extra-command":
        rows[0][0] = "../../../bin/app-engine"
    if bad == "link":
        module.rename(image / "other")
        try:
            module.symlink_to(image / "other")
        except OSError:
            pytest.skip("no symlinks")
    if bad == "record":
        rows.pop()
    if bad == "occupied":
        (target / SITE).mkdir(parents=True)
        (target / SITE / "uvicorn.py").write_bytes(b"before")
    write_rows(record, rows)
    with pytest.raises((ValueError, OSError)):
        guest.dependencies(image, target, {"uvicorn": "0" if bad == "wrong_version" else "0.54.0"})
    assert not (tmp_path / "escaped").exists()
    if bad == "occupied":
        assert (target / SITE / "uvicorn.py").read_bytes() == b"before"


def test_existing_darwin_contract_and_linux_launcher_select_separate_edges(guest, monkeypatch):
    import verify_installed_transport as installed

    calls = []
    monkeypatch.setattr(installed, "exercise_edge", lambda opt, mode, result, edge: calls.append((mode, edge)))
    opts = SimpleNamespace(root=Path("/fixture"))
    installed.exercise(opts, "console_strict", {})
    assert calls == [("console_strict", opts.root / "darwin-arm64")]
    guest.launch(opts, installed, {})
    assert calls[1:] == [(mode, opts.root / "linux-arm64") for mode in
                         ("console_default", "module_default", "console_strict", "module_strict")]


def test_fresh_install_uses_target_python_local_wheel_and_independent_check(guest, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append([str(i) for i in argv])
        assert kwargs["check"] is True and kwargs["stdin"] == subprocess.DEVNULL
        return SimpleNamespace(stdout=b"")

    monkeypatch.setattr(guest.subprocess, "run", run)
    root = Path("/test")
    guest.install(root, root / APP)
    create, pip = calls
    assert "--without-pip" in create and "--copies" in create and create[-1] == str(root / "env")
    assert {"--python", str(root / "env/bin/python"), "install", "--no-index", "--no-cache-dir", "--no-deps",
            "--only-binary=:all:", "--no-compile", str(root / APP)} <= set(pip)
    assert not any("://" in item or "find-links" in item for item in pip)


def test_checked_inventory_requires_exact_versions_ownership_and_source(guest):
    files = {"engine.py": "a" * 64}
    versions = {"uvicorn": "0.54.0", "app-engine": "0.3.6"}
    expected = {"files": files, "versions": versions}
    counts = {"uvicorn": 3}
    data = {"installed": files, "distributions": {
        "app-engine": {"version": "0.3.6", "hashed_files": 4},
        "uvicorn": {"version": "0.54.0", "hashed_files": 3},
    }}
    guest.verify_inventory(data, expected, counts)
    for damaged in ({"installed": {}}, {"installed": {**files, "other": "b" * 64}},
                    {"distributions": {**data["distributions"], "other": data["distributions"]["uvicorn"]}}):
        with pytest.raises(ValueError):
            guest.verify_inventory({**data, **damaged}, expected, counts)
    for changed in ({"version": "0.55.0"}, {"hashed_files": 2}):
        broken = json.loads(json.dumps(data))
        broken["distributions"]["uvicorn"].update(changed)
        with pytest.raises(ValueError):
            guest.verify_inventory(broken, expected, counts)


def test_package_pin_binds_the_wheel_and_target_arm64(lab, tmp_path):
    proof = RESULTS / "package-e9502dd.json"
    good = lab.load_proof(proof, PIN)
    assert good["wheel"]["name"] == APP
    with pytest.raises(ValueError):
        lab.load_proof(proof, "1" * 64)
    for field, change in [("source", "b" * 40), ("wheel", {"name": "../other.whl"}),
                          ("wheel", {"identical_builds": 1}), ("install", {"installed_files_verified": 1}),
                          ("tools", {"go": "go1.27.1"})]:
        data = json.loads(proof.read_bytes())
        if isinstance(change, str):
            data[field] = change
        else:
            data[field].update(change)
        raw = json.dumps(data).encode()
        path = tmp_path / "proof"
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            lab.load_proof(path, digest(raw))


def test_minimal_payload_binds_helpers_and_wheel_without_app_source(lab, tmp_path, monkeypatch):
    proof = lab.load_proof(RESULTS / "package-e9502dd.json", PIN)
    wheel = tmp_path / APP
    wheel.write_bytes(b"wheel")
    edge = b"arm64"
    proof["wheel"]["sha256"] = digest(wheel.read_bytes())
    proof["edges"]["linux-arm64"].update(sha256=digest(edge), bytes=len(edge))
    helper_pins = {"scripts/" + name: digest((ROOT / "scripts" / name).read_bytes()) for name in lab.HELPERS}
    files = {**helper_pins, **{f"app_engine/{i}.py": "a" * 64 for i in range(102)},
             **{name: "b" * 64 for name in lab.ASSETS}, "app_engine/multiplayer/test/extra.mjs": "c" * 64}
    monkeypatch.setattr(lab.switch, "linux_inputs", lambda *a: (edge, {"files": files}))
    monkeypatch.setattr(lab, "client", lambda *a: {name: b"curl" for name in lab.linux.CURL})
    stream = io.BytesIO()
    result = lab.stage((), tmp_path, stream, proof, tmp_path)
    assert stream.tell() == 0 and result["payload"] == digest(stream.getvalue())
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        members = set(archive.getnames())
        assert "support/scripts/transport_install_records.py" in members
        assert "support/scripts/verify_installed_transport.py" in members
        assert "support/scripts/linux_wheel_guest.py" in members
        assert not any(name.endswith("/engine.py") or "app_engine/" in name or name.startswith("ae/")
                       for name in members)
        expected = json.load(archive.extractfile("install/expected.json"))
        assert len(expected["files"]) == 107 and expected["wheel_sha256"] == digest(b"wheel")
        assert archive.extractfile("install/" + APP).read() == b"wheel"
        assert archive.extractfile("install/linux-arm64").read() == edge
        rows = archive.extractfile("checks.sha256").read()
        assert digest(rows) == result["checks_sha256"]
        assert set(rows.decode().splitlines()) == {
            f"{digest(archive.extractfile(name).read())}  {name}" for name in members - {"checks.sha256"}}
    files[next(iter(helper_pins))] = "e" * 64
    with pytest.raises(ValueError):
        lab.stage((), tmp_path, io.BytesIO(), proof, tmp_path)
    files.update(helper_pins)
    wheel.write_bytes(b"wrong")
    with pytest.raises(ValueError):
        lab.stage((), tmp_path, io.BytesIO(), proof, tmp_path)


def test_guest_is_networkless_unprivileged_and_checks_payload_twice(lab, tmp_path):
    for role in ("client", "debian"):
        argv = lab.linux.container(role, tmp_path / role, "/bin/bash")
        assert {"--pull=never", "--network=none", "--user=65534:65534", "--read-only", "--rm",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--platform=linux/arm64"} <= set(argv)
        assert not any(a.startswith(("--privileged", "--publish", "--volume", "--mount", "--cap-add")) for a in argv)
    for piece in ("CapEff", "NoNewPrivs", "findmnt", "/sys/class/net", "sha256sum -c", "SSLKEYLOGFILE",
                  "cmp -s", "/opt/hybrid-python/bin/python -I -B"):
        assert piece in lab.BOOT
    assert lab.BOOT.count("\nverify_inputs\n") == 2


def test_staged_helpers_cover_the_whole_import_chain_without_server_code(lab):
    names = {"verify_installed_transport.py", "transport_install_records.py"}
    pending = list(names)
    while pending:
        for node in ast.parse((ROOT / "scripts" / pending.pop()).read_bytes()).body:
            modules = []
            if isinstance(node, ast.Import):
                modules = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module]
            for name in modules:
                assert name.partition(".")[0] not in ("engine", "app_engine")
                filename = name + ".py"
                if (ROOT / "scripts" / filename).is_file() and filename not in names:
                    names.add(filename)
                    pending.append(filename)
    assert names == set(lab.HELPERS) | {"verify_installed_transport.py"}


@pytest.mark.parametrize("case", ["clean", "host", "context", "remote", "file", "other", "volume", "cpu"])
def test_daemon_requires_local_socket_both_pinned_images_and_no_volumes(lab, tmp_path, monkeypatch, case):
    endpoint = "unix:///local-fixture.sock"
    checked = []
    for var in ("DOCKER_CONTEXT", "DOCKER_HOST"):
        monkeypatch.delenv(var, raising=False)
    if case in ("host", "context"):
        monkeypatch.setenv("DOCKER_" + case.upper(), "override")
    monkeypatch.setattr(Path, "is_socket", lambda _: case != "file")

    def simulate(*args, **kw):
        assert case not in ("host", "context")
        if args[:3] == ("docker", "context", "inspect"):
            return "tcp://example.invalid" if case == "remote" else endpoint
        assert "--config" in args and endpoint in args
        if "info" in args:
            return "linux aarch64 29.1.0"
        assert 'index .Config "Volumes"' in args[-2]
        image = args[-1]
        checked.append(image)
        if image == lab.linux.IMAGES["client"]:
            if case == "other":
                return "other linux arm64 0"
            if case == "volume":
                return image + " linux arm64 1"
            if case == "cpu":
                return image + " linux amd64 0"
        return image + " linux arm64 0"

    monkeypatch.setattr(lab.package, "run", simulate)
    if case == "clean":
        assert endpoint in lab.daemon(tmp_path)[0]
        assert sorted(checked) == sorted(lab.switch.IMAGES.values())
    else:
        with pytest.raises(ValueError):
            lab.daemon(tmp_path)


@pytest.mark.parametrize("role", ["debian", "client"])
def test_absence_of_exact_owned_container_is_required(lab, tmp_path, monkeypatch, role):
    ident = "b" * 64
    path = tmp_path / (role + ".cid")
    observed = []

    def check(*argv, **kwargs):
        observed.append(argv)
        assert argv[-1] == "id=" + ident and "--no-trunc" in argv
        return ident if len(observed) == 1 else ""

    monkeypatch.setattr(lab.package, "run", check)
    for content in (None, "", "a" * 63, "a" * 64 + "\n" + ident):
        if content is not None:
            path.write_text(content)
        with pytest.raises(ValueError):
            lab.removed(("docker",), tmp_path, role)
    assert not observed
    path.write_text(ident)
    with pytest.raises(ValueError):
        lab.removed(("docker",), tmp_path, role)
    lab.removed(("docker",), tmp_path, role)


def test_inventory_rejects_an_external_or_changed_environment(guest, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "lib").mkdir()
    tool = bin_dir / "app-engine"
    tool.write_bytes(b"first")
    before = guest.environment_digest(tmp_path)
    tool.write_bytes(b"after")
    assert guest.environment_digest(tmp_path) != before
    try:
        (tmp_path / "lib64").symlink_to("lib", target_is_directory=True)
        (bin_dir / "outside").symlink_to(tmp_path.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlink support required")
    with pytest.raises(ValueError):
        guest.environment_digest(tmp_path)
    (bin_dir / "outside").unlink()
    assert len(guest.environment_digest(tmp_path)) == 64


def test_inventory_rejects_launchers_that_run_the_image_interpreter(guest, tmp_path, monkeypatch):
    program = tmp_path / "env/bin/app-engine"
    program.parent.mkdir(parents=True)
    program.write_text("#!/opt/hybrid-python/bin/python\n")
    program.chmod(0o700)
    monkeypatch.setattr(guest, "command", lambda *_: pytest.fail("unexpected invocation"))
    with pytest.raises(ValueError):
        guest.inventory(tmp_path, {}, {})


def test_guest_failure_keeps_only_the_phase_and_error_type(guest, monkeypatch, capsys, caplog):
    def failed(result):
        result.update(stage="inventory", install={"info": "synthetic-marker"})
        raise ValueError("synthetic-marker")

    monkeypatch.setattr(guest, "exercise", failed)
    assert guest.main() == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "FAIL", "stage": "inventory", "error": "ValueError"}
    assert "synthetic-marker" not in captured.err + caplog.text


def success(lab):
    proof = lab.load_proof(RESULTS / "package-e9502dd.json", PIN)
    data = json.loads((RESULTS / "installed-e9502dd.json").read_bytes())
    tools = {"installed_sha256": "b" * 64}
    result = {"status": "PASS", "stage": "complete", "python": "3.15.2", "platform": ["Linux", "aarch64"],
              "edge_sha256": proof["edges"]["linux-arm64"]["sha256"], "wheel_sha256": proof["wheel"]["sha256"],
              "pip": "26.2.2", "openssl": [3, 5, 0, 10, 0], "curl": "8.23.0", "modes": data["modes"],
              "install": {"env_sha256": "c" * 64, "image_records_sha256": "d" * 64,
                          "installed_sha256": tools["installed_sha256"], "omitted_bytecode": 42, "files": 107,
                          "distributions": proof["install"]["distributions"]}}
    return proof, tools, json.loads(json.dumps(result))


def done(data):
    return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode(),
                           stderr=b"AE_WHEEL guard\nAE_WHEEL inputs\nAE_WHEEL exercise\nAE_WHEEL finished\n")


def test_receipt_checks_real_launchers_and_approved_ciphers(lab):
    proof, tools, data = success(lab)
    mode = data["modes"]["console_strict"]
    mode["responses"]["3"]["handshake"]["cipher"] = "TLS_AES_256_GCM_SHA384"
    mode["exit_ns"] = 1
    assert lab.accepted(done(data), proof, tools, {}) == data
    with pytest.raises(ValueError):
        lab.accepted(done({**data, "pip": "26.3"}), proof, tools, {})


def damage_mode(data, bad):
    strict = data["modes"]["module_strict"]
    if bad == "payload":
        strict["responses"]["3"]["payload_bytes"] -= 1
    if bad == "group":
        strict["responses"]["2"]["handshake"]["group"] = "X25519"
    if bad == "h3":
        del strict["responses"]["3"]
    if bad == "count":
        strict["edge_observed"]["h3"] = 1
    if bad == "cleanup":
        strict["cleanup_ns"] = 10_000_000_001
    if bad == "drain":
        strict.update(exit_ns=5_000_000_001, cleanup_ns=6_000_000_000)
    if bad == "active":
        strict["runtime_active"] = False
    if bad == "udp":
        data["modes"]["console_default"]["default_udp_unused"] = False
    if bad == "missing":
        del data["modes"]["console_default"]
    if bad == "extra":
        strict["extra"] = "synthetic-marker"


@pytest.mark.parametrize("bad", ["source", "dependencies", "ownership", "binary", "payload", "group", "h3",
                                 "count", "cleanup", "drain", "active", "udp", "missing", "extra", "duplicate",
                                 "message", "internal", "stderr", "compiler", "role", "exit"])
def test_receipt_fails_closed_without_emitting_raw_data(lab, bad):
    proof, tools, data = success(lab)
    damage_mode(data, bad)
    if bad == "source":
        data["install"]["installed_sha256"] = "e" * 64
    if bad == "dependencies":
        data["install"]["distributions"]["uvicorn"]["version"] = "0"
    if bad == "ownership":
        data["install"]["distributions"]["httpx"]["hashed_files"] = 0
    if bad == "binary":
        data["edge_sha256"] = proof["edges"]["darwin-arm64"]["sha256"]
    if bad == "message":
        data["stage"] = "Bearer synthetic-marker"
    if bad == "internal":
        data = {"stage": "module_strict", "status": "FAIL", "error": "synthetic-marker"}
    if bad == "compiler":
        data["python"] = "3.13.5"
    if bad == "role":
        data["platform"] = ["Darwin", "arm64"]
    completed = done(data)
    if bad == "duplicate":
        completed.stdout = completed.stdout[:-1] + b', "stage": "complete"}'
    if bad == "stderr":
        completed.stderr += b"/tmp/synthetic-marker"
    if bad == "exit":
        completed.returncode = 1
    report = {}
    with pytest.raises((ValueError, KeyError)):
        lab.accepted(completed, proof, tools, report)
    assert "synthetic-marker" not in json.dumps(report)


def test_emulated_proof_and_payload_use_amd64_and_verified_arm_client(lab, tmp_path, monkeypatch):
    path = RESULTS / "package-e9502dd.json"
    proof = lab.load_proof(path, PIN, emulated_amd64=True)
    proof["edges"]["linux-amd64"]["status"] = "FAILED"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(proof))
    with pytest.raises(ValueError):
        lab.load_proof(bad, digest(bad.read_bytes()), emulated_amd64=True)
    proof = lab.load_proof(path, PIN, emulated_amd64=True)
    wheel, edge = b"wheel", b"amd64"
    (tmp_path / APP).write_bytes(wheel)
    proof["wheel"]["sha256"] = digest(wheel)
    proof["edges"]["linux-amd64"].update(sha256=digest(edge), bytes=len(edge))
    files = {"scripts/" + name: digest((ROOT / "scripts" / name).read_bytes()) for name in lab.HELPERS}
    files.update({f"app_engine/{i}.py": "a" * 64 for i in range(102)})
    files.update({name: "b" * 64 for name in lab.ASSETS})
    monkeypatch.setattr(lab.switch, "linux_inputs", lambda *a: pytest.fail("unexpected ARM64 edge"))
    monkeypatch.setattr(lab.amd, "linux_inputs", lambda *a: (edge, b"manifest", files))
    monkeypatch.setattr(lab, "client", lambda *a: {name: b"client" for name in lab.linux.CURL})
    with pytest.raises(ValueError):
        lab.stage((), tmp_path, io.BytesIO(), proof, tmp_path, emulated_amd64=True)
    monkeypatch.setattr(lab, "verify_arm_client", lambda *a: None)
    stream = io.BytesIO()
    lab.stage((), tmp_path, stream, proof, tmp_path, emulated_amd64=True)
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        assert "install/linux-arm64" not in archive.getnames()
        assert archive.extractfile("install/linux-amd64").read() == edge
        assert archive.getmember("install/linux-amd64").mode == 0o700
        assert archive.extractfile("wrapper").read() == lab.switch.WRAPPER
        assert json.load(archive.extractfile("install/expected.json"))["edge_sha256"] == digest(edge)


@pytest.mark.parametrize("bad", ["none", "changed", "wrong_arch", "wrapper"])
def test_client_requires_exact_previous_arm64_bytes_and_wrapper(lab, monkeypatch, bad):
    arm = b"\x7fELF\x02\x01\x01" + bytes(11) + (b"\x3e\x00" if bad == "wrong_arch" else b"\xb7\x00")
    payload = {key: arm for key in lab.linux.CURL}
    oracle = json.loads(lab.pinned(RESULTS / "linux-switch-e9502dd.json", lab.ARM_SWITCH))
    oracle["tools"].update({name: digest(data) for name, data in payload.items()})
    if bad == "wrapper":
        oracle["tools"]["wrapper"] = "f" * 64
    if bad == "changed":
        payload["usr/local/bin/curl"] += b"different"
    monkeypatch.setattr(lab, "pinned", lambda *a: json.dumps(oracle).encode())
    if bad == "none":
        lab.verify_arm_client(payload)
    else:
        with pytest.raises(ValueError):
            lab.verify_arm_client(payload)


def test_emulation_uses_both_exact_images_on_the_local_arm_daemon(lab, tmp_path, monkeypatch):
    docker = ("docker", "--host", "unix:///test.sock", "--config", str(tmp_path))
    checked = []
    monkeypatch.setattr(lab.amd, "daemon", lambda work: (docker, "linux aarch64 29.9.2"))

    def simulate(*argv, **kw):
        assert argv[:len(docker)] == docker and argv[-1] == lab.linux.IMAGES["client"]
        checked.append(argv[-1])
        return argv[-1] + (" linux arm64 0" if len(checked) == 1 else " linux amd64 0")

    monkeypatch.setattr(lab.package, "run", simulate)
    assert lab.daemon(tmp_path, emulated_amd64=True)[0] == docker and len(checked) == 1
    with pytest.raises(ValueError):
        lab.daemon(tmp_path, emulated_amd64=True)


@pytest.mark.parametrize("forced", [False, True])
def test_emulation_has_no_extra_mounts_no_privileges_and_same_deadline(lab, tmp_path, monkeypatch, forced):
    cid = "b" * 64
    visible = ""
    launch = []
    report = {}

    def simulate(*argv, **kw):
        nonlocal visible
        if "ps" in argv:
            assert argv[-1].startswith("label=app-engine.amd-wheel=")
            return visible
        assert argv[-3:] == ("rm", "-f", cid)
        visible = ""
        return cid

    def invoke(argv, **kwargs):
        nonlocal visible
        launch.append(argv)
        assert kwargs["timeout"] == 330
        assert {"--read-only", "--network=none", "--pull=never", "--user=65534:65534", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--init", "--log-driver=none", "--platform=linux/amd64",
                lab.amd.IMAGE, lab.BOOT, "--emulated-amd64"} <= set(argv)
        assert not any(a.startswith(("--privileged", "--publish", "--volume", "--mount", "--cap-add", "--add-host"))
                       for a in argv)
        assert argv.count("--tmpfs") == 1 and argv[argv.index("--tmpfs") + 1].startswith("/tmp:")
        Path(argv[argv.index("--cidfile") + 1]).write_text(cid)
        visible = cid if forced else ""
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(lab.package, "run", simulate)
    monkeypatch.setattr(lab.amd.time, "sleep", lambda *_: None)
    monkeypatch.setattr(lab.subprocess, "run", invoke)
    args = (("docker",), tmp_path, io.BytesIO(), "a" * 64, report)
    if forced:
        with pytest.raises(ValueError):
            lab.run_amd_wheel(*args)
        assert report["teardown"] == "forced"
    else:
        assert lab.run_amd_wheel(*args).returncode == 0 and report["teardown"] == "absent"
    assert len(launch) == 1


def test_amd_launch_keeps_exact_modes_with_separate_client(guest, monkeypatch):
    import verify_installed_transport as installed

    opts = SimpleNamespace(root=Path("/test"))
    calls = []
    monkeypatch.setattr(installed, "exercise_edge", lambda opt, mode, result, edge: calls.append((mode, edge)))
    guest.launch(opts, installed, {}, emulated_amd64=True)
    assert calls == [(mode, opts.root / "linux-amd64") for mode in guest.MODES]
    client = b"curl 8.23.0 (...) ngtcp2/1.22.1 nghttp3/1.13.1\nFeatures: HTTP2 HTTP3"
    assert guest.arm_client(client)["platform"] == ["Linux", "aarch64"]
    for wrong in (b"ngtcp2/1.22.1", b"nghttp3/1.13.1"):
        with pytest.raises(ValueError):
            guest.arm_client(client.replace(wrong, wrong + b"2"))


@pytest.mark.parametrize("bad", ["none", "crossed", "client", "timing", "group", "source", "phase"])
def test_separate_emulation_receipts_do_not_grant_native_credit(lab, bad):
    proof, tools, data = success(lab)
    with pytest.raises(ValueError):
        lab.accepted(done(data), proof, tools, {}, emulated_amd64=True)
    data.update(platform=["Linux", "x86_64"], edge_sha256=proof["edges"]["linux-amd64"]["sha256"],
                client={"platform": ["Linux", "aarch64"], "ngtcp2": "1.22.1", "nghttp3": "1.13.1"})
    with pytest.raises(ValueError):
        lab.accepted(done(data), proof, tools, {})
    if bad == "none":
        assert lab.accepted(done(data), proof, tools, {}, emulated_amd64=True) == data
        return
    if bad == "crossed":
        data["platform"] = ["Linux", "aarch64"]
    if bad == "client":
        data["client"]["platform"] = ["Linux", "x86_64"]
    if bad == "timing":
        data["modes"]["module_default"]["cleanup_ns"] = 10_000_000_001
    if bad == "group":
        data["modes"]["console_strict"]["responses"]["3"]["handshake"]["group"] = "X25519"
    if bad == "source":
        data["edge_sha256"] = proof["edges"]["linux-arm64"]["sha256"]
    if bad == "phase":
        del data["modes"]["module_strict"]
    with pytest.raises((ValueError, KeyError)):
        lab.accepted(done(data), proof, tools, {}, emulated_amd64=True)


@pytest.mark.parametrize("emulated", [True, False])
def test_only_the_explicit_emulated_cli_selects_amd(lab, monkeypatch, capsys, emulated):
    proof, tools, data = success(lab)
    observed = []

    def staged(*args, emulated_amd64):
        assert args[3] == proof and emulated_amd64 is emulated
        return {**tools, "checks_sha256": "a" * 64}

    def arm(*args, **kw):
        assert not emulated and args[2] == "debian"
        observed.append("arm")
        return done(data)

    def amd(*args):
        assert emulated
        observed.append("amd")
        args[-1]["teardown"] = "absent"
        data.update(platform=["Linux", "x86_64"], edge_sha256=proof["edges"]["linux-amd64"]["sha256"],
                    client=lab.guest.ARM_CLIENT)
        return done(data)

    args = ["test", "--root", "root", "--proof", str(RESULTS / "package-e9502dd.json"), "--sha256", PIN]
    monkeypatch.setattr("sys.argv", args + (["--emulated-amd64"] if emulated else []))
    monkeypatch.setattr(lab.signal, "signal", lambda *_: None)
    monkeypatch.setattr(lab, "os", SimpleNamespace(umask=lambda *_: None, getuid=lambda: 65534))
    monkeypatch.setattr(lab, "platform", SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"))
    monkeypatch.setattr(lab.package, "identity", lambda: "b" * 40)
    monkeypatch.setattr(lab, "daemon", lambda *a, **kw: ((), "linux aarch64 29.9.2"))
    monkeypatch.setattr(lab, "stage", staged)
    monkeypatch.setattr(lab, "removed", lambda *a: observed.append("retired"))
    monkeypatch.setattr(lab, "run_amd_wheel", amd)
    monkeypatch.setattr(lab.linux, "run_container", arm)
    assert lab.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert observed == (["amd"] if emulated else ["arm", "retired"])
    assert report["status"] == "PASS" and report["teardown"] == "absent" and report["evidence"] == data
    assert report["release"] == "BLOCKED" and report["go_default"] is False
    if emulated:
        assert report["scope"] == "linux-amd64-emulated-container-wheel"
        assert report["images"] == {"client": lab.linux.IMAGES["client"], "debian": lab.amd.IMAGE}
        assert all(report[key] is False for key in ("native_credit", "browser_credit", "performance_credit"))
    else:
        assert report["scope"] == "linux-arm64-offline-container-wheel" and report["images"] == lab.switch.IMAGES
        assert "native_credit" not in report
