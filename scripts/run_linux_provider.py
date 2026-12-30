"""Repeat one unchanged policy verifier inside a sealed local Linux container.

Only public, pinned tools and version-controlled sources enter the container.
There is no host bind, Docker socket, shared credential, published port or NIC.
"""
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
import time

ROOT = Path(__file__).resolve().parents[1]
EDGE = ROOT / "scripts/http3-edge"
SOURCES = ("scripts", "app_engine", "knowledge", "engine.py", "app.schema.json", "model-registry.json",
           "pyproject.toml", "launcher.html", "requirements.txt")
IMAGES = {
    "debian": "sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff",
    "go": "sha256:70a9a9d1429b04747ba42c11bd9927904f51443a4d3c4bfd0b0e87166c755f54",
    "client": "sha256:8c0ec383696f98e8467fe3e8641eeca8e2a7191d29021618de1c69c9e3f91485",
}
CURL = ("usr/local/bin/curl", "lib/ld-musl-aarch64.so.1", "usr/lib/libnghttp3.so.9",
        "usr/lib/libnghttp2.so.14", "usr/lib/libssl.so.3", "usr/lib/libcrypto.so.3", "usr/lib/libz.so.1")
LOCK = "d5c9ece0dcd53e28cab6af9a5482ccf88bf2a9bc7236e24500d4bd5bc41e972c"
REFERENCE = {
    "policy": "da9c6cd3be9cdba66241bc1ce3524af940f4e4f207995cc97f9a3a0529ed316b",
    "provider": "7a7c6da9ab0afc4d677eac44d6a3ea367c9a1afa3d2a7e8e1406a830b1c038de",
}
SECRET = re.compile(rb"PRIVATE KEY|CLIENT_RANDOM|TRAFFIC_SECRET|authorization:|bearer |/Users/|/tmp/|cookie:", re.I)
ENV = {"CGO_ENABLED": "0", "GOMAXPROCS": "1", "GOWORK": "off", "GOTOOLCHAIN": "local",
       "GONOPROXY": "none", "GOPRIVATE": "", "GOVCS": "*:off",
       "GOPROXY": "off", "GOENV": "off", "GOOS": "linux", "GOARCH": "arm64", "GOFLAGS": ""}


def require(ok):
    if not ok:
        raise ValueError("unverified Linux policy result")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cmd(*args, cwd=ROOT, **kwargs):
    return subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          check=True, timeout=100, **kwargs)


def output(*args, **kwargs):
    return cmd(*args, stdout=subprocess.PIPE, **kwargs).stdout.decode().strip()


def identity():
    require(not output("git", "status", "--porcelain"))
    return output("git", "rev-parse", "HEAD")


def local_docker(endpoint):
    require(re.fullmatch(r"unix:///[^\r\n\x00]+", endpoint))
    return ("docker", "--host", endpoint)


def container(role, cid, entrypoint):
    return ["run", "--pull=never", "--rm", "--cidfile", str(cid), "--platform=linux/arm64",
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=160", "--user=65534:65534", "--memory=2560m", "--cpus=2", "-w", "/",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777,size=2048m", "-i", "--entrypoint", entrypoint,
            IMAGES[role]]


def run_container(docker, work, role, entrypoint, args, *, src=subprocess.DEVNULL, dst=subprocess.PIPE):
    cid = work / (role + ".cid")
    argv = [*docker, *container(role, cid, entrypoint), *args]
    try:
        return subprocess.run(argv, stdin=src, stdout=dst, stderr=subprocess.PIPE, timeout=330, check=False)
    finally:
        # Only remove a leftover identified by our private, exclusive cidfile.
        if cid.is_file():
            value = cid.read_text().strip()
            require(re.fullmatch("[0-9a-f]{64}", value))
            query = (*docker, "ps", "-aq", "--no-trunc", "--filter", f"id={value}")
            if output(*query) == value:
                subprocess.run([*docker, "rm", "-f", value], capture_output=True, timeout=12, check=False)
                require(not output(*query))


def modules(text=None):
    lock = ((EDGE / "go.sum").read_text() if text is None else text).encode()
    require(hashlib.sha256(lock).hexdigest() == LOCK)
    result = {}
    for line in lock.decode().splitlines():
        name, version, checksum = line.split()
        if not version.endswith("/go.mod"):
            result[name] = (version, checksum)
    return result


