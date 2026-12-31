"""Linux per-process CPU clocks for the isolated ARM64 delivery study."""
from __future__ import annotations

import os
from pathlib import Path
import time

from http3_static_cells import integer, require


def _clock(pid):
    # Linux per-process CPUCLOCK_SCHED. Calibrate against our process clock
    # and cross-check every remote delta against the process stat ticks.
    require(pid > 0)
    return time.clock_gettime_ns((~pid << 3) | 2)


class Linux:
    def __init__(self):
        self.timebase = os.sysconf("SC_CLK_TCK")
        self.page = os.sysconf("SC_PAGE_SIZE")
        require(integer(self.timebase, 1) and integer(self.page, 1))

    def calibrate(self):
        pid = os.getpid()
        before = time.process_time_ns()
        left = _clock(pid)
        for _ in range(256):
            sum(range(10000))
        elapsed = _clock(pid) - left
        reference = time.process_time_ns() - before
        require(elapsed > 0 and 0.98 <= elapsed / reference <= 1.02)
        return {"ticks_per_second": self.timebase, "measured_ns": elapsed, "reference_ns": reference}

    def snapshot(self, servers):
        require(set(servers) == {"engine", "edge"} and len(set(servers.values())) == 2)
        out = {}
        for role, pid in servers.items():
            left = _clock(pid)
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
            right = _clock(pid)
            require(right >= left and fields[0] not in (b"Z", b"X"))
            out[role] = dict(cpu_ns=right, span_ns=right - left, start=int(fields[19]),
                             user_ticks=int(fields[11]), system_ticks=int(fields[12]), rss=int(fields[21]) * self.page)
        return out


def check_process(row, hz):
    require(all(integer(row[k]) for k in ("user_ticks", "system_ticks", "sample_span_ns")))
    require(all(integer(row[k], 1) for k in ("rss_before", "rss_after", "cpu_ns")))
    ticks = row["user_ticks"] + row["system_ticks"]
    # Each stat field is rounded separately. Include the measured
    # CPU span of both stat reads in the maximum mismatch.
    require(abs(ticks * 1_000_000_000 - hz * row["cpu_ns"]) <= 2_000_000_000 + hz * row["sample_span_ns"])


def measure(before, after, hz):
    require(before.keys() == after.keys() == {"engine", "edge"} and integer(hz, 1))
    processes = {}
    for role, left in before.items():
        right = after[role]
        require(0 < left["start"] == right["start"])
        row = {k: right[k] - left[k] for k in ("user_ticks", "system_ticks", "cpu_ns")}
        row.update(rss_before=left["rss"], rss_after=right["rss"], sample_span_ns=left["span_ns"] + right["span_ns"])
        check_process(row, hz)
        processes[role] = row
    return {"valid": True, "processes": processes, "cpu_ns": sum(x["cpu_ns"] for x in processes.values())}


def cgroup():
    result = {}
    for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines():
        name, value = line.split()
        if name in {"nr_throttled", "throttled_usec", "usage_usec"}:
            result[name] = int(value)
    require(len(result) == 3)
    return result
