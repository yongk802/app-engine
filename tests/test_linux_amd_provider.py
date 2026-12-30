"""Synthetic archives and process results only. No Docker, sockets, keys or live runs."""

import hashlib
import importlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:f9ea2310ab4e9833de37ca2b421ef8313764b45a5d3c4dbf5718c6ae7efb6c15"
SOURCE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
EDGE = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00\x3e\x00" + bytes(80)
GOOD = b"AE_AMD guard\nAE_AMD inputs\nAE_AMD locks\nAE_AMD verify\nAE_AMD diagnostics\nAE_AMD finished\n"
CID = "a" * 64
DOCKER = ("docker", "--host", "unix:///synthetic.sock")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("run_linux_amd_provider")


@pytest.fixture
def bundle(lab, monkeypatch, tmp_path):
    package = lab.package
    root, work = tmp_path / "release", tmp_path / "work"
    root.mkdir()
    work.mkdir()
    content = {"requirements.txt": b"locked", "scripts/verify_http3_deployment_tls.py": b"fixture"}
    files = {name: sha(raw) for name, raw in content.items()}
    manifest = {"schema": "app-engine.switch-inputs.v1", "source": SOURCE, "files": files,
                "edge_sha256": "d" * 64, "curl_sha256": "c" * 64}
    (root / "manifest.json").write_text(json.dumps(manifest))
    (root / "linux-amd64").write_bytes(EDGE)
    (root / "linux-arm64").write_bytes(b"wrong architecture")
    proof = {"schema": "app-engine.artifacts.v1", "source": SOURCE, "stage": "complete", "status": "PASS",
             "release": "BLOCKED", "go_default": False, "file_count": len(files), "curl_sha256": "c" * 64,
             "tools": {"go": "go1.27.5"}, "manifest_sha256": sha((root / "manifest.json").read_bytes()),
             "edges": {"darwin-arm64": {"sha256": manifest["edge_sha256"]},
                       "linux-amd64": {"sha256": sha(EDGE), "bytes": len(EDGE), "status": "BUILT"}}}

    def archive(dest, rev, paths):
        assert rev == SOURCE and paths == package.FILES
        for name, raw in content.items():
            (dest / name).parent.mkdir(exist_ok=True, parents=True)
            (dest / name).write_bytes(raw)

    def run(*args, **kwargs):
        if args[0] == "git":
            assert args[1:] == ("merge-base", "--is-ancestor", SOURCE, "HEAD")
            return ""
        assert args[:3] == ("go", "version", "-m") and Path(args[3]).read_bytes() == EDGE
        return ("edge: go1.27.5\n\tpath\tapp-engine-http3-edge\n\t" + "\t".join(package.QUIC)
                + "\n\tbuild\tGOOS=linux\n\tbuild\tGOARCH=amd64\n\tbuild\tCGO_ENABLED=0\n"
                + "\tbuild\tvcs=git\n\tbuild\tvcs.revision=" + SOURCE + "\n\tbuild\tvcs.modified=false\n")

    monkeypatch.setattr(package, "FILES", ("requirements.txt", "scripts"))
    monkeypatch.setattr(package, "archive", archive)
    monkeypatch.setattr(package, "run", run)
    return root, work, proof, content


def test_proof_and_stream_bind_the_actual_amd64_binary_and_archived_fixture(lab, bundle):
    root, work, proof, content = bundle
    path = root / "proof.json"
    path.write_text(json.dumps(proof))
    data = lab.load_proof(path, sha(path.read_bytes()))
    stream = io.BytesIO()
    result = lab.stage(root, data, work, stream)
    assert stream.tell() == 0 and result["payload_sha256"] == sha(stream.getvalue())
    assert result["edge_sha256"] == sha(EDGE) and result["manifest_sha256"] == proof["manifest_sha256"]
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        assert set(archive.getnames()) == {"edge", "manifest.json", "checks.sha256", *("ae/" + k for k in content)}
        assert archive.extractfile("edge").read() == EDGE and archive.getmember("edge").mode == 0o700
        checks = archive.extractfile("checks.sha256").read()
        assert sha(checks) == result["checks_sha256"]
        assert set(checks.decode().splitlines()) == {
            f"{sha(archive.extractfile(name).read())}  {name}" for name in archive.getnames() if name != "checks.sha256"}


