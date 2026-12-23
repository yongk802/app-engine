"""Run sequential, isolated HTTP/3 candidate, control, and diagnostic cohorts."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from benchmark_http3_proxy import NATIVE_ARMS, PINNED_ENGINE
from run_http3_proxy_control import HARNESS, SCRIPTS

ENTRY = "/opt/http3-proxy-lab/benchmark_http3_proxy.py"
PYTHON = "/opt/benchmark-venv/bin/python"
CANDIDATES = SCRIPTS / "http3-candidates"
STAGES = {
    "go_h3": ("go", "app-engine-go-h3-candidate:local", "/app-engine-go-h3", "app-engine-go-h3"),
    "rust_h3": ("rust", "app-engine-h3-rust-candidate:local", "/usr/local/bin/app-engine-h3-rust-lab",
                "app-engine-h3-rust-lab"),
}
ARMS = ("uvicorn_h1", "nginx_h1", "caddy_h2", "caddy_h3", *NATIVE_ARMS)
PROFILES = ("fallback", "smoke", "clean", "primary", "upload-isolated", "cleanup-diagnostic", "managed", "handshake")
LOOPBACK_ARMS = {"uvicorn_h1", "python_h3"}
H3_ARMS = {"caddy_h3", *NATIVE_ARMS}
CLIENT_VARIANTS = ("packaged", "stock", "incremental", "go-uds")
LIBRARY_VARIANTS = {"stock", "incremental"}


def checked(*argv: str, timeout: int = 900) -> str:
    return subprocess.check_output(argv, text=True, timeout=timeout).strip()


def extract_image_files(image: str, files: list[tuple[str, Path]]) -> None:
    holder = checked("docker", "create", "--network", "none", "--entrypoint", "/not-started", image)
    try:
        for source, destination in files:
            subprocess.run(["docker", "cp", f"{holder}:{source}", str(destination)], check=True)
    finally:
        subprocess.run(["docker", "rm", holder], stdout=subprocess.DEVNULL, check=True)


def build(context: Path, arms: list[str], variants: list[str]) -> tuple[str, dict]:
    incumbent = context / "incumbent"
    incumbent.mkdir()
    harness = context / "harness"
    harness.mkdir()
    archive = subprocess.check_output(["git", "archive", PINNED_ENGINE], cwd=SCRIPTS.parent)
    subprocess.run(["tar", "-xf", "-", "-C", str(incumbent)], input=archive, check=True)
    (incumbent / "benchmark-revision").write_text(PINNED_ENGINE + "\n")
    for name in HARNESS:
        shutil.copyfile(SCRIPTS / f"{name}.py", harness / f"{name}.py")
    python_candidate = CANDIDATES / "python"
    shutil.copyfile(python_candidate / "hypercorn_candidate.py", harness / "hypercorn_candidate.py")
    shutil.copyfile(python_candidate / "requirements.txt", context / "python-candidate-requirements.txt")
    base = (SCRIPTS / "http3-proxy-lab" / "Dockerfile").read_text()
    dockerfile = base.replace("\nFROM alpine\n", "\nFROM alpine AS controls\n") + """
FROM build AS python_candidate
COPY python-candidate-requirements.txt /build/python-candidate-requirements.txt
RUN python3 -m pip --python /opt/benchmark-venv/bin/python install --no-deps \
    --only-binary=:all: --require-hashes -r /build/python-candidate-requirements.txt \
    && python3 -m pip --python /opt/benchmark-venv/bin/python check

