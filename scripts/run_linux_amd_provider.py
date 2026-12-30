"""Run the frozen provider-only Debian fixture under local AMD64 emulation."""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
from pathlib import Path
import platform
import re
import secrets
import signal
import subprocess
import tarfile
import tempfile
import time

import run_linux_provider as linux
from run_linux_provider import require, unique
from run_linux_switch import add, sha
import stage_http3_artifacts as package

SOURCE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
IMAGE = "sha256:f9ea2310ab4e9833de37ca2b421ef8313764b45a5d3c4dbf5718c6ae7efb6c15"
REFERENCE = "23b9d42c0b0e9bf05cfe8af3e0a936b82f05531bc4e38b9cec12d1b038892e79"
FIXTURE = "scripts/verify_http3_deployment_tls.py"
STEPS = ("guard", "inputs", "locks", "verify", "diagnostics", "finished")


def nginx_syntax(raw):
    """Only nginx -t writes to the verifier's stderr on a successful run."""
    rows = raw.splitlines(keepends=True)
    if len(rows) != 6:
        return False
    for i, mode in enumerate((b"conventional", b"compatibility", b"hybrid-required")):
        match = re.fullmatch(rb"nginx: the configuration file (/tmp/scratch/deployment-" + mode
                             + rb"-[a-z0-9_]{8}/nginx\.conf) syntax is ok\n", rows[2 * i])
        if not match or rows[2 * i + 1] != b"nginx: configuration file " + match[1] + b" test is successful\n":
            return False
    return True


# The unmodified verifier uses 443 and Debian nginx's compiled-in temporary
# directories. No capabilities, privileged-port changes or host files are needed.
BOOT = r"""
set -euo pipefail
umask 077
exec 3>&2 2>/dev/null
printf 'AE_AMD guard\n' >&3
[[ -f /.dockerenv && $(uname -m) == x86_64 && $(id -u) == 65534 && $(id -g) == 65534 ]]
[[ $(ls /sys/class/net) == lo && ,$(findmnt -no OPTIONS /), == *,ro,* ]]
[[ $(awk '/^CapEff:/ {print $2}' /proc/self/status) == 0000000000000000 ]]
[[ $(awk '/^NoNewPrivs:/ {print $2}' /proc/self/status) == 1 ]]
floor=$(cat /proc/sys/net/ipv4/ip_unprivileged_port_start)
[[ $floor =~ ^[0-9]+$ && $floor -le 443 ]]
for dir in /tmp /var/lib/nginx /var/log/nginx; do
    [[ $(findmnt -no FSTYPE "$dir") == tmpfs && -w "$dir" ]]
done
printf 'AE_AMD inputs\n' >&3
cd /tmp
mkdir owner scratch
export HOME=/tmp/owner TMPDIR=/tmp/scratch LC_ALL=C PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/deployment-python/bin:/usr/sbin:/usr/bin:/sbin:/bin GOMAXPROCS=1
unset SSLKEYLOGFILE PYTHONPATH PYTHONOPTIMIZE
tar --no-same-owner -xf -
readonly sums="$1"
verify_inputs() {
    printf '%s  checks.sha256\n' "$sums" | sha256sum -c - >/dev/null
    sha256sum -c checks.sha256 >/dev/null
}
verify_inputs
printf 'AE_AMD locks\n' >&3
cd ae
cmp -s requirements.txt /lab/requirements.txt
for py in /opt/deployment-python/bin/python /opt/hybrid-python/bin/python; do
    "$py" -I -B - <<'PY'
from importlib.metadata import version
from pathlib import Path
from pip._vendor.packaging.requirements import Requirement
import ssl
import sys
assert not sys.flags.optimize and ssl.OPENSSL_VERSION.startswith("OpenSSL 3.5.10 ")
assert sys.version_info[:3] == ((3, 13, 5) if "deployment" in sys.prefix else (3, 15, 2))
for line in Path("requirements.txt").read_text().splitlines():
    if line and not line.startswith(("#", " ", "\t")):
        req = Requirement(line.removesuffix("\\").strip())
        if not req.marker or req.marker.evaluate():
            assert str(req.specifier) == "==" + version(req.name)
PY
done
printf 'AE_AMD verify\n' >&3
/opt/deployment-python/bin/python -B scripts/verify_http3_deployment_tls.py \
    --providers-only --edge /tmp/edge > /tmp/provider.json 2>/tmp/provider.err 3>&-
cd /tmp
printf 'AE_AMD diagnostics\n' >&3
/opt/deployment-python/bin/python -I -B - <<'PY'
import re
""" + inspect.getsource(nginx_syntax) + r"""
with open("provider.err", "rb") as log:
    if not nginx_syntax(log.read(4097)):
        raise SystemExit(1)
PY
verify_inputs
[[ $(stat -c %s provider.json) -le 65536 ]]
printf 'AE_AMD finished\n' >&3
cat provider.json
"""


