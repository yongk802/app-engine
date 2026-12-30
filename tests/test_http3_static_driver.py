"""The coordinator never accepts a partial cell or unbounded driver output."""
import json
import os
from pathlib import Path
import sys

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_static_driver
    return http3_static_driver


def test_short_read_gets_complete_lines_and_rejects_trailing_data(driver):
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as source:
        os.write(write, b'{"x":1}\n{"y":2}\n')
        os.close(write)
        pipe = driver.Receiver(source, 1)
        assert pipe.frame(16) == {"x": 1}
        with pytest.raises(ValueError):
            pipe.finish()
        assert pipe.frame(16) == {"y": 2}
        pipe.finish()


@pytest.mark.parametrize("data", [b"", b"{", b"x" * 101 + b"\n"])
def test_no_unframed_or_long_data(driver, data):
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as source:
        os.write(write, data)
        os.close(write)
        with pytest.raises(ValueError):
            driver.Receiver(source, 1).frame(64)


def test_hung_child_times_out(driver):
    read, write = os.pipe()
    with os.fdopen(read, "rb") as source, os.fdopen(write, "wb"):
        with pytest.raises(TimeoutError):
            driver.Receiver(source, 0.005).frame(64)


class Clock:
    timebase = 1, 1
    total = 0

    def snapshot(self, procs):
        assert set(procs) == {"engine"}
        self.total += 100
        return {"engine": {"start_ticks": 4, "user_ticks": self.total, "system_ticks": self.total, "rss": 12}}


def test_driver_validates_brackets_and_child_exit(driver, tmp_path):
    import test_http3_static_cells as examples
    spec, report = examples.make(driver.cells)
    ready = {"event": "ready", "primed": 1, "errors": 0}
    end = {"event": "end", **{k: report[k] for k in ("elapsed_ns", "successes", "errors")}}
    script = tmp_path / "fake.py"

    def run(*, status=0, first=ready, last=end, extra=""):
        script.write_text("import sys, time\n"
                          f"print({json.dumps(first)!r},flush=True)\n"
                          "assert sys.stdin.readline() == 'go\\n'\ntime.sleep(.001)\n"
                          f"print({json.dumps(last)!r})\nprint({json.dumps(report)!r})\n"
                          f"{extra}\nsys.exit({status})\n")
        return driver.drive([sys.executable, "-I", "-B", script], spec, 1, Clock(), {"engine": None})

    r = run()
    assert r["cpu"]["cpu_ns"] == 200 and r["cpu"]["valid"]
    assert r["bracket_ns"] > r["elapsed_ns"] and r["successes"] == 1
    for change in [dict(status=1), dict(first={**ready, "primed": True}),
                   dict(last={**end, "elapsed_ns": 1}), dict(extra="print('private')")]:
        with pytest.raises(ValueError):
            run(**change)


def test_no_remote_authority_or_proxy_inputs(driver, tmp_path):
    spec = {"protocol": "plain", "mode": "fresh", "workers": 4, "workload": "file_download"}
    args = driver.command(tmp_path / "client", spec, 16, 65000, None)
    assert "--ca" not in args and "--version" not in args
    for port in (1, True, 65536, "remote"):
        with pytest.raises(ValueError):
            driver.command(tmp_path / "client", spec, 16, port, None)
    with pytest.raises(ValueError):
        driver.command(tmp_path / "client", {**spec, "protocol": "h1"}, 16, 32000, None)
