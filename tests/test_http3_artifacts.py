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
    good = ("edge: go1.27.5\n\tpath\tapp-engine-http3-edge\n"
            "\tdep\tgithub.com/quic-go/quic-go\tv0.67.0\th1:Hkbp3hI0oyGE3yAo/+HlqLNnxhoxwdW397waplyrXCQ=\n"
            "\tbuild\tvcs=git\n\tbuild\tCGO_ENABLED=0\n\tbuild\tGOARCH=arm64\n\tbuild\tGOOS=darwin\n"
            f"\tbuild\tvcs.revision={rev}\n\tbuild\tvcs.modified=false\n")
    artifact.build_info(good, rev, "darwin", "arm64")
    with pytest.raises(ValueError):
        artifact.build_info(good.replace("1.27.5", "1.27.2"), rev, "darwin", "arm64")
    for key in (rev, "1.27.5", "0.67.0", "arm64", "darwin", "modified=false", "CGO_ENABLED=0"):
        with pytest.raises(ValueError):
            artifact.build_info(good.replace(key, "wrong"), rev, "darwin", "arm64")


def test_incomplete_stage_has_no_operator_success(artifact, monkeypatch, tmp_path):
    def timeout(*args):
        raise RuntimeError("never copy unsanitized details")

    monkeypatch.setattr(artifact, "stage", timeout)
    report = artifact.measure(tmp_path, tmp_path)
    assert report["status"] == report["release"] == "BLOCKED" and report["go_default"] is False
    assert "unsanitized" not in str(report)


def test_ignored_go_input_is_still_an_extra_file(artifact, tmp_path):
    folder = tmp_path / "scripts/http3-edge"
    folder.mkdir(parents=True)
    (folder / "main.go").write_bytes(b"source")
    pins = {"scripts/http3-edge/main.go": hashlib.sha256(b"source").hexdigest(), "engine.py": "other"}
    artifact.edge_inputs(tmp_path, pins)
    (folder / "ignored.go").write_bytes(b"ignored")
    with pytest.raises(ValueError):
        artifact.edge_inputs(tmp_path, pins)


def test_unrecorded_library_and_top_level_module_are_rejected(artifact, tmp_path):
    import transport_install_records as records
    lib = tmp_path / "lib"
    lib.mkdir()
    expected = lib / "engine.py"
    expected.write_bytes(b"fixture")
    records.check_library(lib, {expected})
    extra = lib / "unknown.py"
    extra.write_bytes(b"unrecorded")
    with pytest.raises(ValueError):
        records.check_library(lib, {expected})
    with pytest.raises(ValueError):
        records.app_member(extra, lib, tmp_path)
    nested = lib / "app_engine"
    nested.mkdir()
    (nested / "added.py").write_bytes(b"also unrecorded")
    with pytest.raises(ValueError):
        records.check_library(lib, {expected, extra})


def test_only_declared_entry_points_are_permitted(artifact, tmp_path):
    import transport_install_records as records
    for name in ("app-engine", "app-engine-players", "app-engine-review", "app-engine-manifest"):
        assert records.app_member(tmp_path / "bin" / name, tmp_path / "lib", tmp_path) is None
    with pytest.raises(ValueError):
        records.app_member(tmp_path / "bin/other-command", tmp_path / "lib", tmp_path)