def pinned(path, digest, limit=1024**2):
    require(not path.is_symlink() and path.is_file())
    size = path.stat().st_size
    require(0 < size <= limit)
    with path.open("rb") as source:
        raw = source.read(size + 1)
    require(len(raw) == size and sha(raw) == digest)
    return raw


def load_proof(path, digest):
    data = json.loads(pinned(path, digest), object_pairs_hook=unique)
    edge = data["edges"]["linux-amd64"]
    require(data["schema"] == "app-engine.artifacts.v1" and data["stage"] == "complete"
            and data["status"] == "PASS" and data["release"] == "BLOCKED" and data["go_default"] is False
            and data["source"] == SOURCE and data["tools"]["go"] == "go1.27.5" and edge["status"] == "BUILT"
            and type(edge["bytes"]) is int and 64 <= edge["bytes"] <= 64 * 1024**2
            and all(re.fullmatch("[0-9a-f]{64}", value) for value in (
                data["manifest_sha256"], data["curl_sha256"], data["edges"]["darwin-arm64"]["sha256"], edge["sha256"])))
    return data


def linux_inputs(root, proof, work):
    """Bind the packaged x86-64 ELF to its original source archive and receipt."""
    require(root.is_dir() and not root.is_symlink())
    require(not package.run("git", "merge-base", "--is-ancestor", SOURCE, "HEAD"))
    binary = proof["edges"]["linux-amd64"]
    edge = pinned(root / "linux-amd64", binary["sha256"], binary["bytes"])
    require(len(edge) == binary["bytes"] and edge.startswith(b"\x7fELF\x02\x01\x01") and edge[18:20] == b"\x3e\x00")
    checked = work / "checked-edge"
    checked.write_bytes(edge)
    package.build_info(package.run("go", "version", "-m", checked), SOURCE, "linux", "amd64")
    manifest = pinned(root / "manifest.json", proof["manifest_sha256"])
    pins = json.loads(manifest, object_pairs_hook=unique)
    # The original switch manifest names the Darwin tools. Check it intact,
    # then bind the Linux binary independently to the same packaging proof.
    package.archive(work / "ae", SOURCE, package.FILES)
    files = package.collect(work / "ae", package.FILES)
    require(pins == {"schema": "app-engine.switch-inputs.v1", "source": SOURCE, "files": files,
                     "edge_sha256": proof["edges"]["darwin-arm64"]["sha256"], "curl_sha256": proof["curl_sha256"]}
            and len(files) == proof["file_count"] and FIXTURE in files)
    return edge, manifest, files


def stage(root, proof, work, stream):
    edge, manifest, files = linux_inputs(root, proof, work)
    inputs = {"edge": sha(edge), "manifest.json": sha(manifest), **{"ae/" + k: v for k, v in files.items()}}
    checks = "".join(f"{value}  {key}\n" for key, value in sorted(inputs.items())).encode()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        add(archive, "checks.sha256", checks)
        add(archive, "manifest.json", manifest)
        add(archive, "edge", edge, True)
        for name, digest in sorted(files.items()):
            path = work / "ae" / name
            add(archive, "ae/" + name, pinned(path, digest, 64 * 1024**2), bool(path.stat().st_mode & 0o111))
    require(0 < stream.tell() <= 140 * 1024**2)
    stream.flush()
    stream.seek(0)
    payload = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return {"edge_sha256": sha(edge), "manifest_sha256": sha(manifest), "files_checked": len(files),
            "fixture_sha256": files[FIXTURE], "checks_sha256": sha(checks), "payload_sha256": payload}


def daemon(work):
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    endpoint = package.run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    docker = linux.local_docker(endpoint)
    require(Path(endpoint.removeprefix("unix://")).is_socket())
    # Isolate the CLI from saved proxy settings and credential helpers.
    config = work / "empty-config"
    config.mkdir(mode=0o700)
    docker += ("--config", str(config))
    info = package.run(*docker, "info", "--format", "{{.OSType}} {{.Architecture}} {{.ServerVersion}}")
    require(re.fullmatch(r"linux aarch64 [0-9.]+", info))
    fields = '{{.Id}} {{.Os}} {{.Architecture}} {{if index .Config "Volumes"}}1{{else}}0{{end}}'
    require(package.run(*docker, "image", "inspect", "--format", fields, IMAGE) == IMAGE + " linux amd64 0")
    return docker, info


