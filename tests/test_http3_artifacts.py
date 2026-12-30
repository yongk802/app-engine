"""Offline negative cases for the private release evidence."""
import hashlib
from pathlib import Path

import pytest


@pytest.fixture
def artifact(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import stage_http3_artifacts
    return stage_http3_artifacts


def test_archive_inventory_skips_environment_and_refuses_untracked_programs(artifact, tmp_path):
    src = tmp_path / "src"
    (src / "app_engine").mkdir(parents=True)
    (src / "app_engine/mod.py").write_bytes(b"ok")
    (src / ".venv").mkdir()
    (src / ".venv/hidden").write_bytes(b"unrelated")
    pin = {"app_engine/mod.py": hashlib.sha256(b"ok").hexdigest()}
    artifact.inventory(src, pin, ("app_engine",))
    for kind in ("missing", "extra", "changed"):
        path = src / ("app_engine/other.py" if kind == "extra" else "app_engine/mod.py")
        if kind == "missing":
            path.unlink()
        else:
            path.write_bytes(b"different")
        with pytest.raises(ValueError):
            artifact.inventory(src, pin, ("app_engine",))
        if kind == "extra":
            path.unlink()
        else:
            path.write_bytes(b"ok")


@pytest.mark.skipif(__import__("os").name != "posix", reason="symlink fixture")
def test_root_and_descendant_symlinks_cannot_satisfy_checks(artifact, tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "a").write_bytes(b"x")
    pin = {"scripts/a": hashlib.sha256(b"x").hexdigest()}
    link = root / "scripts"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        artifact.inventory(root, pin, ("scripts",))
    link.unlink()
    link.mkdir()
    (link / "a").symlink_to(outside / "a")
    with pytest.raises(ValueError):
        artifact.inventory(root, pin, ("scripts",))


def test_output_location_must_be_fresh_and_outside_checkout(artifact, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "empty"
    with pytest.raises(ValueError):
        artifact.new_folder(source / "work", source)
    artifact.new_folder(target, source)
    with pytest.raises((ValueError, FileExistsError)):
        artifact.new_folder(target, source)


def test_installation_digest_binds_filename_contents_and_mode(artifact, tmp_path):
    path = tmp_path / "files"
    path.mkdir()
    program = path / "run"
    program.write_bytes(b"ok")
    start = artifact.env_digest(tmp_path)
    program.write_bytes(b"changed")
    assert start != artifact.env_digest(tmp_path)
    program.write_bytes(b"ok")
    assert start == artifact.env_digest(tmp_path)
    if __import__("os").name == "posix":
        program.chmod(0o700)
        assert start != artifact.env_digest(tmp_path)
    program.rename(path / "other")
    assert start != artifact.env_digest(tmp_path)


@pytest.mark.skipif(__import__("os").name != "posix", reason="symlink fixture")
def test_only_the_known_venv_interpreter_may_be_a_link(artifact, tmp_path):
    store = tmp_path / "bin"
    store.mkdir()
    (store / "python").symlink_to(artifact.sys.executable)
    assert len(artifact.env_digest(tmp_path)) == 64
    (store / "other").symlink_to(artifact.sys.executable)
    with pytest.raises(ValueError):
        artifact.env_digest(tmp_path)


def test_go_build_must_match_source_and_target(artifact):
    rev = "a" * 40
    good = ("edge: go1.27.2\n\tpath\tapp-engine-http3-edge\n"
            "\tdep\tgithub.com/quic-go/quic-go\tv0.67.0\th1:something\n"
            "\tbuild\tCGO_ENABLED=0\n\tbuild\tGOARCH=arm64\n\tbuild\tGOOS=darwin\n"
            f"\tbuild\tvcs.revision={rev}\n\tbuild\tvcs.modified=false\n")
    artifact.build_info(good, rev, "darwin", "arm64")
    for key in (rev, "1.27.2", "0.67.0", "arm64", "darwin", "modified=false", "CGO_ENABLED=0"):
        with pytest.raises(ValueError):
            artifact.build_info(good.replace(key, "wrong"), rev, "darwin", "arm64")


def test_incomplete_stage_has_no_operator_success(artifact, monkeypatch, tmp_path):
    def timeout(*args):
        raise RuntimeError("never copy unsanitized details")

    monkeypatch.setattr(artifact, "stage", timeout)
    report = artifact.measure(tmp_path, tmp_path)
    assert report["status"] == report["release"] == "BLOCKED" and report["go_default"] is False
    assert "unsanitized" not in str(report)