@pytest.mark.parametrize("bad", ["pin", "duplicate", "source", "go", "default", "release", "missing", "status"])
def test_proof_cannot_select_a_different_build(lab, bundle, bad):
    root, _, data, _ = bundle
    if bad == "source":
        data["source"] = "a" * 40
    if bad == "default":
        data["go_default"] = 0
    if bad == "go":
        data["tools"]["go"] = "go1.27.2"
    if bad == "release":
        data["release"] = "PASS"
    if bad == "missing":
        del data["edges"]["linux-amd64"]
    if bad == "status":
        data["edges"]["linux-amd64"]["status"] = "FAILED"
    raw = json.dumps(data).encode()
    if bad == "duplicate":
        raw = raw[:-1] + b', "go_default": false}'
    path = root / "proof.json"
    path.write_bytes(raw)
    with pytest.raises((ValueError, KeyError)):
        lab.load_proof(path, "e" * 64 if bad == "pin" else sha(raw))


@pytest.mark.parametrize("bad", ["arch", "hash", "manifest", "source", "revision", "link"])
def test_rejects_modified_or_cross_target_package(lab, bundle, monkeypatch, bad):
    root, work, data, content = bundle
    target = root / "linux-amd64"
    if bad == "arch":
        target.write_bytes(EDGE[:18] + b"\xb7\x00" + EDGE[20:])
        data["edges"]["linux-amd64"]["sha256"] = sha(target.read_bytes())
    elif bad == "hash":
        target.write_bytes(EDGE[:-1] + b"x")
    elif bad == "manifest":
        (root / "manifest.json").write_text("{}")
    elif bad == "source":
        content["requirements.txt"] = b"different"
    elif bad == "revision":
        run = lab.package.run
        monkeypatch.setattr(lab.package, "run", lambda *a, **kw: run(*a, **kw).replace(SOURCE, "a" * 40))
    else:
        target.rename(root / "elsewhere")
        try:
            target.symlink_to(root / "elsewhere")
        except OSError:
            pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        lab.stage(root, data, work, io.BytesIO())


def test_command_is_unprivileged_offline_and_provider_only(lab, tmp_path):
    args = lab.container(tmp_path / "id", "label=example", "f" * 64)
    assert {"run", "--rm", "--network=none", "--read-only", "--user=65534:65534", "--pull=never", "--init",
            "--security-opt=no-new-privileges", "--cap-drop=ALL", "--platform=linux/amd64", "--log-driver=none",
            "--add-host=play.deployment.test:127.0.0.1", "--add-host=mcp.deployment.test:127.0.0.1", IMAGE} <= set(args)
    assert not any(a.startswith(("--mount", "--volume", "--privileged", "--cap-add", "--publish", "--device",
                                 "--sysctl", "--env", "--net=host", "-p=", "-v=")) for a in args)
    assert {args[i+1].split(":")[0] for i, arg in enumerate(args) if arg == "--tmpfs"} == {
        "/tmp", "/var/lib/nginx", "/var/log/nginx"}
    script = args[args.index("-euc") + 1]
    for label in ("ip_unprivileged_port_start", "/opt/deployment-python/bin/python", "/opt/hybrid-python/bin/python",
                  "verify_http3_deployment_tls.py", "--providers-only", "sha256sum -c", "NoNewPrivs", "CapEff"):
        assert label in script
    assert "--public-browser" not in script and "SSLKEYLOGFILE" in script


