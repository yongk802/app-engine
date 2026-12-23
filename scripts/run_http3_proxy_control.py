"""Build and run the pinned conventional proxy controls, preserving each lab receipt."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from benchmark_http3_proxy import PINNED_ENGINE

SCRIPTS = Path(__file__).resolve().parent
HARNESS = (
    "benchmark_http3_proxy", "http3_proxy_client", "http3_alternate_client", "benchmark_http3_mixed", "benchmark_transport",
    "benchmark_transport_capacity", "benchmark_managed_transport", "transport_benchmark_app",
    "transport_benchmark_tls",
)
RUNS = (("udp-blocked", "fallback", "caddy_h3"), *(
    (profile, profile, arm)
    for profile in ("clean", "primary")
    for arm in ("nginx_h1", "caddy_h2", "caddy_h3")
))


def build(context: Path) -> tuple[str, str]:
    (context / "incumbent").mkdir()
    (context / "harness").mkdir()
    archive = subprocess.check_output(["git", "archive", PINNED_ENGINE], cwd=SCRIPTS.parent)
    subprocess.run(["tar", "-xf", "-", "-C", str(context / "incumbent")], input=archive, check=True)
    (context / "incumbent" / "benchmark-revision").write_text(PINNED_ENGINE + "\n")
    for name in HARNESS:
        shutil.copyfile(SCRIPTS / f"{name}.py", context / "harness" / f"{name}.py")
    image = subprocess.check_output([
        "docker", "build", "-q", "-f", str(SCRIPTS / "http3-proxy-lab" / "Dockerfile"), str(context),
    ], text=True).strip()
    return image, hashlib.sha256(archive).hexdigest()


def run(output: Path, context: Path, image: str, provenance: dict, spec: tuple[str, str, str]) -> bool:
    profile, scenario, arm = spec
    command = ["/opt/benchmark-venv/bin/python", "/opt/http3-proxy-lab/benchmark_http3_proxy.py"]
    manifest = {"schema_version": 1, "server": [*command, "server"],
                "client": [*command, "client", scenario, arm], "startup_delay_ms": 1000}
    path = context / "workload.json"
    path.write_text(json.dumps(manifest))
    completed = subprocess.run([
        sys.executable, str(SCRIPTS / "transport_network_lab.py"), "--image", image, "--profile", profile,
        "--seed", "20261222", "--probe-packets", "1200", "--timeout", "300", "--workload", str(path),
    ], capture_output=True, check=False, text=True)
    receipt = {
        "provenance": provenance, "manifest": manifest, "return_code": completed.returncode,
        "lab": json.loads(completed.stdout) if completed.stdout.strip() else None,
        "lab_stderr": completed.stderr,
    }
    with gzip.open(output / f"{scenario}-{arm}.json.gz", "xt", encoding="utf-8") as stream:
        json.dump(receipt, stream, separators=(",", ":"))
        stream.write("\n")
    print(f"{scenario} {arm} {completed.returncode}", flush=True)
    return completed.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the seven result files")
    args = parser.parse_args()
    args.output.mkdir()
    with tempfile.TemporaryDirectory(prefix="app-engine-http3-proxy-") as scratch:
        context = Path(scratch)
        image, archive_digest = build(context)
        provenance = {
            "archive_sha256": archive_digest, "engine_commit": PINNED_ENGINE,
            "host_platform": platform.platform(), "host_machine": platform.machine(),
            "docker": json.loads(subprocess.check_output(
                ["docker", "info", "--format",
                 ('{"architecture":{{json .Architecture}},"cpus":{{json .NCPU}},"memory_bytes":{{json .MemTotal}},'
                 '"kernel":{{json .KernelVersion}},"system":{{json .OperatingSystem}}}')],
                text=True,
            )),
        }
        outcomes = [run(args.output, context, image, provenance, spec) for spec in RUNS]
    return int(not all(outcomes))


if __name__ == "__main__":
    raise SystemExit(main())
