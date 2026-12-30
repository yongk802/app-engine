"""Offline preflight and receipt integrity. Unit tests never start Docker."""
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def linux():
    path = Path(__file__).resolve().parents[1] / "scripts/run_linux_provider.py"
    spec = importlib.util.spec_from_file_location("linux_provider", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sealed_container_arguments(linux, tmp_path):
    for role in ("debian", "client"):
        cid = tmp_path / "cid"
        cmd = linux.container(role, cid, "/bin/sh")
        for flag in ("--pull=never", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
                     "--security-opt=no-new-privileges", "--user=65534:65534"):
            assert flag in cmd
        assert not any(part.startswith(("--privileged", "--publish", "--volume", "--mount")) for part in cmd)
        assert cmd[-1] == linux.IMAGES[role] and str(cid) in cmd
        assert len(cmd[-1]) == 71 and cmd[-1].startswith("sha256:")
    with pytest.raises(KeyError):
        linux.container("other", cid, "/bin/sh")
    with pytest.raises(KeyError):
        linux.container("go", cid, "/bin/sh")


def test_local_pins_and_complete_engine_input(linux):
    assert {"model-registry.json", "knowledge", "launcher.html", "app.schema.json"} <= set(linux.SOURCES)
    assert all((linux.ROOT / name).exists() for name in linux.SOURCES)
    assert linux.ENV["GONOPROXY"] == "none" and not linux.ENV["GOPRIVATE"]
    assert linux.ENV["GOVCS"] == "*:off"
    assert linux.local_docker("unix:///public/example.sock") == ("docker", "--host", "unix:///public/example.sock")
    for url in ("unix://relative", "tcp://127.0.0.1", "ssh://host", "unix:///tmp/path\nextra"):
        with pytest.raises(ValueError):
            linux.local_docker(url)


def test_git_archive_revision_is_checked_before_forwarding_to_the_sealed_policy(linux):
    import io
    import tarfile

    rev = "a" * 40
    for headers in ({"comment": rev}, {}, {"comment": "b" * 40}):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT, pax_headers=headers) as tar:
            tar.addfile(tarfile.TarInfo("ae/engine.py"))
        if headers.get("comment") == rev:
            assert linux.archive_revision(stream, rev) == rev and stream.tell() == 0
        else:
            with pytest.raises(ValueError):
                linux.archive_revision(stream, rev)
    script = (linux.EDGE / "linux-provider.sh").read_text()
    assert '--expected-revision "$2"' in script and "$# == 2" in script


def test_policy_receives_the_host_verified_archive_revision(linux, monkeypatch):
    import os
    import tarfile
    from types import SimpleNamespace

    rev = "b" * 40
    monkeypatch.setattr(linux, "os", SimpleNamespace(getuid=lambda: 501, environ={}))
    monkeypatch.setattr(linux, "platform", SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"))
    monkeypatch.setattr(linux, "identity", lambda: rev)

    def output(*args):
        if "context" in args:
            return "unix:///local"
        return "linux aarch64 29.1.2" if "info" in args else args[-1] + " arm64"

    def stage(docker, stream, work, mode, revision, go_archive):
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT, pax_headers={"comment": revision}) as tar:
            tar.addfile(tarfile.TarInfo("ae/engine.py"))
        return {}

    def container(docker, work, role, shell, argv, *, src):
        assert role == "debian" and shell == "/bin/bash" and src.tell() == 0
        assert os.lseek(src.fileno(), 0, os.SEEK_CUR) == 0
        assert argv[1].endswith('linux-provider.sh "$1" "$2"') and argv[2:] == ["provider", "policy", rev]
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"AE_STEP policy\n")

    monkeypatch.setattr(linux, "output", output)
    monkeypatch.setattr(linux, "stage", stage)
    monkeypatch.setattr(linux, "run_container", container)
    monkeypatch.setattr(linux, "parse", lambda raw, mode, revision, hashes: revision)
    report = {}
    linux.exercise("policy", report, None)
    assert report["evidence"] == report["source"] == rev


def test_toolchain_extracts_only_verified_linux_inputs(linux, tmp_path, monkeypatch):
    import io
    import tarfile

    path = tmp_path / "go-arm64.tgz"
    rows = {"go/bin/go": b"go", "go/VERSION": b"go1.27.5\n", "go/src/a.go": b"file"}
    with tarfile.open(path, "w:gz") as bundle:
        for name, raw in rows.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            bundle.addfile(entry, io.BytesIO(raw))
    require_sha = linux.digest(path)
    with tarfile.open(tmp_path / "output", "w") as out:
        with pytest.raises(ValueError):
            linux.add_compiler(out, path, "policy")
        assert not out.getmembers()
        monkeypatch.setattr(linux, "GO_ARCHIVE", require_sha)
        linux.add_compiler(out, path, "policy")
        assert {e.name for e in out.getmembers()} == {"usr/local/go/bin/go", "usr/local/go/VERSION"}
    with tarfile.open(tmp_path / "full", "w") as out:
        linux.add_compiler(out, path, "provider")
        assert {e.name for e in out.getmembers()} == {"usr/local/" + name for name in rows}
    path.write_bytes(b"unverified")
    with tarfile.open(tmp_path / "changed", "w") as out, pytest.raises(ValueError):
        linux.add_compiler(out, path, "provider")