def test_private_nginx_syntax_diagnostics_are_verified_before_export(lab):
    # Exercise the exact inline log matcher with synthetic paths in memory.
    rows = []
    for lane in ("conventional", "compatibility", "hybrid-required"):
        path = f"/tmp/scratch/deployment-{lane}-_a1a2a3a/nginx.conf"
        rows.extend([f"nginx: the configuration file {path} syntax is ok",
                     f"nginx: configuration file {path} test is successful"])
    raw = ("\n".join(rows) + "\n").encode()
    assert "def nginx_syntax(raw)" in lab.BOOT and lab.nginx_syntax(raw)
    for changed in (b"", raw + b"private\n", raw[:-1], raw.replace(b"compatibility", b"hybrid-required"),
                    raw.replace(b"_a1a2a3a", b"_a1a2a3b", 1), raw.replace(b"synt", b"token")):
        assert not lab.nginx_syntax(changed)


@pytest.mark.parametrize("bad", [None, "endpoint", "daemon", "image", "volume", "override"])
def test_only_local_pinned_emulation_daemon(lab, monkeypatch, tmp_path, bad):
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        monkeypatch.delenv(key, raising=False)
    if bad == "override":
        monkeypatch.setenv("DOCKER_HOST", "tcp://invalid")
    endpoint = "unix:///test.sock"
    monkeypatch.setattr(Path, "is_socket", lambda p: p == Path("/test.sock"))

    def answer(*args, **kw):
        assert bad != "override"
        if args[:3] == ("docker", "context", "inspect"):
            return "ssh://remote" if bad == "endpoint" else endpoint
        assert endpoint in args and "--config" in args
        if "info" in args:
            return "linux " + ("x86_64" if bad == "daemon" else "aarch64") + " 29.1.0"
        assert args[-1] == IMAGE
        # Docker 29 omits the Volumes key entirely on this image.
        assert 'index .Config "Volumes"' in args[-2]
        return (IMAGE if bad != "image" else "sha256:" + "b" * 64) + " linux amd64 " + (
            "1" if bad == "volume" else "0")

    monkeypatch.setattr(lab.package, "run", answer)
    if bad:
        with pytest.raises(ValueError):
            lab.daemon(tmp_path)
    else:
        docker, info = lab.daemon(tmp_path)
        assert endpoint in docker and info == "linux aarch64 29.1.0"


def sample():
    data = json.loads((ROOT / "benchmarks/results/2026-12-25-http3-deployment-tls.json").read_bytes())["debian"]["amd64"]
    del data["execution"], data["verifier_image"]
    data.update(browser_certificate={"served_certificates": 1,
                                    "trust": "fresh lab root installed only in disposable browser profiles"},
                edge_sha256=sha(EDGE))
    return data


@pytest.mark.parametrize("case", ["unchanged", "immediate", "alert"])
def test_explicit_provider_results_with_and_without_startup_race(lab, case):
    data = sample()
    if case == "immediate":
        data["lanes"]["conventional"]["nginx_tls"]["browser"].pop(1)
    if case == "alert":
        data["lanes"]["hybrid-required"]["private_mcp"]["X25519"]["failure"] = "handshake_failure_alert"
    done = SimpleNamespace(stdout=json.dumps(data).encode(), stderr=GOOD, returncode=0)
    result = lab.accepted(done, sha(EDGE), {})
    assert result["lanes"] == data["lanes"] and "browser_certificate" not in result


@pytest.mark.parametrize("case", ["keys", "unknown", "raw", "arch", "binary", "mcp", "browser", "stock", "fallback",
                                   "quic", "x25519", "tls12", "name", "duplicate", "exit", "step", "late"])
