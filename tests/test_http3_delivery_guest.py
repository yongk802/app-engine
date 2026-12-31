"""Integrity rules for Linux HTTP/3 static delivery measurements."""
from collections import Counter
from itertools import permutations
from pathlib import Path

import pytest


@pytest.fixture
def guest(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_guest
    return run_http3_delivery_guest


def test_schedule_has_balanced_predecessors_and_paired_cases(guest):
    study = guest.study
    probe, = study.schedule("probe")
    assert probe["n"] == 32 and probe["modes"] == ["warm", "fresh"]
    schedule = study.schedule("timing")
    assert len(schedule) == 12 and schedule == study.schedule("timing")
    pairs = Counter()
    for i, row in enumerate(schedule):
        assert row["number"] == i + 1 and row["n"] == 256 and row["modes"] == ["warm"]
        if i >= 6:
            assert row["order"] == list(reversed(schedule[i - 6]["order"]))
        pairs.update(zip(row["order"], row["order"][1:]))
        for name in row["order"]:
            cells = study.expected(row, name, "warm")
            assert {x["workers"] for x in cells} == {4}
            assert {x["protocol"] for x in cells} == ({"h2"} if name == "nginx" else {"h3"})
            assert [x["workload"] for x in cells] == row["workloads"]
    for i in range(6):
        assert Counter(row["order"][i] for row in schedule) == dict.fromkeys(study.ARMS, 2)
    assert pairs == dict.fromkeys(permutations(study.ARMS, 2), 2)
    with pytest.raises(ValueError):
        guest.check_rows([], probe, True)


def test_no_extra_network_mounts_or_privileges(guest):
    args = guest.box.common("cid", "label") + guest.application("probe", 1, b"payload")
    for flag in ("--network=none", "--user=65534:65534", "--cpus=4", "--memory=1536m",
                 "--pull=never", "--cap-drop=ALL", "--read-only", "--security-opt=no-new-privileges", "--rm"):
        assert args.count(flag) == 1
    assert not any(s.startswith(("--cap-add", "--privileged", "-v", "--mount", "-p", "--publish")) for s in args)
    assert args[args.index("--entrypoint") + 2] == guest.inputs.IMAGE
    for mode, i in (("probe", 2), ("timing", 0), ("timing", 13), ("other", 1)):
        with pytest.raises(ValueError):
            guest.application(mode, i, b"a")


def test_only_probe_has_delivery_meters(guest):
    for name in guest.inputs.counts.BUILDS:
        tags = guest.inputs.tags(name, False)
        assert tags == list(guest.inputs.counts.BUILDS[name])
        assert guest.inputs.tags(name, True) == tags + ["appengine_deliveryprofile"]
    assert guest.inputs.tags("driver", False) == guest.inputs.tags("driver", True) == ["appengine_cellh3"]


def test_crosscheck_engine_and_edge_against_system_ticks(guest):
    import http3_delivery_linux_cpu as clocks
    snap = {"start": 100, "cpu_ns": 100_000_000, "span_ns": 1000, "user_ticks": 9, "system_ticks": 1, "rss": 2000}
    first = dict.fromkeys(("engine", "edge"), snap)
    end = {name: dict(snap, cpu_ns=185_000_000, user_ticks=15, system_ticks=3) for name in first}
    assert clocks.measure(first, end, 100)["cpu_ns"] == 170_000_000
    for key, bad in (("start", 101), ("system_ticks", 0), ("cpu_ns", 300_000_000), ("rss", 0)):
        with pytest.raises(ValueError):
            clocks.measure(first, dict(end, edge=dict(end["edge"], **{key: bad})), 100)


def test_timing_requires_same_runtime_and_clean_affinity(guest):
    host = dict(client_sha256="driver", cert_sha256="cert", arch="aarch64", python="3.15.2",
                openssl="OpenSSL 3.5.10 Linux", uvicorn="0.54.0", fastapi="0.163.2", kernel="lab",
                server_cpus=[0, 1], driver_cpus=[2, 3], quota="400000 100000")
    row = dict(event="ready", host=host, calibration=dict(ticks_per_second=100, measured_ns=1000, reference_ns=1001))
    plan = dict(inputs={"builds": {"driver": {"sha256": "driver"}}}, mode="timing",
                probe={"platform": guest.platform(row)}, certificate="cert")
    guest.check_ready(row, plan)
    for key, bad in (("cert_sha256", "a"), ("client_sha256", "b"), ("driver_cpus", [0, 3]),
                     ("quota", "300000 100000"), ("kernel", "other")):
        with pytest.raises(ValueError):
            guest.check_ready(dict(row, host=dict(host, **{key: bad})), plan)
