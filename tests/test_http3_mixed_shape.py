"""Pure fake-kernel tests for the standalone mixed diagnostic sidecar."""
import copy
import importlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
MTU = 65536
OFFLOADS = {"tso": "tcp-segmentation-offload", "gso": "generic-segmentation-offload",
            "gro": "generic-receive-offload", "tx-udp-segmentation": "tx-udp-segmentation"}
ORIGINAL = {key: True for key in OFFLOADS}
ROOT = {"kind": "prio", "root": True, "handle": "1:", "options": {"bands": 3, "priomap": [2] * 16}}
ARGS = ["udp", "42042", "20261222"]
DIRECTIONS = ("client_to_edge", "edge_to_client")


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("http3_mixed_shape")


def entries(proto="udp", seed=20261222):
    qdiscs, filters = [copy.deepcopy(ROOT)], []
    for i, field in enumerate(("dst_port", "src_port"), 1):
        settings = {"limit": 1000, "delay": {"delay": .025, "jitter": 0, "correlation": 0},
                    "loss-random": {"loss": .005, "correlation": 0}, "seed": seed + i - 1, "ecn": False, "gap": 0}
        qdiscs.append({"kind": "netem", "handle": f"{i}0:", "parent": f"1:{i}", "options": settings,
                       "bytes": 0, "packets": 0, "drops": 0, "overlimits": 0, "requeues": 0, "backlog": 0, "qlen": 0})
        header = {"protocol": "ip", "pref": i, "kind": "flower", "chain": 0}
        keys = {"eth_type": "ipv4", "ip_proto": proto, field: 42042}
        filters.extend([header, {**header, "options": {"handle": 1, "classid": f"1:{i}",
                                                       "keys": keys, "not_in_hw": True}}])
    return qdiscs, filters


def test_requires_private_guest_identity_and_exclusive_network_capability(lab, monkeypatch):
    values = {"pid": 1, "uid": 0, "net": "net:[4026532822]", "root_ro": 1, "docker": True}
    status = {"CapEff": "1000", "CapPrm": "1000", "CapBnd": "1000", "CapInh": "0", "CapAmb": "0", "NoNewPrivs": "1"}
    monkeypatch.setenv("APP_ENGINE_MIXED_SHAPER", "1")
    monkeypatch.setenv("APP_ENGINE_MIXED_NETNS", "4026532822")
    monkeypatch.setattr(lab.sys, "platform", "linux")
    monkeypatch.setattr(lab.os, "getpid", lambda: values["pid"])
    monkeypatch.setattr(lab.os, "getuid", lambda: values["uid"], raising=False)
    monkeypatch.setattr(lab.os, "geteuid", lambda: values["uid"], raising=False)
    monkeypatch.setattr(lab.os, "readlink", lambda _: values["net"])
    monkeypatch.setattr(lab.os, "ST_RDONLY", 1, raising=False)
    monkeypatch.setattr(lab.os, "statvfs", lambda _: SimpleNamespace(f_flag=values["root_ro"]), raising=False)
    paths = {"/.dockerenv": SimpleNamespace(is_file=lambda: values["docker"]),
             "/proc/self/status": SimpleNamespace(read_text=lambda: "\n".join(f"{k}:\t{v}" for k, v in status.items()))}
    monkeypatch.setattr(lab, "Path", paths.__getitem__)
    lab.guard()
    for key, broken in {"pid": 4, "uid": 1000, "net": "net:[4026532823]", "root_ro": 0, "docker": False}.items():
        old, values[key] = values[key], broken
        with pytest.raises(ValueError):
            lab.guard()
        values[key] = old
    for key in status:
        old, status[key] = status[key], "1001"
        with pytest.raises(ValueError):
            lab.guard()
        status[key] = old
    monkeypatch.setenv("APP_ENGINE_MIXED_NETNS", "4026531993")
    values["net"] = "net:[4026531993]"
    with pytest.raises(ValueError):
        lab.guard()
    values["net"] = "net:[4026532822]"
    monkeypatch.setenv("APP_ENGINE_MIXED_NETNS", "4026532822")
    monkeypatch.delenv("APP_ENGINE_MIXED_SHAPER")
    with pytest.raises(ValueError):
        lab.guard()


