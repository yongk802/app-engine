"""Check the staged universal wheel in a disposable, networkless Linux ARM64 container."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import tarfile
import tempfile

from http3_private_observer import CIPHERS
import linux_wheel_guest as guest
from run_linux_amd_provider import pinned
import run_linux_provider as linux
from run_linux_provider import require, unique
import run_linux_switch as switch
from run_linux_switch import sha
import stage_http3_artifacts as package

SOURCE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
FIXTURE = "f33137cc4292cc4aa0e226d30efb58692174812f0bfd2283fe3c1f7f40777d0b"
ASSETS = {"engine.py", "launcher.html", "model-registry.json", "app.schema.json", "knowledge/tutors.json"}
HELPERS = (
    "benchmark_managed_transport.py", "benchmark_transport.py", "http3_mcp_lab.py", "http3_mcp_wire.py",
    "http3_private_fixture.py", "http3_private_observer.py", "stage_http3_artifacts.py", "transport_benchmark_tls.py",
    "transport_install_records.py", "verify_http3_deployment_tls.py", "verify_http3_lab.py",
    "verify_http3_private_policy.py", "verify_http3_tls_parity.py", "verify_transport_diagnostics.py",
    "verify_transport_drain.py",
)
STEPS = ("guard", "inputs", "exercise", "finished")
BOOT = r"""
set -euo pipefail
umask 077
exec 3>&2 2>/dev/null
printf 'AE_WHEEL guard\n' >&3
[[ -f /.dockerenv && $(uname -m) == aarch64 && $(id -u) == 65534 && $(id -g) == 65534 ]]
[[ $(ls /sys/class/net) == lo && ,$(findmnt -no OPTIONS /), == *,ro,* && $(findmnt -no FSTYPE /tmp) == tmpfs ]]
[[ $(awk '/^CapEff:/ {print $2}' /proc/self/status) == 0000000000000000 ]]
[[ $(awk '/^NoNewPrivs:/ {print $2}' /proc/self/status) == 1 ]]
printf 'AE_WHEEL inputs\n' >&3
cd /tmp
mkdir work scratch owner
export HOME=/tmp/owner TMPDIR=/tmp/scratch LC_ALL=C PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/hybrid-python/bin:/usr/sbin:/usr/bin:/sbin:/bin GOMAXPROCS=1
export PIP_NO_INDEX=1 PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1
unset SSLKEYLOGFILE PYTHONPATH PYTHONOPTIMIZE
tar --no-same-owner -xf -
readonly sums="$1"
verify_inputs() {
    printf '%s  checks.sha256\n' "$sums" | sha256sum -c - >/dev/null
    sha256sum -c checks.sha256 >/dev/null
}
verify_inputs
cmp -s requirements.txt /lab/requirements.txt
printf 'AE_WHEEL exercise\n' >&3
cd work
rc=0
/opt/hybrid-python/bin/python -I -B /tmp/support/scripts/linux_wheel_guest.py \
    > /tmp/result.json 2>/tmp/diagnostics 3>&- || rc=$?