def test_evidence_rejects_partial_lanes_ambiguous_results_and_raw_output(lab, case):
    data = sample()
    strict = data["lanes"]["hybrid-required"]
    if case == "keys":
        data["extra"] = "PRIVATE KEY test-marker"
    if case == "unknown":
        data["extra"] = "test-marker"
    if case == "arch":
        data["architecture"] = "aarch64"
    if case == "binary":
        data["edge_sha256"] = "e" * 64
    if case == "mcp":
        strict["mcp"]["expected_role_and_bearer"] = 1
    if case == "browser":
        strict["browsers"] = {"status": "PASS"}
    if case == "stock":
        strict["stock_strict"]["refused_before_binding"] = False
    if case == "fallback":
        strict["debian_curl"] = ["200 1.1"]
    if case == "quic":
        strict["openssl"]["quic"]["group"] = "X25519"
    if case == "x25519":
        strict["private_mcp"]["X25519"]["verified"] = True
    if case == "tls12":
        strict["openssl"]["tls12_only"]["failure"] = None
    if case == "name":
        strict["openssl"]["wrong_name"]["verified"] = True
    raw = json.dumps(data).encode()
    if case == "duplicate":
        raw = raw[:-1] + b', "lanes": {}}'
    log = {"step": GOOD.replace(b"locks", b"inputs"), "late": GOOD[:-1], "raw": GOOD + b"/tmp/test-marker"}.get(case, GOOD)
    done = SimpleNamespace(stdout=raw, stderr=log, returncode=int(case == "exit"))
    report = {}
    with pytest.raises((ValueError, KeyError)):
        lab.accepted(done, sha(EDGE), report)
    assert "test-marker" not in json.dumps(report)


@pytest.mark.parametrize("mode", ["normal", "timeout", "foreign", "missing", "stuck", "forced"])
def test_teardown_checks_only_private_label_and_exact_id(lab, tmp_path, monkeypatch, mode):
    report, removed = {}, []
    visible = ""

    def command(*args, **kwargs):
        nonlocal visible
        if "ps" in args:
            assert "--no-trunc" in args and any(a.startswith("label=") for a in args)
            return visible
        assert args[-3:] == ("rm", "-f", CID)
        removed.append(args[-1])
        if mode != "stuck":
            visible = ""
        return CID

    def invoke(argv, **kwargs):
        nonlocal visible
        assert "--rm" in argv and kwargs["timeout"] <= 600
        path = Path(argv[argv.index("--cidfile") + 1])
        if mode != "missing":
            path.write_text(CID)
        visible = "" if mode == "normal" else "b" * 64 if mode == "foreign" else CID
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv, 20)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(lab.package, "run", command)
    monkeypatch.setattr(lab.subprocess, "run", invoke)
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    if mode == "normal":
        lab.run_container(DOCKER, tmp_path, io.BytesIO(), "f" * 64, report)
        assert not removed and report["teardown"] == "absent"
    else:
        with pytest.raises((ValueError, subprocess.TimeoutExpired)):
            lab.run_container(DOCKER, tmp_path, io.BytesIO(), "f" * 64, report)
        assert removed == ([CID] if mode in ("timeout", "stuck", "forced") else [])
        assert report["teardown"] != "absent"


@pytest.mark.parametrize("failed", [True, False])
def test_main_reports_fixed_scope_and_does_not_repeat_raw_failures(lab, monkeypatch, capsys, failed):
    def simulate(options, report):
        if failed:
            raise ValueError("private-marker")
        report.update(status="PASS", stage="complete")

    monkeypatch.setattr(lab, "exercise", simulate)
    monkeypatch.setattr(lab, "os", SimpleNamespace(umask=lambda *_: None))
    monkeypatch.setattr(lab.signal, "signal", lambda *_: None)
    monkeypatch.setattr("sys.argv", ["test", "--root", "root", "--proof", "proof", "--sha256", "a" * 64])
    assert lab.main() == int(failed)
    raw = capsys.readouterr()
    assert "private-marker" not in raw.out + raw.err
    report = json.loads(raw.out)
    assert report["scope"] == "linux-amd64-emulated-providers-only"
    assert report["status"] == ("BLOCKED" if failed else "PASS")
    assert report["release"] == "BLOCKED" and report["image"] == IMAGE
    assert all(report[key] is False for key in ("go_default", "native_credit", "browser_credit", "h3_application_credit"))
