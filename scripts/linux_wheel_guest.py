"""Guest half of the offline ARM64 wheel check. Never stage the application source."""
from __future__ import annotations

import base64
import csv
import hashlib
import importlib.metadata as metadata
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import platform
import signal
import ssl
import subprocess
import sys
from types import SimpleNamespace

IMAGE = Path("/opt/hybrid-python")
SITE = Path("lib/python3.15/site-packages")
PIP_VERSION = "26.2.2"
COMMANDS = {"cffi": "cffi-gen-src", "idna": "idna", "fastapi": "fastapi", "httpx": "httpx", "uvicorn": "uvicorn"}
SCRIPTS = Path(__file__).resolve().parent
MODES = ("console_default", "module_default", "console_strict", "module_strict")
WHEEL = "app_engine-0.3.6-py3-none-any.whl"
ARM_CLIENT = {"platform": ["Linux", "aarch64"], "ngtcp2": "1.22.1", "nghttp3": "1.13.1"}


def require(ok):
    if not ok:
        raise ValueError("invalid Linux wheel evidence")


def digest(table):
    return hashlib.sha256(json.dumps(table, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def dependency_path(name, row):
    path = PurePosixPath(row)
    require(path.parts and str(path) == row and not path.is_absolute() and "\\" not in row)
    if ".." in path.parts:
        require(name in COMMANDS and row == "../../../bin/" + COMMANDS[name])
        return Path("bin") / COMMANDS[name]
    return SITE / path


def dependencies(image, target, required):
    """Mirror only the locked runtime, preserving hashes and omitting generated caches."""
    counts, records, omitted = {}, {}, 0
    for info in sorted((image / SITE).glob("*.dist-info")):
        require(info.is_dir() and info.resolve() == info)
        dist = metadata.Distribution.at(info)
        name = dist.metadata["Name"].lower().replace("_", "-")
        if name not in required:
            continue
        require(name not in counts and dist.version == required[name])
        record = info / "RECORD"
        require(record.is_file() and record.resolve() == record)
        raw = record.read_bytes()
        records[name] = hashlib.sha256(raw).hexdigest()
        dest = target / record.relative_to(image)
        rows, seen, count = [], set(), 0
        for row, stamp, size in csv.reader(io.StringIO(raw.decode()), strict=True):
            relative = dependency_path(name, row)
            require(relative not in seen)
            seen.add(relative)
            source, output = image / relative, target / relative
            if relative.suffix == ".pyc":
                require(relative.parent.name == "__pycache__" and not stamp and not size)
                omitted += 1
                continue
            rows.append((row, stamp, size))
            if source == record:
                require(not stamp and not size)
                continue
            require(source.is_file() and source.resolve() == source)
            data = source.read_bytes()
            value = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            require(stamp == "sha256=" + value and size == str(len(data)))
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("xb") as copied:
                copied.write(data)
            output.chmod(0o700 if source.stat().st_mode & 0o111 else 0o600)
            count += 1
        require(record.relative_to(image) in seen and count > 0)
        with dest.open("x", newline="") as out:
            csv.writer(out).writerows(rows)
        counts[name] = count
    require(counts.keys() == required.keys())
    return {"counts": counts, "omitted_bytecode": omitted, "image_records_sha256": digest(records)}


def command(*args):
    return subprocess.run(list(args), check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=45).stdout


def pip(root, *args):
    return command(sys.executable, "-I", "-B", "-m", "pip", "--python", root / "env/bin/python",
                   "--isolated", "--no-input", "--disable-pip-version-check", "--no-cache-dir", *args)


def install(root, wheel):
    command(sys.executable, "-I", "-B", "-m", "venv", "--without-pip", "--copies", root / "env")
    pip(root, "install", "--no-index", "--no-deps", "--no-compile", "--only-binary=:all:", wheel)


def verify_inventory(data, expected, counts):
    dist = data["distributions"]
    require(data["installed"] == expected["files"] and dist.keys() == expected["versions"].keys())
    require(set(counts) == set(dist) - {"app-engine"})
    for name, row in dist.items():
        require(row["version"] == expected["versions"][name] and row["hashed_files"] > 0)
        if name != "app-engine":
            require(row["hashed_files"] == counts[name])


def environment_digest(prefix):
    files = {}
    for path in prefix.rglob("*"):
        rel = path.relative_to(prefix).as_posix()
        if path.is_symlink():
            # Linux venv creates this directory alias even with --copies.
            require(rel == "lib64" and path.readlink() == Path("lib"))
            files[rel] = "lib"
        elif not path.is_dir():
            require(path.is_file())
            with path.open("rb") as src:
                files[rel] = [path.stat().st_mode, hashlib.file_digest(src, "sha256").hexdigest()]
    return digest(files)


ORIGINS = """
import importlib.util, runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
if not sys.flags.isolated or not sys.dont_write_bytecode or Path(sys.prefix) != root:
    raise RuntimeError
for name in ("app_engine", "engine", "fastapi", "uvicorn", "httpx", "cryptography", "pydantic_core"):
    if not Path(importlib.util.find_spec(name).origin).resolve(strict=True).is_relative_to(root):
        raise RuntimeError
runpy.run_path(sys.argv[2], run_name="__main__")
"""


def inventory(root, expected, copied):
    prefix = root / "env"
    python = prefix / "bin/python"
    console = prefix / "bin/app-engine"
    require(console.is_file() and os.access(console, os.X_OK)
            and console.read_bytes().splitlines()[0] == b"#!" + bytes(python))
    pip(root, "check")
    raw = command(python, "-I", "-B", "-c", ORIGINS, prefix, SCRIPTS / "transport_install_records.py")
    data = json.loads(raw)
    verify_inventory(data, expected, copied["counts"])
    return {"env_sha256": environment_digest(prefix), "installed_sha256": digest(data["installed"]),
            "files": len(data["installed"]), "distributions": data["distributions"],
            "image_records_sha256": copied["image_records_sha256"], "omitted_bytecode": copied["omitted_bytecode"]}


def arm_client(version):
    # The host binds the ARM64 loader, libraries, curl and exact wrapper bytes.
    # Confirm both protocol libraries at runtime as well.
    first = version.splitlines()[0].split()
    for key in ("ngtcp2", "nghttp3"):
        require([item for item in first if item.startswith((key + "/").encode())]
                == [(key + "/" + ARM_CLIENT[key]).encode()])
    return ARM_CLIENT


def target(emulated_amd64):
    return "linux-amd64" if emulated_amd64 else "linux-arm64"


def launch(options, installed, result, *, emulated_amd64=False):
    modes = result["modes"] = {}
    for mode in MODES:
        result["stage"] = mode
        modes[mode] = {"stage": "startup"}
        installed.exercise_edge(options, mode, modes[mode], options.root / target(emulated_amd64))


def exercise(result):
    emulated = sys.argv[1:] == ["--emulated-amd64"]
    require(emulated or not sys.argv[1:])
    require(sys.platform == "linux" and platform.machine() == ("x86_64" if emulated else "aarch64")
            and os.getuid() == 65534
            and sys.flags.isolated and Path(sys.prefix) == IMAGE and sys.version_info[:3] == (3, 15, 2)
            and metadata.version("pip") == PIP_VERSION
            and ssl.OPENSSL_VERSION_INFO == (3, 5, 0, 10, 0) and Path("/.dockerenv").is_file()
            and SCRIPTS == Path("/tmp/support/scripts") and Path.cwd() == Path("/tmp/work")
            and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"})
    sys.path.insert(0, str(SCRIPTS))
    import verify_installed_transport as installed

    signal.signal(signal.SIGTERM, installed.drain.managed.terminate_benchmark)
    root = Path("/tmp/install")
    expected = json.loads((root / "expected.json").read_text())
    require(expected.get("emulated_amd64", False) is emulated)
    wheel = root / WHEEL
    edge, curl = root / target(emulated), Path("/tmp/wrapper")
    require(installed.stage.sha(wheel) == expected["wheel_sha256"]
            and installed.stage.sha(edge) == expected["edge_sha256"])
    version = command(curl, "-q", "--version")
    require(version.startswith(b"curl 8.23.0 ") and b"HTTP3" in version and b"HTTP2" in version)
    if emulated:
        result["client"] = arm_client(version)
    result["stage"] = "install"
    install(root, wheel)
    result["stage"] = "dependencies"
    required = {name: value for name, value in expected["versions"].items() if name != "app-engine"}
    copied = dependencies(IMAGE, root / "env", required)
    result["stage"] = "inventory"
    before = inventory(root, expected, copied)
    launch(SimpleNamespace(root=root, curl=curl), installed, result, emulated_amd64=emulated)
    result["stage"] = "postflight"
    require(before == inventory(root, expected, copied))
    result.update(install=before, python=platform.python_version(), pip=metadata.version("pip"),
                  openssl=ssl.OPENSSL_VERSION_INFO, curl="8.23.0", platform=["Linux", platform.machine()],
                  wheel_sha256=expected["wheel_sha256"], edge_sha256=expected["edge_sha256"],
                  status="PASS", stage="complete")


def main():
    result = {"stage": "preflight"}
    try:
        exercise(result)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        logging.error("Wheel check stopped at %s (%s)", result["stage"], type(error).__name__)
        result = {"status": "FAIL", "stage": result["stage"], "error": type(error).__name__}
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