def container_prefix(cid, label):
    return ["run", "--rm", "--cidfile", str(cid), "--label", label, "--platform=linux/amd64", "--pull=never",
            "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL", "--init", "--log-driver=none",
            "--security-opt=no-new-privileges", "--ulimit=core=0:0", "--pids-limit=160", "--cpus=2", "--memory=1536m",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777,size=512m"]


def container(cid, label, checks):
    return [*container_prefix(cid, label),
            "--tmpfs", "/var/lib/nginx:rw,noexec,nosuid,nodev,mode=1777,size=16m",
            "--tmpfs", "/var/log/nginx:rw,noexec,nosuid,nodev,mode=1777,size=16m",
            "--add-host=play.deployment.test:127.0.0.1", "--add-host=mcp.deployment.test:127.0.0.1",
            "-i", "--entrypoint", "/bin/bash", IMAGE, "-euc", BOOT, "provider", checks]


def run_container(docker, work, stream, checks, report):
    return run_owned(docker, work, stream, checks, report, role="provider", command=container, timeout=480)


def run_owned(docker, work, stream, checks, report, *, role, command, timeout):
    """Preserve the private label, matching CID and bounded teardown across both roles."""
    require((role, timeout) in (("provider", 480), ("wheel", 330)))
    cid = work / (role + ".cid")
    label = "app-engine.amd-" + role + "=" + secrets.token_hex(16)
    query = (*docker, "ps", "-aq", "--no-trunc", "--filter", "label=" + label)
    require(not package.run(*query, seconds=12))
    report["teardown"] = "unverified"
    try:
        done = subprocess.run([*docker, *command(cid, label, checks)], stdin=stream, capture_output=True,
                              env={"HOME": str(work), "PATH": os.environ["PATH"]}, timeout=timeout, check=False)
    finally:
        for delay in (0, 0.1, 0.4):
            time.sleep(delay)
            remaining = package.run(*query, seconds=12)
            if not remaining:
                report["teardown"] = "absent"
                break
        else:
            require(re.fullmatch("[a-f0-9]{64}", remaining) and cid.is_file() and not cid.is_symlink()
                    and cid.read_text().strip() == remaining)
            package.run(*docker, "rm", "-f", remaining, seconds=15)
            require(not package.run(*query, seconds=12))
            report["teardown"] = "forced"
    require(report["teardown"] == "absent")
    return done


def accepted(done, edge_digest, report):
    markers = [b"AE_AMD " + step.encode() + b"\n" for step in STEPS]
    for i, step in enumerate(STEPS):
        if done.stderr.startswith(b"".join(markers[:i + 1])):
            report["stage"] = step
    if report.get("stage") in ("verify", "diagnostics", "finished") or linux.SECRET.search(done.stderr):
        report["status"] = "FAIL"
    require(done.returncode == 0 and done.stderr == b"".join(markers)
            and 0 < len(done.stdout) <= 65536 and not linux.SECRET.search(done.stdout))
    actual = json.loads(done.stdout, object_pairs_hook=unique)
    old = pinned(linux.ROOT / "benchmarks/results/2026-12-25-http3-deployment-tls.json", REFERENCE)
    expected = json.loads(old, object_pairs_hook=unique)["debian"]["amd64"]
    require(expected.pop("verifier_image") == IMAGE and expected.pop("execution") == "amd64 container under emulation")
    expected["edge_sha256"] = edge_digest
    expected["browser_certificate"] = {"served_certificates": 1,
                                       "trust": "fresh lab root installed only in disposable browser profiles"}
    # The readiness loop can reach nginx before the engine, or only once ready.
    before, now = expected["lanes"], actual["lanes"]
    early = "TLSv1.3 TLS_AES_256_GCM_SHA384 0x11ec HTTP/1.1 502"
    if early not in now["conventional"]["nginx_tls"]["browser"]:
        before["conventional"]["nginx_tls"]["browser"].remove(early)
    # Both rejection signals are accepted by the unchanged private MCP probe.
    if now["hybrid-required"]["private_mcp"]["X25519"]["failure"] == "handshake_failure_alert":
        before["hybrid-required"]["private_mcp"]["X25519"]["failure"] = "handshake_failure_alert"
    require(json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True))
    del actual["browser_certificate"]  # No browser trust store was exercised.
    return actual


def exercise(options, report):
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0)
    runner = report["runner"] = package.identity()
    report["stage"] = "package"
    proof = load_proof(options.proof, options.sha256)
    report.update(proof_sha256=options.sha256, source=SOURCE)
    with tempfile.TemporaryDirectory(prefix="amd-provider-") as folder:
        work = Path(folder)
        with tempfile.TemporaryFile(dir=work) as stream:
            inputs = report["inputs"] = stage(options.root, proof, work, stream)
            report["stage"] = "daemon"
            docker, report["daemon"] = daemon(work)
            require(package.identity() == runner)
            report["stage"] = "container"
            result = run_container(docker, work, stream, inputs["checks_sha256"], report)
            report["exit"] = result.returncode
            report["evidence"] = accepted(result, inputs["edge_sha256"], report)
    require(package.identity() == runner)
    report.update(status="PASS", stage="complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, linux.interrupted)
    report = {"schema": "app-engine.amd-provider.v1", "scope": "linux-amd64-emulated-providers-only",
              "release": "BLOCKED", "go_default": False, "native_credit": False, "browser_credit": False,
              "h3_application_credit": False, "image": IMAGE, "stage": "preflight", "status": "BLOCKED"}
    start = time.monotonic()
    try:
        exercise(options, report)
    except (AttributeError, KeyboardInterrupt, KeyError, OSError, RecursionError, subprocess.SubprocessError,
            tarfile.TarError, TypeError, ValueError) as error:
        report["error"] = type(error).__name__
    report["seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
