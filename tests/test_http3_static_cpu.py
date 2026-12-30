"""Counter identity and resolution for the Apple Silicon reference lane."""
from pathlib import Path
import sys

import pytest


@pytest.fixture
def cpu(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_static_cpu
    return http3_static_cpu


def sample(start=12, user=100, system=80, rss=1024):
    return {"start_ticks": start, "user_ticks": user, "system_ticks": system, "rss": rss}


def test_stack_cost_excludes_client_and_keeps_raw_process_counters(cpu):
    a = {"engine": sample(), "edge": sample(41)}
    b = {"engine": sample(user=200), "edge": sample(41, system=82)}
    rows = cpu.measurement(a, b, (125, 3))
    assert rows["cpu_ns"] == 4250
    assert rows["processes"]["edge"]["system_ticks"] == 2
    assert rows["processes"]["engine"]["user_ticks"] == 100
    assert rows["processes"]["edge"]["rss_after"] == 1024
    assert rows["valid"]


@pytest.mark.parametrize("case", ["disappeared", "recycled", "system", "user", "client", "invalid_clock"])
def test_invalid_process_set_or_change_cannot_score(cpu, case):
    a = {"engine": sample()}
    b = {"engine": sample(user=101)}
    if case == "disappeared":
        b.clear()
    elif case == "client":
        a["client"] = b["client"] = sample()
    elif case == "recycled":
        b["engine"]["start_ticks"] += 1
    elif case in {"user", "system"}:
        b["engine"][case + "_ticks"] = 10
    with pytest.raises(ValueError):
        cpu.measurement(a, b, (1, 0 if case == "invalid_clock" else 1))


def test_zero_counter_keeps_outcome_but_is_not_a_measurement(cpu):
    a = {"engine": sample(), "edge": sample(41)}
    b = {"engine": sample(user=200), "edge": sample(41)}
    assert not cpu.measurement(a, b, (1, 1))["valid"]


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the reference host counters")
def test_clock_matches_process_time_and_tracks_own_child(cpu):
    import os
    import subprocess

    clock = cpu.Darwin()
    assert clock.snapshot({"engine": (os.getpid(), Path(sys.executable))})["engine"]["start_ticks"] > 0
    result = clock.calibrate()
    assert result["measured_ns"] > 0 and result["minimum_increment_ns"] < 1_000_000
    with subprocess.Popen([sys.executable, "-I", "-B", "-c", "import sys;sys.stdin.read(1)"],
                          stdin=subprocess.PIPE) as proc:
        try:
            assert proc.pid in clock.children(os.getpid())
            assert not clock.children(proc.pid)
            stats = clock.snapshot({"engine": (proc.pid, Path(sys.executable))})
            assert stats["engine"]["start_ticks"] > 0
            with pytest.raises(ValueError):
                clock.snapshot({"engine": (proc.pid, Path(__file__))})
        finally:
            proc.communicate(b"x", timeout=3)
