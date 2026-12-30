"""Offline standalone App Engine packaging for the unprivileged macOS ARM64 lab."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FILES = ("engine.py", "launcher.html", "model-registry.json", "app.schema.json", "app_engine",
         "knowledge", "scripts", "pyproject.toml", "requirements.txt", "uv.lock")
WHEEL = ("app_engine", "engine.py", "knowledge", "README.md", "LICENSE", "pyproject.toml", "app.schema.json",
         "model-registry.json", "launcher.html", "MANIFEST.in")
TARGETS = (("darwin", "arm64"), ("linux", "arm64"), ("linux", "amd64"), ("windows", "amd64"))
EPOCH = "1735689600"
# Normal artifacts have no observer overlays. The source lock is verified in the offline tests.
QUIC = ["dep", "github.com/quic-go/quic-go", "v0.67.0", "h1:Hkbp3hI0oyGE3yAo/+HlqLNnxhoxwdW397waplyrXCQ="]


def require(test):
    if not test:
        raise ValueError("unexpected artifact input")


def sha(path):
    with path.open("rb") as f:
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(f, "sha256").hexdigest()
        return hashlib.sha256(f.read()).hexdigest()


def run(*args, cwd=ROOT, directory=None, flags=None, stdout=subprocess.PIPE, seconds=90):
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    env.update(PYTHONDONTWRITEBYTECODE="1", PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1", GOMAXPROCS="1", GOWORK="off", GOENV="off",
               GOPRIVATE="", GONOPROXY="none", GOPROXY="off", GOVCS="*:off", GOTOOLCHAIN="local",
               CGO_ENABLED="0", UV_OFFLINE="1", UV_NO_CONFIG="1", UV_LINK_MODE="copy",
               UV_PYTHON_DOWNLOADS="never", SOURCE_DATE_EPOCH=EPOCH)
    if directory:
        env["TMPDIR"] = str(directory)
    env.update(flags or {})
    result = subprocess.run(args, cwd=cwd, env=env, timeout=seconds, stdin=subprocess.DEVNULL, stdout=stdout,
                            stderr=subprocess.PIPE, check=True)
    return result.stdout.decode().strip() if stdout == subprocess.PIPE else ""


def identity():
    revision = run("git", "rev-parse", "HEAD")
    require(re.fullmatch("[0-9a-f]{40}", revision) and not run("git", "status", "--porcelain"))
    return revision


def new_folder(folder, source):
    require(not folder.resolve().is_relative_to(source.resolve()))
    folder.mkdir(mode=0o700, exist_ok=False)


def archive(target, revision, paths):
    target.mkdir(mode=0o700)
    with tempfile.TemporaryFile(dir=target.parent) as f:
        run("git", "archive", "--format=tar", revision, "--", *paths, stdout=f)
        require(0 < f.tell() < 64 * 1024**2)
        f.seek(0)
        with tarfile.open(fileobj=f, mode="r:") as bundle:
            require(all(entry.isdir() or entry.isfile() for entry in bundle))
            bundle.extractall(target, filter="data")


def collect(root, paths):
    files = {}
    for rel in paths:
        node = root / rel
        require(node.exists() and not node.is_symlink())
        for path in node.rglob("*") if node.is_dir() else (node,):
            require(not path.is_symlink())
            if path.is_dir():
                continue
            require(path.is_file() and path.suffix != ".pyc")
            files[path.relative_to(root).as_posix()] = sha(path)
    return files


def inventory(src, expected, paths=FILES):
    require(not src.is_symlink() and collect(src, paths) == expected)


def edge_inputs(root, pins):
    inventory(root, {k: v for k, v in pins.items() if k.startswith("scripts/http3-edge/")},
              ("scripts/http3-edge",))


def env_digest(root):
    require(root.is_dir() and not root.is_symlink())
    table = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            require(relative in ("bin/python", "bin/python3", "bin/python3.15")
                    and path.resolve(strict=True) == Path(sys.executable).resolve(strict=True))
        elif path.is_dir():
            continue
        require(path.is_file())
        table[relative] = (path.stat().st_mode, sha(path))
    return hashlib.sha256(json.dumps(table, sort_keys=True).encode()).hexdigest()


def wheel(out, revision, ordinal):
    with tempfile.TemporaryDirectory(dir=out) as temp:
        build = Path(temp)
        archive(build / "source", revision, WHEEL)
        run(sys.executable, "-I", "-B", "-m", "pip", "wheel", "--no-deps", "--no-index", "--no-build-isolation",
            "--no-cache-dir", "--wheel-dir", build, build / "source", cwd=build, directory=build)
        path, = build.glob("app_engine-*-py3-none-any.whl")
        require(path.is_file() and not path.is_symlink())
        result = (path.name, sha(path))
        if ordinal == 1:
            path.rename(out / path.name)
        return result


def installed(env, src, pins, filename):
    python = env / "bin/python"
    run("uv", "sync", "--offline", "--locked", "--no-dev", "--no-install-project", "--python", sys.executable,
        cwd=src, directory=env.parent, flags={"UV_PROJECT_ENVIRONMENT": str(env)})
    run("uv", "pip", "install", "--offline", "--no-deps", "--python", python, filename,
        cwd=src, directory=env.parent)
    run("uv", "pip", "check", "--offline", "--python", python, cwd=src)
    result = json.loads(run(python, "-I", "-B", src / "scripts/transport_install_records.py", cwd=env.parent))
    require(result["distributions"]["app-engine"]["version"] == "0.3.6")
    code = {name: digest for name, digest in pins.items()
            if name.startswith("app_engine/") and not name.startswith("app_engine/multiplayer/test/")}
    require(all(result["installed"].get(name) == digest for name, digest in code.items()))
    for name in ("launcher.html", "model-registry.json", "app.schema.json", "knowledge/tutors.json", "engine.py"):
        require(result["installed"][name] == pins[name])
    require(all(pins.get(k) == v for k, v in result["installed"].items()))
    require((env / "bin/app-engine").is_file())
    return {"distributions": result["distributions"], "installed_files_verified": len(result["installed"]),
            "env_sha256": env_digest(env)}


def build_info(text, rev, system, machine):
    lines = text.splitlines()
    rows = [line.split() for line in lines[1:]]
    require(re.fullmatch("[0-9a-f]{40}", rev) and rows and lines[0].endswith(" go1.27.5")
            and rows[0] == ["path", "app-engine-http3-edge"] and not any(row[:1] == ["=>"] for row in rows))
    require([row for row in rows if row[:2] == QUIC[:2]] == [QUIC])
    expected = {"GOOS": system, "GOARCH": machine, "CGO_ENABLED": "0", "vcs": "git",
                "vcs.revision": rev, "vcs.modified": "false"}
    for key, value in expected.items():
        matches = [row for row in rows if len(row) >= 2 and row[0] == "build" and row[1].partition("=")[0] == key]
        require(matches == [["build", f"{key}={value}"]])


def edges(out, rev):
    directory = ROOT / "scripts/http3-edge"
    require(run("go", "mod", "verify", cwd=directory) == "all modules verified")
    binaries = {}
    for system, machine in TARGETS:
        label = f"{system}-{machine}"
        filename = out / (label + (".exe" if system == "windows" else ""))
        run("go", "build", "-mod=readonly", "-trimpath", "-p", "1", "-o", filename, ".",
            cwd=directory, directory=out, flags={"GOOS": system, "GOARCH": machine}, seconds=240)
        build_info(run("go", "version", "-m", filename), rev, system, machine)
        binaries[label] = {"sha256": sha(filename), "bytes": filename.stat().st_size, "status": "BUILT"}
    return binaries


def libraries(binary):
    report = {}
    for line in run("/usr/bin/otool", "-L", binary).splitlines()[1:]:
        name = line.strip().split(" (", 1)[0]
        if name.startswith(("/usr/lib/", "/System/Library/")):
            continue
        path = Path(name)
        require(path.is_absolute() and path.is_file() and path.resolve().is_relative_to(Path("/opt/homebrew"))
                and re.fullmatch("[a-zA-Z0-9_.+-]{1,100}", path.name))
        report[path.name] = sha(path)
    require(report)
    return report


def stage(out, curl, report):
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0
            and platform.python_version() == "3.15.2")
    rev = report["source"] = identity()
    tools = {d: importlib.metadata.version(d) for d in ("setuptools", "wheel", "pip", "packaging")}
    require(tools["setuptools"] == "84.2.1" and tools["wheel"] == "0.48.0")
    tools["uv"] = run("uv", "--version").split()[1]
    tools["go"] = run("go", "env", "GOVERSION")
    report["tools"] = tools
    require(tools["go"] == "go1.27.5" and re.fullmatch(r"0\.13\.\d+", tools["uv"]))
    new_folder(out, ROOT)
    src = out / "source"
    report["stage"] = "archive"
    archive(src, rev, FILES)
    pins = collect(src, FILES)
    require(len(pins) > 10 and all(sha(ROOT / name) == value for name, value in pins.items()))
    report["pins"] = {k: pins[k] for k in ("requirements.txt", "uv.lock", "pyproject.toml",
                                         "scripts/http3-edge/go.mod", "scripts/http3-edge/go.sum")}
    report["stage"] = "wheel"
    built = wheel(out, rev, 1)
    require(built == wheel(out, rev, 2))
    name, digest = built
    report["wheel"] = {"name": name, "sha256": digest, "epoch": int(EPOCH), "identical_builds": 2}
    report["stage"] = "install"
    report["install"] = installed(out / "env", src, pins, out / name)
    report["stage"] = "binaries"
    edge_inputs(ROOT, pins)
    report["edges"] = edges(out, rev)
    edge_inputs(ROOT, pins)
    report["stage"] = "check"
    require(sha(out / name) == digest and identity() == rev)
    inventory(src, pins)
    report["libraries"] = {"curl": libraries(curl), "nginx": libraries(Path("/opt/homebrew/bin/nginx"))}
    report["nginx_sha256"] = sha(Path("/opt/homebrew/bin/nginx"))
    manifest = {"schema": "app-engine.switch-inputs.v1", "source": rev, "files": pins,
                "edge_sha256": report["edges"]["darwin-arm64"]["sha256"], "curl_sha256": sha(curl)}
    with (out / "manifest.json").open("x") as f:
        json.dump(manifest, f, sort_keys=True, indent=2)
        f.write("\n")
    report.update(manifest_sha256=sha(out / "manifest.json"), curl_sha256=sha(curl),
                  file_count=len(pins), stage="complete", status="PASS")


def measure(out, curl):
    report = {"schema": "app-engine.artifacts.v1", "stage": "preflight", "status": "BLOCKED",
              "platform": [platform.system(), platform.machine()], "python": platform.python_version(),
              "go_default": False, "release": "BLOCKED", "scope": "offline lab packaging"}
    try:
        stage(out, curl, report)
    except Exception as exc:
        report["error"] = type(exc).__name__
        logging.error("Artifact rehearsal stopped at %s (%s)", report["stage"], report["error"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    options = parser.parse_args()
    os.umask(0o077)
    receipt = measure(options.output.absolute(), options.curl.absolute())
    print(json.dumps(receipt, sort_keys=True, indent=2))
    sys.exit(int(receipt["status"] != "PASS"))
