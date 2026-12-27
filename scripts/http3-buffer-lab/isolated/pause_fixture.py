"""Intentionally fail the private H2 preflight on either side of the terminal mark."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def variant(original, side):
    # Before enrollment, vary only the controlled fixture's final state
    # transition. No suspension or timing change to any other process.
    mark = b"        self.state = state\n        self.observed_ns = time.monotonic_ns()\n"
    pause = (b'        if state == "cancelled" and probes.get("resource-pressure-h2") is self:\n'
             b'            time.sleep(2.35)\n')
    if original.count(mark) != 1 or side not in ("before", "after"):
        raise ValueError("expected the single controlled terminal transition")
    return original.replace(mark, pause + mark if side == "before" else mark + pause)


def main():
    if "rdinit=/lab-init" not in Path("/proc/cmdline").read_text().split():
        raise RuntimeError("single-use guest required")
    side = sys.argv.pop(1)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import verify_http3_resource_policy as verify

    expected = ["--dispatch", "private-control", "--warmup", "2", "--measure", "20", "--sample", "0.5"]
    if sys.argv[-len(expected):] != expected:
        raise ValueError("expected a short negative control without repetitions")
    with TemporaryDirectory() as folder:
        path = Path(folder) / "server.py"
        path.write_bytes(variant(verify.managed.FIXTURE.read_bytes(), side))
        verify.managed.FIXTURE = path
        verify.main()


if __name__ == "__main__":
    main()
