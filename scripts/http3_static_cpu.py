"""Darwin counters for the standalone, single-host static reference driver."""
from __future__ import annotations

import ctypes as c
import os
import sys
import time


def require(condition):
    if not condition:
        raise ValueError("unverified process or CPU counter")


def measurement(before, after, timebase):
    """Sum before rounding. Keep even zero samples, but mark them ineligible."""
    numerator, denominator = timebase
    require(numerator > 0 and denominator > 0)
    require(before.keys() == after.keys() and set(before) in ({"engine"}, {"engine", "edge"}))
    processes, total, valid = {}, 0, True
    for role, left in before.items():
        right = after[role]
        require(0 < left["start_ticks"] == right["start_ticks"])
        fields = {k: right[k] - left[k] for k in ("user_ticks", "system_ticks")}
        require(min(fields.values()) >= 0)
        ticks = sum(fields.values())
        total += ticks
        valid &= ticks > 0
        processes[role] = {**fields, "rss_before": left["rss"], "rss_after": right["rss"]}
    return {"valid": valid, "processes": processes, "cpu_ns": total * numerator // denominator}


class _Usage(c.Structure):
    # macOS SDK sys/resource.h, struct rusage_info_v0.
    _fields_ = [("uuid", c.c_uint8 * 16)] + [(field, c.c_uint64) for field in (
        "user", "system", "idle", "interrupt", "pageins", "wired", "resident", "footprint", "start", "exit")]


class Darwin:
    def __init__(self):
        require(sys.platform == "darwin" and c.sizeof(_Usage) == 96)
        self.lib = c.CDLL("/usr/lib/libSystem.dylib")
        self.lib.proc_pid_rusage.argtypes = [c.c_int, c.c_int, c.c_void_p]
        self.lib.proc_listchildpids.argtypes = [c.c_int, c.c_void_p, c.c_int]
        self.lib.proc_pidpath.argtypes = [c.c_int, c.c_void_p, c.c_uint32]
        # Framework builds exec Python.app from the venv's launcher. An
        # engine may also match this coordinator's exact live executable.
        self.interpreter = self.executable(os.getpid())
        scale = (c.c_uint32 * 2)()
        require(self.lib.mach_timebase_info(scale) == 0 and min(scale) > 0)
        self.timebase = tuple(scale)

    def children(self, pid):
        pids = (c.c_int * 16)()
        count = self.lib.proc_listchildpids(pid, pids, c.sizeof(pids))
        require(0 <= count < len(pids))
        return list(pids[:count])

    def read(self, pid):
        usage = _Usage()
        require(pid > 1 and self.lib.proc_pid_rusage(pid, 0, c.byref(usage)) == 0)
        require(usage.start > 0 and not usage.exit and usage.resident > 0)
        return {"start_ticks": usage.start, "user_ticks": usage.user, "system_ticks": usage.system,
                "rss": usage.resident}

    def executable(self, pid):
        name = c.create_string_buffer(4096)
        require(pid > 1 and self.lib.proc_pidpath(pid, name, len(name)) > 0)
        return name.value

    def snapshot(self, processes):
        result = {}
        require(len({pid for pid, _ in processes.values()}) == len(processes))
        for role, (pid, binary) in processes.items():
            image = self.executable(pid)
            require(os.path.samefile(image, binary) or (
                role == "engine" and os.path.samefile(binary, sys.executable)
                and os.path.samefile(image, self.interpreter)))
            result[role] = self.read(pid)
        return result

    def calibrate(self):
        pid = os.getpid()
        samples = [(time.process_time_ns(), self.read(pid))]
        for _ in range(128):
            sum(range(10_000))
            samples.append((time.process_time_ns(), self.read(pid)))
        increments = [measurement({"engine": a}, {"engine": b}, self.timebase)["cpu_ns"]
                      for (_, a), (_, b) in zip(samples, samples[1:])]
        measured = sum(increments)
        reference = samples[-1][0] - samples[0][0]
        require(reference > 0 and 0.98 <= measured / reference <= 1.02)
        require(0 < min(increments) < 1_000_000)
        return {"reference_ns": reference, "measured_ns": measured, "minimum_increment_ns": min(increments),
                "timebase": self.timebase, "samples": len(increments)}
