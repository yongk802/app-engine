"""Exercise only the host checks with synthetic files, reports and compiler output."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

LAB = Path(__file__).resolve().parents[1] / "scripts/http3-buffer-lab"
REVISION = "b" * 40
COMPILER = "go version go1.27.5 darwin/arm64"
TOOLS = {"edge": b"pinned edge overlay", "resource-client": b"pinned client overlay"}
PINS = {name: hashlib.sha256(data).hexdigest() for name, data in TOOLS.items()}
ENV = {"LAB_EDGE_SHA256": PINS["edge"], "LAB_RESOURCE_CLIENT_SHA256": PINS["resource-client"]}


def metadata(build, tool):
    # The disposable queue observer deliberately replaces a module.
    return (f"{tool}: go1.27.5\n\tpath\t{build.TARGETS[tool]}\n"
            "\tdep\tgithub.com/quic-go/quic-go\tv0.67.0\n\t=>\t./lab-copy\t(devel)\n"
            + "".join(f"\tbuild\t{k}={v}\n" for k, v in build.expected(REVISION).items()))


def report(variant=None):
    data = {"status": "collected", "edge_sha256": PINS["edge"], "client_sha256": PINS["resource-client"],
            "environment": {"declared_vm": {"LAB_GO_VERSION": COMPILER, "LAB_REVISION": REVISION}}}
    if variant:
        data["instrument_cost"] = {"variant": variant, "reader": "fixed", "engine": {
            "version": 1, "variant": variant, "stream": variant in ("stream", "both"),
            "tls": variant in ("tls", "both"),
        }}
    return data


@pytest.fixture
def build(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(LAB))
    import queue_build

    tools = tmp_path / "tools"
    tools.mkdir()
    for name, data in TOOLS.items():
        (tools / name).write_bytes(data)
        (tools / name).chmod(0o700)
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(queue_build, "go_version",
                        lambda *a: metadata(queue_build, Path(a[-1]).name) if a else COMPILER)
    return queue_build


@pytest.mark.parametrize("key", ENV)
@pytest.mark.parametrize("value", [None, "", "a" * 63, "A" * 64, "g" * 64, "a" * 64 + "\n"])
def test_pins_are_mandatory_even_if_inventory_matches(build, tmp_path, monkeypatch, key, value):
    if value is None:
        monkeypatch.delenv(key)
    else:
        monkeypatch.setenv(key, value)
    inventory, _ = build.inspect_pair(tmp_path / "tools", REVISION)
    assert {name: entry["sha256"] for name, entry in inventory.items()} == PINS
    with pytest.raises(ValueError, match=key):
        build.required_pins()


@pytest.mark.parametrize("problem", ["version", "duplicate-path", "duplicate-setting"])
def test_pinned_overlay_still_requires_exact_metadata(build, tmp_path, monkeypatch, problem):
    data = metadata(build, "edge")
    if problem == "version":
        data = data.replace("go1.27.5", "devel go1.27.5")
    elif problem == "duplicate-path":
        data += "\tpath\twrong-role\n"
    else:
        data += "\tbuild\tvcs.modified=true extra\n"
    monkeypatch.setattr(build, "go_version", lambda *args: data)
    with pytest.raises(ValueError):
        build.inspect(tmp_path / "tools/edge", REVISION)


@pytest.fixture
def launch(build, tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("POSIX-only isolated runner")
    folder = LAB / "isolated"
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("pinned_launcher", folder / "run.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    (scratch / "source").mkdir()
    for name in ("root.tar", "modloop"):
        (scratch / "source" / name).write_bytes(b"dummy")
    group = scratch / "group"
    group.mkdir()
    (tmp_path / "tools").rename(group / "tools")
    root = group / "trial"
    monkeypatch.setenv("lab_host", "example.test")
    monkeypatch.setenv("certs", str(tmp_path / "absent"))
    link = runner.vm.link_input

    def stage(source, target, **kwargs):
        if source.parent == group / "tools":
            link(source, target)

    monkeypatch.setattr(runner.vm, "link_input", stage)
    monkeypatch.setattr(runner.vm, "prepare", lambda _: None)
    monkeypatch.setattr(runner, "os", SimpleNamespace(getuid=os.getuid, environ=os.environ, umask=lambda _: None))
    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runner, "capture", lambda *a: {"--porcelain": "", "HEAD": REVISION}.get(a[-1], "test"))
    monkeypatch.setattr(runner, "subprocess", SimpleNamespace(run=lambda *a, **kw: None))
    parse = runner.options

    def invoke(boot, variant="both"):
        extra = ["--upload-study", "fixed", "--isolate-client", "--instrument-cost", variant] if variant else []
        monkeypatch.setattr(runner, "options", lambda: parse([str(group), "trial", "private", *extra]))
        monkeypatch.setattr(runner, "boot", boot)
        runner.main()

    return invoke, root


@pytest.mark.parametrize("variant", [None, "control", "tls", "stream", "both"])
def test_matching_staged_overlays_promote_only_after_confirmation(launch, variant):
    invoke, root = launch

    def collect(_, trial, result, timeout, flags):
        assert (result / "queue-build.pending.json").is_file()
        assert not (result / "queue-build.json").exists()
        assert ("--instrument-cost" in flags) == bool(variant)
        assert json.loads((trial / "settings.json").read_text())["env"]["LAB_GO_VERSION"] == COMPILER
        (result / "run.json").write_text(json.dumps(report(variant)))

    invoke(collect, variant)
    assert not (root / "queue-build.pending.json").exists()
    pair = json.loads((root / "queue-build.json").read_text())
    assert {name: entry["sha256"] for name, entry in pair.items()} == PINS


@pytest.mark.parametrize("name", TOOLS)
@pytest.mark.parametrize("when", ["missing", "before", "original", "staged", "guest"])
def test_isolated_rejects_changed_input_even_with_identical_compiler_metadata(launch, monkeypatch, name, when):
    invoke, root = launch
    target = root.parent / "tools" / name
    pin = "LAB_EDGE_SHA256" if name == "edge" else "LAB_RESOURCE_CLIENT_SHA256"
    if when == "missing":
        monkeypatch.delenv(pin)
    if when == "before":
        target.write_bytes(b"different")

    def collect(_, trial, result, *args):
        assert when not in ("before", "missing"), "unexpected boot"
        data = report("both")
        if when == "guest":
            data["edge_sha256" if name == "edge" else "client_sha256"] = "d" * 64
        else:
            # Break one hard link and also try to replace the process environment pin.
            destination = target if when == "original" else trial / "tools" / name
            destination.unlink()
            destination.write_bytes(b"different")
            destination.chmod(0o700)
            monkeypatch.setenv(pin, hashlib.sha256(b"different").hexdigest())
        (result / "run.json").write_text(json.dumps(data))

    with pytest.raises(ValueError):
        invoke(collect)
    assert not (root / "queue-build.json").exists()


@pytest.mark.parametrize("bad", ["compiler", "revision", "reader", "variant", "engine", "status", "pending", "exit",
                                 "duplicate", "missing", "declared", "cohort", "isolation"])
def test_isolated_rejects_unbound_reports_and_keeps_failure_evidence(launch, bad):
    invoke, root = launch

    def collect(_, trial, result, *args):
        data = report("both")
        if bad in ("compiler", "revision"):
            field = "LAB_GO_VERSION" if bad == "compiler" else "LAB_REVISION"
            data["environment"]["declared_vm"][field] = "old"
        elif bad in ("reader", "variant", "engine"):
            data["instrument_cost"][bad] = "wrong"
        elif bad == "pending":
            (result / "queue-build.pending.json").write_text("{}")
        elif bad == "status":
            data["status"] = "incomplete"
        elif bad == "declared":
            data["environment"]["declared_vm"] = None
        elif bad == "cohort":
            data["upload_diagnostic"] = "fixed"
        elif bad == "isolation":
            (result / "isolation.json").write_text("{}")
        elif bad == "missing":
            return
        text = json.dumps(data)
        if bad == "duplicate":
            text = '{"edge_sha256":"wrong",' + text[1:]
        (result / "run.json").write_text(text)
        if bad == "exit":
            raise RuntimeError("collector failed")

    with pytest.raises(RuntimeError if bad == "exit" else ValueError):
        invoke(collect)
    assert (root / "run.json").is_file() == (bad != "missing")
    assert (root / "queue-build.pending.json").is_file()
    assert not (root / "queue-build.json").exists()


def test_failed_boot_still_rechecks_both_paths(build, launch, monkeypatch):
    invoke, root = launch
    checked = []
    verify = build.verify_files

    def record(path, pins):
        checked.append(path)
        verify(path, pins)

    def collect(_, trial, *args):
        checked.clear()
        raise RuntimeError("collector failed")

    monkeypatch.setattr(build, "verify_files", record)
    with pytest.raises(RuntimeError, match="collector failed"):
        invoke(collect)
    assert len(checked) >= 2 and checked[0] == root.parent / "tools" and checked[1] != checked[0]
    assert not (root / "queue-build.json").exists()


@pytest.mark.parametrize("mode", ["success", "missing", "before", "after", "guest", "error", "error-after"])
def test_shell_preflight_and_exit_trap_without_launcher(build, tmp_path, mode):
    shell = shutil.which("sh")
    if not shell or os.name != "posix":
        pytest.skip("POSIX shell required")
    # Use only the checks bracketing collection. The entire lab launch is absent.
    wrapper = (LAB / "run_pressure.sh").read_text()
    checks = wrapper.split('mkdir "$scratch/$name"\n', 1)[1].split("image=app-engine", 1)[0]
    assert "docker" not in checks and "caffeinate" not in checks
    root = tmp_path / "trial"
    root.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    fake_go = bin_dir / "go"
    fake_go.write_text('#!/bin/sh\necho check >> "$scratch/compiler-checks"\ncase "$3" in\n' + "".join(
        f"*/{name}) echo {shlex.quote(metadata(build, name))} ;;\n" for name in TOOLS
    ) + f"*) echo '{COMPILER}' ;;\nesac\n")
    fake_go.chmod(0o700)
    env = dict(ENV, PATH=str(bin_dir), scratch=str(tmp_path), name="trial", revision=REVISION,
               PYTHONDONTWRITEBYTECODE="1")
    if mode == "missing":
        del env["LAB_RESOURCE_CLIENT_SHA256"]
    if mode == "before":
        (tmp_path / "tools/edge").write_bytes(b"changed")
    data = report()
    if mode == "guest":
        data["client_sha256"] = "e" * 64
    body = f"echo '{json.dumps(data)}' > \"$scratch/$name/run.json\"\n"
    if mode in ("after", "error-after"):
        body += 'echo changed > "$scratch/tools/resource-client"\n'
    if mode.startswith("error"):
        body += "exit 7\n"
    result = subprocess.run([shell, "-c", "set -eu\n" + checks + body], cwd=LAB.parents[1], env=env,
                            capture_output=True, text=True, timeout=8)
    assert (result.returncode == 0) == (mode == "success"), result.stderr
    assert (root / "queue-build.json").exists() == (mode == "success")
    assert (root / "run.json").exists() == (mode not in ("missing", "before"))
    if mode.startswith("error"):
        assert result.returncode == 7
    if mode in ("success", "error"):
        assert (tmp_path / "compiler-checks").read_text().splitlines() == ["check"] * 6
    if mode == "error-after":
        assert "differs from the pinned build" in result.stderr
