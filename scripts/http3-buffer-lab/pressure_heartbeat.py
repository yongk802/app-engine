"""Low-rate counters for a networkless lab with an isolated PID namespace."""

import json
import time
from pathlib import Path


def engine_scheduling(proc):
    # The edge is the supervisor's direct child. Keep only counters for
    # the supervisor's main thread. The edge can disappear between reads.
    for process in proc.glob("[0-9]*"):
        try:
            if (process / "comm").read_text().strip() != "edge":
                continue
            parent = next(line.split()[1] for line in (process / "status").read_text().splitlines()
                          if line.startswith("PPid:"))
            cpu, wait, _ = (proc / parent / "schedstat").read_text().split()
            return {"engine_run_ns": int(cpu), "engine_runnable_wait_ns": int(wait)}
        except (OSError, StopIteration):
            continue
    return {}


def sample(proc, group):
    def counters(name):
        return {key: int(value) for key, value in
                (line.split() for line in (group / name).read_text().splitlines())}

    fields = counters("cpu.stat")
    vm = list(map(int, (proc / "stat").read_text().splitlines()[0].split()[1:9]))
    memory = next(line.split()[1] for line in (proc / "meminfo").read_text().splitlines()
                  if line.startswith("MemAvailable:"))
    io = [dict(pair.split("=") for pair in line.split()[1:]) for line in (group / "io.stat").read_text().splitlines()]
    return {
        "monotonic_s": time.monotonic(), "time_s": time.time(),
        "usage_us": fields["usage_usec"], "throttled_us": fields.get("throttled_usec", 0),
        "vm_total_ticks": sum(vm), "vm_idle_ticks": vm[3], "vm_iowait_ticks": vm[4],
        "vm_available_bytes": int(memory) * 1024,
        "memory_bytes": int((group / "memory.current").read_text()),
        "oom_kills": counters("memory.events")["oom_kill"],
        "read_bytes": sum(int(record.get("rbytes", 0)) for record in io),
        "written_bytes": sum(int(record.get("wbytes", 0)) for record in io),
        **engine_scheduling(proc),
    }


if __name__ == "__main__":
    while True:
        print(json.dumps(sample(Path("/proc"), Path("/sys/fs/cgroup"))), flush=True)
        time.sleep(2)