def test_signed_profile_and_directional_classification_are_exact(lab):
    discs, filters = entries()
    assert all(c["packets"] == 0 for c in lab.verify(discs, filters, "udp", 42042, 20261222).values())
    for change in (
        lambda q, f: q[0]["options"]["priomap"].pop(),
        lambda q, f: q[1]["options"].update(seed=20261223),
        lambda q, f: q[1]["options"]["loss-random"].update(loss=.004),
        lambda q, f: q[1]["options"]["delay"].update(jitter=.001),
        lambda q, f: q[2]["options"].update(rate=100),
        lambda q, f: q[1].update(parent="1:2"),
        lambda q, f: q[2].update(drops=-1),
        lambda q, f: q[1].update(qlen=1),
        lambda q, f: q.append(q[1]),
        lambda q, f: f[1]["options"]["keys"].update(ip_proto="tcp"),
        lambda q, f: f[3]["options"]["keys"].update(src_port=42041),
        lambda q, f: f[1]["options"].update(classid="1:2"),
        lambda q, f: f[3]["options"].update(actions=[{"kind": "gact"}]),
        lambda q, f: f.pop(),
    ):
        q, f = entries()
        change(q, f)
        with pytest.raises(ValueError):
            lab.verify(q, f, "udp", 42042, 20261222)


def fake_tc(state, args):
    if args == ("tc", "qdisc", "show", "dev", "lo"):
        return "qdisc prio 1: root" if state.owned or state.fault == "foreign" else "qdisc noqueue 0: root refcnt 2\n"
    if args[:3] == ("tc", "qdisc", "add") and "prio" in args:
        assert args[-16:] == ("2",) * 16
        state.owned = True
        if state.fault == "root_timeout":
            raise subprocess.TimeoutExpired("private", 2)
        return ""
    if args[:3] == ("tc", "qdisc", "add"):
        assert "netem" in args and args[-7:-1] == ("delay", "25ms", "loss", "random", "0.5%", "seed")
        assert args[-1] == str(state.seed + state.netem)
        state.netem += 1
        return ""
    if args[:3] == ("tc", "filter", "add"):
        assert args[-5:] == (state.proto, ("dst_port", "src_port")[state.filters], "42042", "classid",
                             f"1:{state.filters + 1}")
        state.filters += 1
        if state.fault == "filter":
            raise subprocess.CalledProcessError(1, "private")
        return ""
    if args[:3] == ("tc", "qdisc", "del"):
        assert state.owned and args[-2:] == ("handle", "1:")
        if state.fault == "delete":
            raise subprocess.CalledProcessError(1, "private")
        state.owned = False
        return ""
    if args == ("tc", "-d", "-s", "-j", "qdisc", "show", "dev", "lo"):
        q, _ = entries(state.proto, state.seed)
        if state.finished and state.fault != "zero":
            q[1].update(packets=99, drops=1, bytes=12345)
            q[2].update(packets=199, drops=1, bytes=54321)
        if state.fault == "drift" and state.finished:
            q[2]["options"]["delay"]["delay"] = .015
        return json.dumps(q)
    if args == ("tc", "-j", "filter", "show", "dev", "lo", "parent", "1:"):
        return json.dumps(entries(state.proto, state.seed)[1])
    pytest.fail(str(args))


@pytest.fixture
def guest(lab, monkeypatch):
    state = SimpleNamespace(mtu=MTU, flags=ORIGINAL.copy(), owned=False, calls=[], fault="", events=[],
                            seed=20261222, proto="udp", finished=False, netem=0, filters=0)

    def command(*args):
        state.calls.append(args)
        if args == ("ip", "-j", "link", "show"):
            links = [{"ifname": "lo", "flags": ["UP", "LOOPBACK"], "mtu": state.mtu}]
            if state.fault == "extra_network":
                links.append({"ifname": "other"})
            return json.dumps(links)
        if args[0] == "ip" and "route" in args:
            return "[]"
        if args[:6] == ("ip", "link", "set", "dev", "lo", "mtu"):
            state.mtu = int(args[6])
            return ""
        if args == ("ethtool", "-k", "lo"):
            return "\n".join(f"{v}: {'on' if state.flags[k] else 'off'}" for k, v in OFFLOADS.items())
        if args[:3] == ("ethtool", "-K", "lo"):
            for key, val in zip(args[3::2], args[4::2]):
                state.flags[key] = val == "on"
            if state.fault == "offload" and not state.flags["tso"]:
                raise subprocess.TimeoutExpired("private", 2)
            return ""
        return fake_tc(state, args)

    def finish():
        if state.fault == "timeout":
            raise TimeoutError("private")
        state.finished = True

    monkeypatch.setattr(lab, "guard", lambda: None)
    monkeypatch.setattr(lab, "command", command)
    monkeypatch.setattr(lab, "finish", finish)
    monkeypatch.setattr(lab, "emit", lambda body: state.events.append(copy.deepcopy(body)))
    return state


