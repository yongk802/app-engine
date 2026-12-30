"""Rehearse the packaged standalone switch inside a private, offline Linux ARM64 container."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import signal
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

import run_linux_provider as linux
import stage_http3_artifacts as package
import transport_switch_records as records
from run_linux_provider import require, unique

WRAPPER = (b'#!/bin/sh\nexec /tmp/lib/ld-musl-aarch64.so.1 --library-path /tmp/usr/lib:/tmp/lib '
           b'/tmp/usr/local/bin/curl "$@"\n')
SCRIPT = linux.EDGE / "linux-switch.sh"
IMAGES = {k: linux.IMAGES[k] for k in ("debian", "client")}
STAGES = ["guard", "locks", "inputs", "exercise", "finished"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_proof(proof, pin):
    require(proof.is_file() and not proof.is_symlink() and 0 < proof.stat().st_size < 1024**2)
    raw = proof.read_bytes()
    require(sha(raw) == pin)
    data = json.loads(raw, object_pairs_hook=unique)
    binary = data["edges"]["linux-arm64"]
    require(data["schema"] == "app-engine.artifacts.v1" and data["stage"] == "complete" and
            data["status"] == "PASS" and data["release"] == "BLOCKED" and data["go_default"] is False
            and binary["status"] == "BUILT" and re.fullmatch("[0-9a-f]{40}", data["source"])
            and re.fullmatch("[0-9a-f]{64}", data["manifest_sha256"])
            and re.fullmatch("[0-9a-f]{64}", binary["sha256"]) and 0 < binary["bytes"] < 64 * 1024**2)
    return data


def tools(file):
    require(0 < file.seek(0, 2) < 64 * 1024**2)
    file.seek(0)
    contents = {}
    with tarfile.open(fileobj=file, mode="r:") as stream:
        for member in stream:
            require(member.name in linux.CURL and member.name not in contents and member.isfile()
                    and 0 < member.size <= 32 * 1024**2)
            contents[member.name] = stream.extractfile(member).read()
    require(set(contents) == set(linux.CURL))
    return contents


def add(archive, name, raw, executable=False):
    path = PurePosixPath(name)
    require(not path.is_absolute() and path.parts and ".." not in path.parts and str(path) == name
            and "\\" not in name and all(re.fullmatch(r"[A-Za-z0-9_.+@-]+", part) for part in path.parts))
    info = tarfile.TarInfo(name)
    info.size, info.mode = len(raw), (0o700 if executable else 0o600)
    archive.addfile(info, io.BytesIO(raw))


def disposition(raw):
    """Classify fixed stops without echoing unverified values."""
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        stage = data["stage"]
        if stage not in (*records.switch.MODES, "preflight", "fixture", "integrity", "complete"):
            return {}
        result = {"stage": stage}
        point = data.get("modes", {}).get(stage, {}).get("checkpoint")
        if point in ("startup", "clients", "applications", "drain", "release", "cached_fallback", "complete"):
            result["checkpoint"] = point
        return result
    except (TypeError, AttributeError, KeyError, ValueError, RecursionError):
        return {}


def check_image(docker, role):
    ref = IMAGES[role]
    require(linux.output(*docker, "image", "inspect", "--format", "{{.Id}} {{.Architecture}}", ref)
            == ref + " arm64")


def linux_inputs(work, proof, binary, manifest):
    rev = proof["source"]
    require(not linux.output("git", "merge-base", "--is-ancestor", rev, "HEAD"))
    require(binary.is_file() and not binary.is_symlink()
            and binary.stat().st_size == proof["edges"]["linux-arm64"]["bytes"])
    edge = binary.read_bytes()
    require(sha(edge) == proof["edges"]["linux-arm64"]["sha256"])
    target = work / "checked-edge"
    target.write_bytes(edge)
    package.build_info(package.run("go", "version", "-m", target), rev, "linux", "arm64")
    require(manifest.is_file() and not manifest.is_symlink() and manifest.stat().st_size < 1024**2)
    raw = manifest.read_bytes()
    require(sha(raw) == proof["manifest_sha256"])
    pins = json.loads(raw, object_pairs_hook=unique)
    package.archive(work / "ae", rev, package.FILES)
    files = package.collect(work / "ae", package.FILES)
    require(pins == {"schema": "app-engine.switch-inputs.v1", "source": rev, "files": files,
                     "edge_sha256": proof["edges"]["darwin-arm64"]["sha256"], "curl_sha256": proof["curl_sha256"]}
            and len(files) == proof["file_count"])
    for name in ("scripts/verify_transport_switch.py", "scripts/verify_transport_drain.py"):
        require(files[name] == package.sha(linux.ROOT / name))
    pins.update(edge_sha256=sha(edge), curl_sha256=sha(WRAPPER))
    return edge, pins


def stage(docker, work, tar, proof, root):
    edge, pins = linux_inputs(work, proof, root / "linux-arm64", root / "manifest.json")
    with tempfile.TemporaryFile(dir=work) as payload:
        done = linux.run_container(docker, work, "client", "/bin/tar", ["-chf", "-", *linux.CURL], dst=payload)
        require(done.returncode == 0)
        inputs = tools(payload)
    inputs.update({"edge": edge, "wrapper": WRAPPER, "run-switch.sh": SCRIPT.read_bytes(),
                   "manifest.json": (json.dumps(pins, sort_keys=True, indent=2) + "\n").encode()})
    digests = {name: sha(data) for name, data in sorted(inputs.items())}
    checks = "".join(f"{value}  {name}\n" for name, value in digests.items())
    with tarfile.open(fileobj=tar, mode="w") as archive:
        add(archive, "tools.sha256", checks.encode())
        for name, data in sorted(inputs.items()):
            add(archive, name, data, name not in ("manifest.json", "run-switch.sh"))
        for name, digest in sorted(pins["files"].items()):
            path = work / "ae" / name
            data = path.read_bytes()
            require(sha(data) == digest)
            add(archive, "ae/" + name, data, bool(path.stat().st_mode & 0o111))
    require(0 < tar.tell() < 160 * 1024**2)
    tar.flush()
    tar.seek(0)
    digests["payload"] = hashlib.file_digest(tar, "sha256").hexdigest()
    tar.seek(0)
    return digests


def markers(stderr):
    lines = [b"AE_SWITCH " + stage.encode() + b"\n" for stage in STAGES]
    match = re.fullmatch(b"".join(lines[:3]) + rb"AE_NGINX ([0-9a-f]{64})\n" + b"".join(lines[3:]), stderr)
    require(match)
    return match[1]


def accepted(stdout, stderr, proof, digests, report):
    steps = re.findall(rb"^AE_SWITCH (guard|locks|inputs|exercise|finished)$", stderr, re.MULTILINE)
    report["markers"] = [m.decode() for m in steps[:len(STAGES)]]
    report["stdout_sha256"] = sha(stdout)
    if linux.SECRET.search(stderr) or linux.SECRET.search(stdout):
        report["status"] = "FAIL"
        raise ValueError("unsafe process output")
    require(0 < len(stdout) <= 16384)
    report["disposition"] = disposition(stdout)
    value = json.loads(stdout, object_pairs_hook=unique)
    if isinstance(value, dict) and value.get("status") == "FAIL":
        report["status"] = "FAIL"
    require(len(stderr) < 1024 and
            report["markers"] == STAGES and len(steps) == len(STAGES) and report["exit"] == 0)
    nginx = markers(stderr)
    inputs = {'os': "linux", 'arch': "aarch64", 'python': "3.15.2", 'source': proof["source"],
                  'openssl': [3, 5, 0, 10, 0], 'files_checked': proof["file_count"], 'curl': "8.23.0", 'nginx': "1.26.3",
                  'manifest_sha256': digests["manifest.json"], 'edge_sha256': digests["edge"],
                  'curl_sha256': digests["wrapper"], 'nginx_sha256': nginx.decode()}
    records.require_match(value, inputs)
    return value


def exercise(options, report):
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0
            and not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    rev = report["runner"] = linux.identity()
    docker = linux.local_docker(linux.output("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"))
    info = linux.output(*docker, "info", "--format", "{{.OSType}} {{.Architecture}} {{.ServerVersion}}")
    require(re.fullmatch(r"linux aarch64 [0-9.]+", info))
    for role in IMAGES:
        check_image(docker, role)
    report.update(images=IMAGES, daemon=info)
    report["stage"] = "package"
    proof = load_proof(options.proof, options.sha256)
    report.update(source=proof["source"], proof_sha256=options.sha256)
    with tempfile.TemporaryDirectory(prefix="linux-switch-") as folder:
        work = Path(folder)
        with tempfile.TemporaryFile(dir=work) as tar:
            report["stage"] = "tools"
            hashes = report["tools"] = stage(docker, work, tar, proof, options.root)
            require(rev == linux.identity())
            report["stage"] = "container"
            command = ("umask 077; cd /tmp && tar --no-same-owner -xf - && "
                       "exec /bin/bash /tmp/run-switch.sh container")
            done = linux.run_container(docker, work, "debian", "/bin/bash", ["-euc", command], src=tar)
            report["exit"] = done.returncode
            report["stage"] = "receipt"
            report["evidence"] = accepted(done.stdout, done.stderr, proof, hashes, report)
    require(rev == linux.identity())
    report.update(status="PASS", stage="complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, linux.interrupted)
    report = {'schema': "app-engine.linux-switch.v1", 'status': "BLOCKED", 'release': "BLOCKED",
                  'scope': "linux-arm64-offline-container", 'stage': "preflight", 'go_default': False}
    start = time.monotonic()
    try:
        exercise(options, report)
    except (AttributeError, KeyboardInterrupt, KeyError, OSError, RecursionError, subprocess.SubprocessError,
            tarfile.TarError, TypeError, ValueError) as error:
        if report.get("disposition", {}).get("stage") in records.switch.MODES:
            report["status"] = "FAIL"
        report["error"] = type(error).__name__
    report["elapsed_s"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