FROM controls
COPY --from=python_candidate /opt/benchmark-venv /opt/benchmark-venv
"""
    providers = {}
    for arm in arms:
        if arm not in STAGES:
            continue
        directory, tag, binary, installed_name = STAGES[arm]
        candidate_image = checked("docker", "build", "-q", "-t", tag, str(CANDIDATES / directory))
        copy = context / installed_name
        extract_image_files(candidate_image, [(binary, copy)])
        providers[arm] = {"image": candidate_image, "binary_sha256": hashlib.sha256(copy.read_bytes()).hexdigest()}
        dockerfile += f"COPY --chmod=0755 {installed_name} /usr/local/bin/{installed_name}\n"
    client_builds = {}
    libraries = LIBRARY_VARIANTS.intersection(variants)
    if libraries:
        scheduler_image = checked("docker", "build", "-q", "-t", "app-engine-nghttp3-scheduler:local",
                                  str(CANDIDATES / "nghttp3-scheduler"))
        for variant in sorted(libraries):
            name = f"nghttp3-{variant}"
            extract_image_files(scheduler_image, [(f"/{name}", context / name)])
            client_builds[variant] = {"image": scheduler_image,
                                      "scheduler_proof": (context / name / "scheduler-proof.txt").read_text()}
            dockerfile += f"COPY {name}/lib/ /opt/{name}/lib/\n"
    if "go-uds" in variants:
        binary = "go-h3-alt-client"
        alternate_image = checked("docker", "build", "-q", "-t", "app-engine-go-h3-alt-client:local",
                                  str(CANDIDATES / "alt-client"))
        extract_image_files(alternate_image, [(f"/{binary}", context / binary)])
        client_builds["go-uds"] = {
            "image": alternate_image, "binary_sha256": hashlib.sha256((context / binary).read_bytes()).hexdigest(),
        }
        dockerfile += f"COPY --chmod=0755 {binary} /usr/local/bin/{binary}\n"
    (context / "Dockerfile").write_text(dockerfile)
    image = checked("docker", "build", "-q", str(context))
    provenance = {
        "archive_sha256": hashlib.sha256(archive).hexdigest(), "engine_commit": PINNED_ENGINE,
        "trial_image": image, "candidate_binaries": providers, "client_builds": client_builds,
        "host_platform": platform.platform(),
        "host_machine": platform.machine(), "runtime": json.loads(checked(
            "docker", "info", "--format",
            ('{"kernel":{{json .KernelVersion}},"arch":{{json .Architecture}},'
             '"cpus":{{json .NCPU}},"memory_bytes":{{json .MemTotal}}}'),
        )),
    }
    return image, provenance


def workload_args(arm: str, phase: str) -> list[str]:
    samples = "16" if phase == "smoke" else "120"
    return [PYTHON, ENTRY, "client", phase, arm, "--samples", samples, "--repetitions", "1"]


def network_trial(
    context: Path, image: str, arm: str, phase: str, seed: int, loss_percent: float,
    trace_short_path: bool, variant: str,
) -> tuple[list, dict]:
    profile = {
        "fallback": "udp-blocked", "smoke": "clean", "managed": "clean", "handshake": "clean",
        "upload-isolated": "primary", "cleanup-diagnostic": "primary",
    }.get(phase, phase)
    manifest = {
        "schema_version": 1, "server": [PYTHON, ENTRY, "server", "--arm", arm],
        "client": workload_args(arm, phase), "startup_delay_ms": 1000,
    }
    if trace_short_path:
        manifest["client"].append("--trace-short-path")
    if variant in LIBRARY_VARIANTS:
        manifest["client"][:0] = ["env", f"LD_LIBRARY_PATH=/opt/nghttp3-{variant}/lib:/opt/h3curl/lib"]
    elif variant == "go-uds":
        manifest["client"].extend(["--h3-client", "go-uds"])
    path = context / "workload.json"
    path.write_text(json.dumps(manifest))
    argv = [
        sys.executable, str(SCRIPTS / "transport_network_lab.py"), "--image", image, "--profile", profile,
        "--seed", str(seed), "--probe-packets", "1200", "--timeout", "300", "--workload", str(path),
    ]
    if profile == "primary":
        argv.extend(["--loss-percent", str(loss_percent)])
    return argv, manifest


def loopback_trial(image: str, arm: str, phase: str, cidfile: Path) -> tuple[list, dict]:
    manifest = {"server": [PYTHON, ENTRY, "server", "--arm", arm], "client": workload_args(arm, phase),
                "network": "Docker --network none", "published_ports": 0}
    shell = (
        '"$1" "$2" server --arm "$5" & server=$!\n'
        'trap \'kill -TERM "$server"; wait "$server" || true\' EXIT\n'
        'ip -j address show > /tmp/loopback-addresses.json\n'
        '"$@"'
    )
    argv = [
        "docker", "run", "--rm", "--pull=never", "--network", "none", "--read-only", "--user", "65534:65534",
        "--cidfile", str(cidfile),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:size=16m",
        "--env", "AE_LAB_SERVER_IP=127.0.0.1", "--env", "AE_LAB_CLIENT_IP=127.0.0.1",
        "--entrypoint", "/bin/sh", image, "-ec", shell, "trial", *manifest["client"],
    ]
    return argv, manifest


def run(
    output: Path, context: Path, image: str, provenance: dict, arm: str, phase: str, seed: int,
    loss_percent: float, trace_short_path: bool, variant: str,
) -> bool:
    cidfile = context / f"{phase}-{arm}-{seed}.cid"
    argv, manifest = (loopback_trial(image, arm, phase, cidfile) if arm in LOOPBACK_ARMS
                      else network_trial(context, image, arm, phase, seed, loss_percent, trace_short_path, variant))
    try:
        process = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=420)
    except subprocess.TimeoutExpired as error:
        receipt = {"return_code": None, "error": type(error).__name__}
        if cidfile.is_file() and re.fullmatch(r"[0-9a-f]{64}", container := cidfile.read_text().strip()):
            subprocess.run(["docker", "stop", "--time", "2", container], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    else:
        receipt = {"return_code": process.returncode, "stderr": process.stderr}
        try:
            receipt["loopback" if arm in LOOPBACK_ARMS else "lab"] = json.loads(process.stdout)
        except json.JSONDecodeError:
            receipt["stdout"] = process.stdout
    receipt.update(provenance=provenance, manifest=manifest, arm=arm, phase=phase, seed=seed,
                   client_variant=variant)
    suffix = "" if variant == "packaged" else f"-{variant}"
    with gzip.open(output / f"{phase}-{arm}-{seed}{suffix}.json.gz", "xt", encoding="utf-8") as stream:
        json.dump(receipt, stream, separators=(",", ":"))
        stream.write("\n")
    print(f"{phase} {arm} {seed} {variant} {receipt['return_code']}", flush=True)
    return receipt["return_code"] == 0


def eligible(arm: str, phase: str) -> bool:
    if phase == "fallback":
        return arm in {"caddy_h3", "go_h3"}
    if phase == "upload-isolated":
        return arm in {"caddy_h3", "go_h3", "rust_h3"}
    if phase == "cleanup-diagnostic":
        return arm == "go_h3"
    if phase == "handshake":
        return arm == "caddy_h3" or arm in NATIVE_ARMS
    return arm not in LOOPBACK_ARMS or phase in {"clean", "smoke", "managed"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    parser.add_argument("--phases", nargs="+", choices=PROFILES, default=["fallback", "clean", "primary", "upload-isolated"])
    parser.add_argument("--seeds", nargs="+", type=int, default=[20261222, 20261223])
    parser.add_argument("--client-variants", nargs="+", choices=CLIENT_VARIANTS, default=["packaged"])
    parser.add_argument("--trace-short-path", action="store_true")
    parser.add_argument("--primary-loss-percent", type=float, default=1.0)
    args = parser.parse_args()
    if not 0 <= args.primary_loss_percent <= 5:
        parser.error("primary packet loss must be between 0 and 5 percent per direction")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-engine-h3-trial-") as scratch:
        context = Path(scratch)
        image, provenance = build(context, args.arms, args.client_variants)
        outcomes = []
        for phase in args.phases:
            seeds = args.seeds if phase in {"primary", "upload-isolated", "cleanup-diagnostic"} else args.seeds[:1]
            for index, seed in enumerate(seeds):
                arms = args.arms if index % 2 == 0 else args.arms[::-1]
                variants = args.client_variants if index % 2 == 0 else args.client_variants[::-1]
                for arm in arms:
                    if not eligible(arm, phase):
                        continue
                    for variant in variants:
                        if variant != "packaged" and arm not in H3_ARMS:
                            continue
                        if variant == "go-uds" and phase not in {"primary", "upload-isolated"}:
                            continue
                        outcomes.append(run(
                            args.output, context, image, provenance, arm, phase, seed,
                            args.primary_loss_percent, args.trace_short_path, variant,
                        ))
    return int(not all(outcomes))


if __name__ == "__main__":
    raise SystemExit(main())