def test_exclusive_files_and_pinned_modules(linux):
    modules = linux.modules()
    assert len(modules) == 10
    assert modules["github.com/quic-go/quic-go"][0] == "v0.67.0"
    with pytest.raises(ValueError):
        linux.modules("../outside v0.7.0 h1:invalid")
    with pytest.raises(ValueError):
        linux.modules("example.com/pkg v0.1.0 h1:bad")
    with pytest.raises(ValueError):
        linux.modules((linux.EDGE / "go.sum").read_text().replace("v0.67.0", "v0.66.0"))


@pytest.mark.parametrize("raw", [
    b'{}', b'null', b'{"schema":"http3-provider-policy.v1","release":"PASS"}',
    b'{"go_default":true,"go_default":false}', b'{"id":"Bearer secret"}', b'{}\n{}', b'{',
    b'{"field":"CLIENT_RANDOM test"}', b'{"key":"-----BEGIN PRIVATE KEY-----"}',
])
def test_invalid_output_never_surfaces(linux, raw):
    with pytest.raises(ValueError) as caught:
        linux.parse(raw, "provider", "a"*40, {})
    assert "secret" not in str(caught.value) and "PRIVATE KEY" not in str(caught.value)


def sample_report(linux, mode, monkeypatch):
    root = linux.ROOT / "benchmarks/results/2026-12-30-readiness"
    sample = json.loads((root / f"{mode}-60731af.json").read_bytes())
    # This in-memory parser fixture describes the current compiler, never rewrite archived observations.
    sample.get("versions", sample)["go"] = "1.27.5"
    # The original sources can evolve after this frozen schema example.
    base = linux.ROOT if mode == "policy" else linux.EDGE
    pins = {(base / name).resolve(): sha for name, sha in sample["source_sha256"].items()}
    monkeypatch.setattr(linux, "digest", lambda path: pins[path])
    return sample


def test_counters_do_not_excuse_dispatched_refusal(linux, monkeypatch):
    old = sample_report(linux, "policy", monkeypatch)
    for failure in ("wrong_host", "unexpected_dispatch", "wrong_revision", "missing_peer", "early_data"):
        data = json.loads(json.dumps(old))
        versions = data["versions"]
        versions["host"] = ["Linux", "aarch64"]
        hashes = {key: versions[key]["sha256"] for key in ("edge", "h3_probe")}
        strict = data["results"]["hybrid_required"]
        if failure == "wrong_host":
            versions["host"] = ["Darwin", "arm64"]
        elif failure == "unexpected_dispatch":
            strict["x25519_h3"]["dispatches"] = 1
        elif failure == "wrong_revision":
            versions["edge"]["revision"] = "a"*40
        elif failure == "missing_peer":
            strict["h3"]["private"]["mtls"] = False
        else:
            strict["h3"]["private"]["resumed"] = True
        with pytest.raises(ValueError):
            linux.parse(json.dumps(data).encode(), "policy", old["versions"]["edge"]["revision"], hashes)


@pytest.mark.parametrize("mode", ["policy", "provider"])
def test_parser_accepts_known_shape_but_rejects_unmatched_sources(linux, mode, monkeypatch):
    # Synthetic host field for parser coverage only. Never write or publish this object.
    sample = sample_report(linux, mode, monkeypatch)
    versions = sample.get("versions", sample)
    versions["host"] = ["Linux", "aarch64"]
    hashes = {key: versions[key]["sha256"] for key in ("edge", "h3_probe") if key in versions}
    rev = "60731af230feb3bcbc82aa1994a3aac3d877a509"
    assert linux.parse(json.dumps(sample).encode(), mode, rev, hashes)["release"] == "BLOCKED"
    stale = json.loads(json.dumps(sample))
    stale.get("versions", stale)["go"] = "1.27.2"
    with pytest.raises(ValueError):
        linux.parse(json.dumps(stale).encode(), mode, rev, hashes)
    bad = json.loads(json.dumps(sample))
    bad["results"]["extra"] = "unused"
    with pytest.raises(ValueError):
        linux.parse(json.dumps(bad).encode(), mode, rev, hashes)
    bad = json.loads(json.dumps(sample))
    if mode == "policy":
        bad["results"]["renewed_strict"] = {}
    else:
        bad["results"]["scope"]["active_connections"] = 1
    with pytest.raises(ValueError):
        linux.parse(json.dumps(bad).encode(), mode, rev, hashes)
    with pytest.raises(ValueError):
        linux.parse(json.dumps(sample).encode().replace(b'"BLOCKED"', b'"Bea\\u0072er secret"'), mode, rev, hashes)
    sample["source_sha256"][next(iter(sample["source_sha256"]))] = "0" * 64
    with pytest.raises(ValueError):
        linux.parse(json.dumps(sample).encode(), mode, rev, hashes)
