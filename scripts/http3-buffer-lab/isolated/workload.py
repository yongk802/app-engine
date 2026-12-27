"""Entrypoint inside the offline VM. Export only measurement records."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def run():
    if os.getppid() != 1 or "rdinit=/lab-init" not in Path("/proc/cmdline").read_text().split():
        raise RuntimeError("expected a single-use VM")
    os.chdir("/repo")
    settings = json.loads(Path("/settings.json").read_text())
    out = Path("/tmp/observations")
    out.mkdir(mode=0o700)
    results = Path("/results")
    os.environ.update(settings["env"], HOME="/tmp", PYTHONDONTWRITEBYTECODE="1")
    os.umask(0o077)
    program = [
        sys.executable, "scripts/verify_http3_resource_policy.py", "--hostname", settings["host"],
        "--certs", "/lab-cert", "--edge", "/tools/edge", "--client", "/tools/resource-client",
        "--live-buffers", "--loss-every", "200", "--tcp-unsent", "--joint", "--backpressure",
        "--out", str(out), *settings["flags"],
    ]
    if settings["pause"]:
        program[1:2] = ["scripts/http3-buffer-lab/isolated/pause_fixture.py", settings["pause"]]
    with (results / "observer-heartbeat.jsonl").open("x") as data, subprocess.Popen(
        ["taskset", "-c", "0", sys.executable, "scripts/http3-buffer-lab/pressure_heartbeat.py"], stdout=data,
    ) as heartbeat:
        try:
            env = {**os.environ, "LAB_HEARTBEAT": str(heartbeat.pid)}
            result = subprocess.run(program, env=env, check=False, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
            status = result.returncode
            if heartbeat.poll() is not None:
                raise RuntimeError("heartbeat stopped")
        finally:
            heartbeat.terminate()
            heartbeat.wait(timeout=3)
            for record in out.iterdir():
                valid = record.suffix in (".json", ".jsonl") or record.name == "queue-survey.jsonl.gz"
                if valid and record.is_file() and not record.is_symlink():
                    shutil.copyfile(record, results / record.name)
    # A failed trial must be distinguishable from normal VM shutdown.
    receipt = {"status": status}
    if status:
        lines = result.stderr.decode(errors="replace")
        receipt["frames"] = re.findall(r'File "/repo/(?:[^"/]+/)*([\w-]+\.py)", line (\d+)', lines)[-12:]
        receipt["exceptions"] = re.findall(r"^([\w.]+(?:Error|Exception)):", lines, re.MULTILINE)[-6:]
    (results / "guest.json").write_text(json.dumps(receipt) + "\n")
    return status


if __name__ == "__main__":
    raise SystemExit(run())
