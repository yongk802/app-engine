"""Run a scheduling study from macOS without changing host policy or other tasks."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from dispatch_vm import CLOCK_ROUNDS, STEP, next_tick
from host_context import capture


def timer(output, done):
    due = time.monotonic_ns()
    while not done.wait(max(0, due - time.monotonic_ns()) / 1e9):
        now = time.monotonic_ns()
        output.write(f"[{now},{max(0, now - due)}]\n")
        due = next_tick(due, now, STEP)


def observe(process, root):
    target = (root.parent / (root.name + ".host"))
    failed = []
    stop = threading.Event()
    with target.with_suffix(".clock").open("x") as times, target.open("x") as stats:
        def pulses():
            try:
                timer(times, stop)
            except (OSError, ValueError, RuntimeError) as exc:
                failed.append(exc)

        thread = threading.Thread(target=pulses, daemon=True)
        thread.start()
        handshakes = iter(root / f"clock-{stage}-{i}" for stage in ("start", "stop") for i in range(CLOCK_ROUNDS))
        expected = next(handshakes)
        record_at = 0
        try:
            while process.poll() is None:
                if expected and expected.is_file():
                    stamp = time.monotonic_ns()
                    part = expected.with_suffix(".partial")
                    with part.open("x") as reply:
                        reply.write(str(stamp))
                    part.replace(expected.with_suffix(".reply"))
                    expected = next(handshakes, None)
                if time.monotonic() >= record_at:
                    stats.write(json.dumps(capture(), separators=(",", ":")) + "\n")
                    stats.flush()
                    record_at = time.monotonic() + 10
                time.sleep(0.002 if expected and ("start" in expected.name or expected.name != "clock-stop-0") else 0.1)
        finally:
            stop.set()
            thread.join()
        if failed:
            raise RuntimeError("lost host timer") from failed[0]
    if root.is_dir():
        target.replace(root / "host-context.jsonl")
        target.with_suffix(".clock").replace(root / "dispatch-host.jsonl")
    if process.returncode or expected is not None:
        raise RuntimeError("incomplete isolated trial or clock exchange")


def run(profile):
    if sys.platform != "darwin" or not profile.startswith("dispatch-"):
        raise SystemExit("expected the Apple Silicon lab and a dispatch profile")
    name = os.environ["name"]
    scratch = Path(os.environ["scratch"])
    root = scratch / name
    if not scratch.is_absolute() or name != root.name or not name or root.exists() or root.is_symlink():
        raise ValueError("expected a new trial directory directly under scratch")
    os.umask(0o077)
    with subprocess.Popen(["sh", str(Path(__file__).with_name("run_pressure.sh")), profile]) as process:
        observe(process, root)


if __name__ == "__main__":
    run(sys.argv[1])
