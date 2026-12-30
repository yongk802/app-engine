"""Compare one fresh, isolated Linux ARM64 VZ switch with the pinned offline container control."""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

import run as vm
import run_linux_switch as switch
import switch_guest as wire
from run_linux_provider import require, unique

linux = switch.linux
SHA = re.compile("[0-9a-f]{64}")
MAX_CONSOLE = 262144


def load_control(path, pin, proof, proof_pin):
    """Pin the original container bytes, including its successful, independently checked receipt."""
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < 65536)
    raw = path.read_bytes()
    require(switch.sha(raw) == pin)
    data = json.loads(raw, object_pairs_hook=unique)
    require(set(data) == {"schema", "scope", "stage", "go_default", "release", "status", "exit", "runner", "source",
                          "proof_sha256", "tools", "markers", "evidence", "images", "elapsed_s", "stdout_sha256",
                          "daemon", "disposition"})
    require(re.fullmatch(r"linux aarch64 [0-9.]+", data["daemon"])
            and type(data["elapsed_s"]) in (int, float) and 0 < data["elapsed_s"] < math.inf)
    require(data["schema"] == "app-engine.linux-switch.v1" and data["scope"] == "linux-arm64-offline-container"
            and data["status"] == "PASS" and data["stage"] == "complete" and data["release"] == "BLOCKED"
            and data["go_default"] is False and data["images"] == switch.IMAGES and data["markers"] == switch.STAGES
            and type(data["exit"]) is int and data["exit"] == 0 and data["disposition"] == {"stage": "complete"}
            and re.fullmatch("[0-9a-f]{40}", data["runner"]) and data["proof_sha256"] == proof_pin
            and data["source"] == proof["source"] and type(proof["file_count"]) is int and proof["file_count"] > 0)
    tools = data["tools"]
    require(set(tools) == {*linux.CURL, "wrapper", "manifest.json", "edge", "run-switch.sh", "payload"}
            and all(SHA.fullmatch(value) for value in tools.values())
            and tools["edge"] == proof["edges"]["linux-arm64"]["sha256"]
            and tools["wrapper"] == switch.sha(switch.WRAPPER) and tools["run-switch.sh"] == switch.sha(switch.SCRIPT.read_bytes()))
    evidence = data["evidence"]
    require(switch.sha((json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode()) == data["stdout_sha256"])
    nginx = evidence["inputs"]["nginx_sha256"]
    require(SHA.fullmatch(nginx))
    switch.records.require_match(evidence, {
        "os": "linux", "arch": "aarch64", "python": "3.15.2", "source": proof["source"], "files_checked": proof["file_count"],
        "openssl": [3, 5, 0, 10, 0], "curl": "8.23.0", "nginx": "1.26.3", "nginx_sha256": nginx,
        "manifest_sha256": tools["manifest.json"], "edge_sha256": tools["edge"], "curl_sha256": tools["wrapper"],
    })
    return {"runner": data["runner"], "source": proof["source"], "file_count": proof["file_count"],
            "tools": tools, "nginx": nginx}


def failed(lines):
    require(len(lines) == 2 and lines[-1] == b"AE_GUEST_EXIT 1")
    stop = vm._one(lines, b"AE_GUEST_FAILURE ")
    require(set(stop) == {"phase", "disposition", "capture_over_limit", "captured_stdout_sha256",
                          "captured_stderr_sha256"} and type(stop["capture_over_limit"]) is bool)
    phase, point = stop["phase"], stop["disposition"]
    require(phase in wire.PHASES and isinstance(point, dict))
    stage = point.get("stage")
    # Apply the same fixed vocabulary even to an untrusted boot transcript.
    replay = {"stage": stage, "modes": {stage: point}}
    require(point == switch.disposition(json.dumps(replay).encode()))
    require(SHA.fullmatch(stop["captured_stdout_sha256"]) and SHA.fullmatch(stop["captured_stderr_sha256"]))
    return {"status": "FAIL" if phase in ("exercise", "timeout", "receipt") else "BLOCKED", "stage": phase,
            "disposition": point, "capture_over_limit": stop["capture_over_limit"],
            "captured_stdout_sha256": stop["captured_stdout_sha256"],
            "captured_stderr_sha256": stop["captured_stderr_sha256"]}


def decode(rows, pins):
    require(2 <= len(rows) <= 1 + (wire.MAX_OUT + wire.MAX_ERR + wire.CHUNK - 1) // wire.CHUNK)
    head = rows[0].split()
    require(len(head) == 6 and head[:2] == [b"AE_GUEST_SWITCH", b"0"] and head[2].isdigit())
    size = int(head[2])
    require(0 < size <= wire.MAX_OUT)
    data = bytearray()
    for row in rows[1:]:
        prefix = f"AE_GUEST_BYTES {len(data)} ".encode()
        require(row.startswith(prefix) and len(row) < 2048)
        data.extend(base64.b64decode(row[len(prefix):], validate=True))
    require(size < len(data) <= size + wire.MAX_ERR)
    valid, result = wire.success(bytes(data[:size]), bytes(data[size:]), 0, pins)
    require(valid == rows)
    return result


def parse(console, pins):
    report = {"status": "BLOCKED", "stage": "boot"}
    try:
        require(0 < len(console) <= MAX_CONSOLE)
        lines = [line for line in console.splitlines() if line.startswith(b"AE_")]
        for name in vm.BOOT:
            require(lines and lines.pop(0) == f"AE_GUEST_STAGE {name}".encode())
            report["stage"] = name
        require(len(lines) >= 2 and lines[0].startswith(b"AE_GUEST_META ") and lines[1] == b"AE_GUEST_STAGE switch")
        meta = vm._facts(vm._one(lines, b"AE_GUEST_META "))
        require(meta["python"] == "3.15.2" and not meta["network_devices"] and not meta["shares"]
                and meta["landlock"] >= 4 and all(meta[k] for k in ("bpf", "seccomp", "cgroup", "locked")))
        report.update(environment=meta, stage="switch", status="FAIL")
        require(len(lines) >= 4)
        if lines[2].startswith(b"AE_GUEST_FAILURE "):
            return {**report, **failed(lines[2:])}
        require(lines[-1] == b"AE_GUEST_EXIT 0")
        verified = decode(lines[2:-1], pins)
        return {**report, **verified, "status": "PASS", "stage": "complete", "guest_exit": 0,
                "uid": 65534, "no_new_privileges": True, "private_tmpfs": True}
    except (AttributeError, TypeError, ValueError, KeyError, RecursionError):
        return report


def boot(private, binary, pins):
    start = time.monotonic()
    with tempfile.TemporaryFile(dir=private) as console:
        try:
            result = subprocess.run(
                [binary, private, private / "root.tar", private / "stage.tar", "switch"],
                env={"PATH": "/usr/bin:/bin", "HOME": str(private), "TMPDIR": str(private)},
                stdout=console, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=210,
            )
            status = result.returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
        elapsed = time.monotonic() - start
        console.seek(0)
        report = parse(console.read(MAX_CONSOLE + 1), pins)
    if status != 0 or not 0 < elapsed <= 210:
        report.update(status="FAIL", stage="shutdown")
    return {**report, "host_exit": status, "boot_elapsed_s": round(elapsed, 3)}


def stage(options, scratch, private, pins):
    # Only the fixed offline client image supplies files. No verifier runs in Docker here.
    docker = linux.local_docker(linux.output("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"))
    switch.check_image(docker, "client")
    proof = switch.load_proof(options.proof, options.sha256)
    with tempfile.TemporaryFile(dir=private) as payload:
        hashes = switch.stage(docker, private, payload, proof, options.root)
        require(hashes == pins["tools"])
        return vm.stage(scratch, private, "switch", switch=(payload, pins))


def exercise(options, report):
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and sys.version_info[:2] == (3, 15)
            and os.getuid() != 0 and not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    scratch = options.scratch.resolve(strict=True)
    require(scratch.is_dir() and not scratch.is_relative_to(vm.PROJECT) and not scratch.stat().st_mode & 0o077
            and scratch.stat().st_uid == os.getuid() and not any(scratch.glob("input-*")))
    head = linux.identity()
    require(re.fullmatch("[0-9a-f]{40}", head))
    report.update(runner=head, stage="package")
    proof = switch.load_proof(options.proof, options.sha256)
    report.update(source=proof["source"], proof_sha256=options.sha256, stage="control")
    pins = load_control(options.control, options.control_sha256, proof, options.sha256)
    require(not linux.output("git", "merge-base", "--is-ancestor", pins["runner"], "HEAD"))
    report.update(control_sha256=options.control_sha256, control_runner=pins["runner"], tools=pins["tools"],
                  control_images=switch.IMAGES, stage="staging")
    with tempfile.TemporaryDirectory(prefix="verified-switch-", dir=scratch) as folder:
        private = Path(folder)
        inputs = report["inputs"] = stage(options, scratch, private, pins)
        report["stage"] = "launcher"
        launcher = vm.compile_guest(private, quiet=True)
        inputs["launcher"] = vm.digest(launcher)
        require(head == linux.identity())
        report["stage"] = "boot"
        result = boot(private, launcher, pins)
        report["stage"] = "cleanup"
    require(head == linux.identity() and not private.exists())
    report.update(result, cpus=4, ram_gib=6, disks="two read-only", network_devices=0, directory_shares=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    for key in ("root", "proof", "control"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--control-sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, linux.interrupted)
    start = time.monotonic()
    report = {"schema": "app-engine.guest-switch.v1", "role": "switch", "scope": "linux-arm64-offline-vz",
              "release": "BLOCKED", "go_default": False, "status": "BLOCKED", "stage": "preflight"}
    try:
        exercise(args, report)
    except (AttributeError, KeyboardInterrupt, KeyError, OSError, RecursionError, subprocess.SubprocessError,
            tarfile.TarError, TypeError, ValueError) as error:
        report["status"] = "FAIL" if report["stage"] in ("boot", "cleanup") else "BLOCKED"
        report["error"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "unverified"
    report["elapsed_s"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