@pytest.mark.parametrize("proto,seed", [("udp", 20261222), ("tcp", 20261224)])
def test_two_fixed_directions_and_observed_rates(lab, guest, proto, seed):
    guest.proto, guest.seed = proto, seed
    assert lab.run([proto, "42042", str(seed)]) == 0
    ready, end = guest.events
    assert ready["event"] == "ready" and end["event"] == "end" and end["status"] == "PASS" and end["restored"]
    assert ready["profile"]["seeds"] == dict(zip(DIRECTIONS, [seed, seed + 1]))
    assert end["observed_loss_percent"] == dict(zip(DIRECTIONS, [1., .5]))
    assert all(r["packets"] == 0 for r in ready["counters"].values())
    assert guest.mtu == MTU and guest.flags == ORIGINAL and not guest.owned
    assert guest.netem == guest.filters == 2


@pytest.mark.parametrize("fault", ["extra_network", "foreign", "offload", "root_timeout", "filter",
                                    "drift", "timeout", "zero", "delete"])
def test_restoration_is_independent_of_failure(lab, guest, fault):
    guest.fault = fault
    assert lab.run(ARGS) == 1
    end = guest.events[-1]
    assert end["event"] == "end" and end["status"] == "FAIL"
    assert "private" not in json.dumps(guest.events)
    assert guest.mtu == MTU and guest.flags == ORIGINAL
    assert guest.owned == (fault == "delete")
    if fault in {"extra_network", "foreign"}:
        assert not any("add" in c or "del" in c or "set" in c or "-K" in c for c in guest.calls)
    else:
        assert end["restored"] is (fault != "delete")


def test_refuse_other_seeds_treatments_and_ports_before_commands(lab, guest):
    for args in (["udp", "80", "20261222"], ["tcp", "65536", "20261222"], ["udp", "42042", "20261223"],
                 ["tcp", "42042", "20261222", "0.2%"], ["other", "42042", "20261222"]):
        assert lab.run(args) == 1
    assert not guest.calls


@pytest.mark.parametrize("parts", [[b"fi", b"nis", b"h\n"], [b""], [b"finish\nX"], [b"stop\n"]])
def test_finish_accepts_only_the_exact_control_line(lab, monkeypatch, parts):
    messages = iter(parts)
    monkeypatch.setattr(lab.select, "select", lambda *_: ([0], [], []))
    monkeypatch.setattr(lab.os, "read", lambda fd, size: next(messages))
    if len(parts) == 3:
        lab.finish()
    else:
        with pytest.raises(ValueError):
            lab.finish()


def test_control_deadline_is_finite(lab, monkeypatch):
    ticks = iter([0, 1, 260])
    monkeypatch.setattr(lab.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(lab.select, "select", lambda *_: ([], [], []))
    with pytest.raises(ValueError):
        lab.finish()


def test_finish_waits_for_the_last_delayed_packet(lab, guest, monkeypatch):
    real_read = lab.disciplines
    observations = []

    def read():
        rows = real_read()
        if guest.finished and not observations:
            rows[1].update(qlen=1, backlog=40)
            observations.append("closing")
        return rows

    monkeypatch.setattr(lab, "disciplines", read)
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    assert lab.run(ARGS) == 0 and observations == ["closing"]


def test_interrupted_wait_restores_original_mixed_features(lab, guest, monkeypatch):
    guest.flags["gro"] = False
    guest.flags["tso"] = False
    initial = guest.flags.copy()
    monkeypatch.setattr(lab, "INTERRUPTED", False)
    monkeypatch.setattr(lab, "finish", lab.interrupt)
    assert lab.run(ARGS) == 1
    assert guest.events[-1]["restored"] and guest.flags == initial and not guest.owned


def test_root_replacement_is_never_deleted(lab, guest, monkeypatch):
    read = lab.disciplines

    def other_root():
        discs = read()
        if guest.finished:
            discs[0]["handle"] = "2:"
        return discs

    monkeypatch.setattr(lab, "disciplines", other_root)
    assert lab.run(ARGS) == 1
    assert not guest.events[-1]["restored"] and guest.owned
    assert not any("del" in cmd for cmd in guest.calls)
    assert guest.mtu == MTU and guest.flags == ORIGINAL