def add_cache(archive, env):
    cache = Path(output("go", "env", "GOMODCACHE", cwd=EDGE, env=env)).resolve(strict=True)
    for name, (version, checksum) in modules().items():
        rel = Path("cache/download") / name / "@v" / version
        require(Path(str(cache / rel) + ".ziphash").read_text().strip() == checksum)
        for suffix in (".zip", ".ziphash", ".mod", ".info"):
            path = Path(str(cache / rel) + suffix)
            if suffix == ".info" and not path.exists():
                continue
            require(path.is_file() and path.resolve() == path)
            archive.add(path, arcname=f"gomod/{rel}{suffix}", recursive=False)


def stage(docker, file, work, mode, rev):
    env = {**os.environ, **ENV}
    require(len(modules()) == 10)
    require(output("go", "env", "GOVERSION", cwd=EDGE, env=env) == "go1.27.2")
    require(output("go", "mod", "verify", cwd=EDGE, env=env) == "all modules verified")
    cmd("git", "archive", "--format=tar", "--prefix=ae/", rev, "--", *SOURCES, stdout=file)
    hashes = {}
    with tarfile.open(fileobj=file, mode="w", dereference=True) as archive:
        if mode == "provider":
            add_cache(archive, env)
        else:
            for target, package in (("edge", "."), ("h3_probe", "./cmd/policy-client")):
                binary = work / target
                cmd("go", "build", "-mod=readonly", "-trimpath", "-p", "1", "-o", binary, package, cwd=EDGE, env=env)
                meta = output("go", "version", "-m", binary, cwd=EDGE, env=env)
                for field in ("vcs.revision=" + rev, "vcs.modified=false", "GOOS=linux", "GOARCH=arm64"):
                    require(field in meta)
                hashes[target] = digest(binary)
                archive.add(binary, arcname=target, recursive=False)
    file.flush()
    paths = ("usr/local/go",) if mode == "provider" else ("usr/local/go/bin/go", "usr/local/go/VERSION")
    for role, names in (("go", paths), ("client", CURL)):
        if role == "client" and mode != "policy":
            continue
        done = run_container(docker, work, role, "/bin/tar", ["-chf", "-", *names], dst=file)
        require(done.returncode == 0)
    require(0 < file.tell() < 600 * 1024 * 1024 and identity() == rev)
    return hashes


def unique(items):
    data = dict(items)
    require(len(items) == len(data))
    return data


def verify_private(data, rev, hashes):
    versions = data["versions"]
    require(versions["host"] == ["Linux", "aarch64"] and versions["python"] == "3.15.2")
    require(versions["go"] == "1.27.2" and versions["quic_go"] == "0.67.0" and versions["curl"] == "8.23.0")
    for key in ("edge", "h3_probe"):
        require(versions[key] == {"revision": rev, "sha256": hashes[key]})
    current = data["results"]["hybrid_required"]
    for case in ("x25519_h3", "x25519_front"):
        require(current[case]["dispatches"] == 0)
    h3 = current["h3"]
    require(h3["status"] == 200 and h3["http"] == "3" and h3["private"]["mtls"] is True)
    require(h3["private"]["resumed"] is False)
    for side in ("front", "private"):
        require(h3[side]["tls"] == "TLSv1.3" and h3[side]["group"] == "X25519MLKEM768")
    require(set(data["results"]) == {"compatibility", "hybrid_required", "renewed_strict"})


def verify_provider(data):
    require(data["host"] == ["Linux", "aarch64"] and data["go"] == "1.27.2" and data["quic_go"] == "v0.67.0")
    outcome = data["results"]
    require(outcome["idle"]["reconnect"] == 200 and outcome["scope"]["effects"] == 1)
    for version in ("quic_v1", "quic_v2"):
        result = outcome["simulated_early_data"][version]
        require(result["sent_packets"] > 0 and result["processed_packets"] == 0)


def equivalent(actual, prior, field=""):
    """Require the same decisions and counters except measured, bounded quantities."""
    require(type(actual) is type(prior))
    if isinstance(prior, dict):
        require(actual.keys() == prior.keys())
        for key, reference in prior.items():
            equivalent(actual[key], reference, key)
        if "initial_packet_bytes" in prior:
            require(0 < actual["retry_packet_bytes"] <= 3 * actual["initial_packet_bytes"])
    elif field == "cipher":
        require(actual in {"TLS_AES_128_GCM_SHA256", "TLS_AES_256_GCM_SHA384", "TLS_CHACHA20_POLY1305_SHA256"})
    elif field == "elapsed_ms":
        require(29000 <= actual <= 35000)
    elif field == "initial_packet_bytes":
        require(1200 <= actual <= 65536)
    elif field == "retry_packet_bytes":
        require(actual > 0)
    elif field in ("sent_packets", "udp_attempts") and prior > 0:
        require(0 < actual <= 65536)
    elif field == "exit" and prior == 28:
        require(actual in (28, 35))
    else:
        require(actual == prior)