cd /tmp
verify_inputs
[[ $(stat -c %s result.json) -le 32768 && ( $rc -ne 0 || ! -s diagnostics ) ]]
printf 'AE_WHEEL finished\n' >&3
cat result.json
exit "$rc"
"""


def load_proof(path, digest):
    proof = switch.load_proof(path, digest)
    wheel, install = proof["wheel"], proof["install"]
    require(proof["source"] == SOURCE and proof["tools"]["go"] == "go1.27.5"
            and wheel["name"] == guest.WHEEL and wheel["identical_builds"] == 2
            and re.fullmatch("[a-f0-9]{64}", wheel["sha256"])
            and install["installed_files_verified"] == 107 and len(install["distributions"]) == 21
            and install["distributions"]["app-engine"]["version"] == "0.3.6")
    for name, fields in install["distributions"].items():
        require(re.fullmatch("[a-z0-9.-]{1,64}", name) and re.fullmatch("[a-zA-Z0-9.+-]{1,64}", fields["version"]))
    return proof


def removed(docker, work, role):
    cid = work / (role + ".cid")
    require(cid.is_file() and not cid.is_symlink())
    value = cid.read_text().strip()
    require(re.fullmatch("[0-9a-f]{64}", value))
    require(not package.run(*docker, "ps", "-aq", "--no-trunc", "--filter", "id=" + value, seconds=12))


def client(docker, work):
    with tempfile.TemporaryFile(dir=work) as stream:
        done = linux.run_container(docker, work, "client", "/bin/tar", ["-chf", "-", *linux.CURL], dst=stream)
        removed(docker, work, "client")
        require(done.returncode == 0 and not done.stderr)
        return switch.tools(stream)


def stage(docker, work, stream, proof, root):
    require(root.is_dir() and not root.is_symlink())
    wheel = pinned(root / guest.WHEEL, proof["wheel"]["sha256"], 32 * 1024**2)
    edge, pins = switch.linux_inputs(work, proof, root / "linux-arm64", root / "manifest.json")
    files = pins["files"]
    application = {key: value for key, value in files.items() if key in ASSETS or
                   (key.startswith("app_engine/") and not key.startswith("app_engine/multiplayer/test/"))}
    require(ASSETS <= application.keys() and len(application) == proof["install"]["installed_files_verified"])
    versions = {k: v["version"] for k, v in proof["install"]["distributions"].items()}
    expected = {"files": application, "versions": versions, "edge_sha256": sha(edge), "wheel_sha256": sha(wheel)}
    # Only test helpers enter the container. No engine.py, package source or
    # launcher assets can provide a fallback for a broken wheel.
    inputs = {"install/linux-arm64": edge, "install/" + guest.WHEEL: wheel, "wrapper": switch.WRAPPER,
              "requirements.txt": pinned(linux.ROOT / "requirements.txt", proof["pins"]["requirements.txt"]),
              "install/expected.json": json.dumps(expected, sort_keys=True).encode()}
    for name in HELPERS:
        rel = "scripts/" + name
        inputs["support/" + rel] = pinned(linux.ROOT / rel, files[rel])
    for name in ("linux_wheel_guest.py", "verify_installed_transport.py"):
        inputs["support/scripts/" + name] = (linux.ROOT / "scripts" / name).read_bytes()
    inputs.update(client(docker, work))
    digests = {k: sha(v) for k, v in sorted(inputs.items())}
    checks = "".join(f"{value}  {name}\n" for name, value in digests.items()).encode()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        switch.add(archive, "checks.sha256", checks)
        for name, data in sorted(inputs.items()):
            switch.add(archive, name, data, name in (*linux.CURL, "wrapper", "install/linux-arm64"))
    require(0 < stream.tell() < 160 * 1024**2)
    stream.flush()
    stream.seek(0)
    payload = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return {"payload": payload, "contents": digests, "checks_sha256": sha(checks),
            "installed_sha256": guest.digest(application)}


def modes(actual):
    # Reuse only the exact assertion shape and fixed fixture bytes. All Linux
    # observations, ciphers and timings come from the independent invocation.
    path = linux.ROOT / "benchmarks/results/2026-12-30-readiness/installed-e9502dd.json"
    expected = json.loads(pinned(path, FIXTURE), object_pairs_hook=unique)["modes"]
    for key, record in expected.items():
        item = actual[key]
        stop, cleanup = item["exit_ns"], item["cleanup_ns"]
        require(type(stop) is type(cleanup) is int and 0 < stop <= 5_000_000_000 and stop <= cleanup <= 10_000_000_000)
        record.update(exit_ns=stop, cleanup_ns=cleanup)
        if key.endswith("_strict"):
            for protocol, response in record["responses"].items():
                cipher = item["responses"][protocol]["handshake"]["cipher"]
                require(cipher in CIPHERS)
                response["handshake"]["cipher"] = cipher
    return expected


def accepted(done, proof, tools, report):
    markers = b""
    for name in STEPS:
        markers += f"AE_WHEEL {name}\n".encode()
        if done.stderr.startswith(markers):
            report["stage"] = name
    if report.get("stage") in ("exercise", "finished") or linux.SECRET.search(done.stderr):
        report["status"] = "FAIL"
    require(done.stderr == markers and 0 < len(done.stdout) <= 32768 and not linux.SECRET.search(done.stdout))
    data = json.loads(done.stdout, object_pairs_hook=unique)
    if data.get("stage") in ("preflight", "install", "dependencies", "inventory", *guest.MODES, "postflight"):
        report["stage"] = data["stage"]
    require(done.returncode == 0)
    install = data["install"]
    distributions = {}
    for name, spec in proof["install"]["distributions"].items():
        count = install["distributions"][name]["hashed_files"]
        require(type(count) is int and 0 < count < 4096)
        distributions[name] = {"hashed_files": count, "version": spec["version"]}
    omitted = install["omitted_bytecode"]
    require(type(omitted) is int and 0 <= omitted < 4096 and re.fullmatch(r"\d{1,3}\.\d{1,3}(\.\d{1,3})?", data["pip"]))
    for key in ("env_sha256", "image_records_sha256"):
        require(re.fullmatch("[a-f0-9]{64}", install[key]))
    expected = {"stage": "complete", "status": "PASS", "platform": ["Linux", "aarch64"], "python": "3.15.2",
                "pip": data["pip"], "openssl": [3, 5, 0, 10, 0], "curl": "8.23.0", "modes": modes(data["modes"]),
                "edge_sha256": proof["edges"]["linux-arm64"]["sha256"], "wheel_sha256": proof["wheel"]["sha256"],
                "install": {"files": proof["install"]["installed_files_verified"], "distributions": distributions,
                            "installed_sha256": tools["installed_sha256"], "omitted_bytecode": omitted,
                            "env_sha256": install["env_sha256"], "image_records_sha256": install["image_records_sha256"]}}
    require(json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True))
    return data


def daemon(work):
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    endpoint = package.run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    docker = linux.local_docker(endpoint)
    require(Path(endpoint.removeprefix("unix://")).is_socket())
    config = work / "empty-config"
    config.mkdir(mode=0o700)
    docker += ("--config", str(config))
    info = package.run(*docker, "info", "--format", "{{.OSType}} {{.Architecture}} {{.ServerVersion}}")
    require(re.fullmatch(r"linux aarch64 [0-9.]+", info))
    fields = '{{.Id}} {{.Os}} {{.Architecture}} {{if index .Config "Volumes"}}1{{else}}0{{end}}'
    for image in switch.IMAGES.values():
        require(package.run(*docker, "image", "inspect", "--format", fields, image) == image + " linux arm64 0")
    return docker, info


def exercise(options, report):
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0)
    rev = report["runner"] = package.identity()
    proof = load_proof(options.proof, options.sha256)
    report.update(source=SOURCE, proof_sha256=options.sha256, stage="daemon")
    with tempfile.TemporaryDirectory(prefix="linux-wheel-") as folder:
        work = Path(folder)
        docker, report["daemon"] = daemon(work)
        report["stage"] = "tools"
        with tempfile.TemporaryFile(dir=work) as stream:
            tools = report["tools"] = stage(docker, work, stream, proof, options.root)
            require(package.identity() == rev)
            report["stage"] = "container"
            done = linux.run_container(docker, work, "debian", "/bin/bash",
                                       ["-euc", BOOT, "wheel", tools["checks_sha256"]], src=stream)
            removed(docker, work, "debian")
            report.update(exit=done.returncode, teardown="absent")
            report["evidence"] = accepted(done, proof, tools, report)
    require(package.identity() == rev)
    report.update(status="PASS", stage="complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, linux.interrupted)
    report = {"schema": "app-engine.linux-wheel.v1", "status": "BLOCKED", "release": "BLOCKED",
              "scope": "linux-arm64-offline-container-wheel", "go_default": False,
              "images": switch.IMAGES, "stage": "preflight"}
    try:
        exercise(options, report)
    except (AttributeError, KeyboardInterrupt, KeyError, OSError, RecursionError, subprocess.SubprocessError,
            tarfile.TarError, TypeError, ValueError) as error:
        report["error"] = type(error).__name__
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