def schema(data, mode):
    path = ROOT / "benchmarks/results/2026-12-30-readiness" / f"{mode}-60731af.json"
    raw = path.read_text().encode()
    require(hashlib.sha256(raw).hexdigest() == REFERENCE[mode])
    reference = json.loads(raw)
    require(reference.keys() == data.keys() and reference["scope"] == data["scope"])
    require(reference["source_sha256"].keys() == data["source_sha256"].keys())
    if mode == "provider":
        require(reference["module_sum"] == data["module_sum"])
    else:
        tools = data["versions"]
        require(tools.keys() == reference["versions"].keys())
        require(isinstance(tools["nginx_tls"], list) and 1 <= len(tools["nginx_tls"]) <= 2)
        for version in (tools["nginx"], tools["uvicorn"], tools["curl_tls"], *tools["nginx_tls"]):
            require(re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", version))
        require(re.fullmatch(r"OpenSSL \d+\.\d+\.\d+ \d{1,2} [A-Za-z]{3} \d{4}", tools["python_tls"]))
    equivalent(data["results"], reference["results"])


def parse(raw, mode, rev, hashes):
    require(len(raw) < 128 * 1024 and not SECRET.search(raw))
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        require(isinstance(data, dict) and data["release"] == "BLOCKED" and data["go_default"] is False)
        expected = "http3-private-policy.v1" if mode == "policy" else "http3-provider-policy.v1"
        require(data["schema"] == expected and not SECRET.search(json.dumps(data).encode()))
        schema(data, mode)
        base = ROOT if mode == "policy" else EDGE
        for name, sha in data["source_sha256"].items():
            path = (base / name).resolve(strict=True)
            require(path.is_relative_to(ROOT) and digest(path) == sha)
        if mode == "policy":
            verify_private(data, rev, hashes)
        else:
            verify_provider(data)
        return data
    except (TypeError, KeyError, ValueError, OSError, RecursionError, AttributeError):
        raise ValueError("invalid Linux evidence") from None


def exercise(mode, report):
    report["stage"] = "preflight"
    rev = report["source"] = identity()
    require(platform.system() == "Darwin" and platform.machine() == "arm64" and os.getuid() != 0)
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    docker = local_docker(output("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"))
    info = output(*docker, "info", "--format", "{{.OSType}} {{.Architecture}} {{.ServerVersion}}")
    require(re.fullmatch(r"linux aarch64 [0-9.]+", info))
    report["daemon"] = info
    for image in IMAGES.values():
        require(output(*docker, "image", "inspect", "--format", "{{.Id}} {{.Architecture}}", image)
                == image + " arm64")
    report["images"] = IMAGES
    with tempfile.TemporaryDirectory(prefix="provider-linux-") as folder:
        root = Path(folder)
        with tempfile.TemporaryFile(dir=root) as tar:
            report["stage"] = "tools"
            hashes = report["binaries"] = stage(docker, tar, root, mode, rev)
            tar.seek(0)
            report["stage"] = "container"
            done = run_container(docker, root, "debian", "/bin/bash",
                                 ["-euc", "cd /tmp && tar --ignore-zeros --no-same-owner -xf - && "
                                  "cd ae && exec /bin/bash scripts/http3-edge/linux-provider.sh \"$1\"",
                                  "provider", mode], src=tar)
            report["exit"] = done.returncode
            for line in done.stderr.splitlines():
                if re.fullmatch(rb"AE_STEP (environment|locks|modules|provider|policy)", line):
                    report["stage"] = line.split()[1].decode()
            require(done.returncode == 0 and report["stage"] == mode)
            report["stage"] = "receipt"
            report["evidence"] = parse(done.stdout, mode, rev, hashes)
    require(rev == identity())
    report["stage"] = "complete"
    report["status"] = "PASS"


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["provider", "policy"])
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    result = {"mode": args.mode, "go_default": False, "release": "BLOCKED", "status": "BLOCKED",
              "scope": "linux-arm64-offline-container", "schema": "app-engine.linux-policy.v1"}
    start = time.monotonic()
    try:
        exercise(args.mode, result)
    except (KeyboardInterrupt, OSError, subprocess.SubprocessError, TypeError, ValueError) as error:
        result["error"] = type(error).__name__
    result["seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(result["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
