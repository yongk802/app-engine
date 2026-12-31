"""One isolated Docker sidecar, one private port, two diagnostic loss directions."""
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

DIRECTIONS = ("client_to_edge", "edge_to_client")
FEATURES = {"tso": "tcp-segmentation-offload", "gso": "generic-segmentation-offload",
            "gro": "generic-receive-offload", "tx-udp-segmentation": "tx-udp-segmentation"}
OFF = dict.fromkeys(FEATURES, False)
ERRORS = (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError)
INTERRUPTED = False


def require(test):
    if not test:
        raise ValueError("private shaper verification failed")


def guard():
    # The launcher independently obtains this inode from the unprivileged
    # app guest and joins only that exact container's network namespace.
    expected = os.environ.get("APP_ENGINE_MIXED_NETNS", "")
    require(sys.platform == "linux" and os.getpid() == 1 and os.getuid() == os.geteuid() == 0
            and os.environ.get("APP_ENGINE_MIXED_SHAPER") == "1" and Path("/.dockerenv").is_file()
            and os.statvfs("/").f_flag & os.ST_RDONLY and re.fullmatch("[1-9][0-9]{0,19}", expected)
            and expected != "4026531993" and os.readlink("/proc/self/ns/net") == f"net:[{expected}]")
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require(fields["NoNewPrivs"].strip() == "1"
            and all(int(fields[name], 16) == 1 << 12 for name in ("CapEff", "CapPrm", "CapBnd"))
            and int(fields["CapInh"], 16) == int(fields["CapAmb"], 16) == 0)


def command(*args):
    done = subprocess.run(args, check=True, timeout=3, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    require(len(done.stdout) <= 65536)
    return done.stdout.decode("ascii")


def link():
    row, = json.loads(command("ip", "-j", "link", "show"))
    require(row["ifname"] == "lo" and {"UP", "LOOPBACK"} <= set(row["flags"])
            and type(row["mtu"]) is int and 1500 <= row["mtu"] <= 65536)
    return row["mtu"]


def features():
    text = command("ethtool", "-k", "lo")
    flags = {}
    for switch, name in FEATURES.items():
        value, = re.findall(rf"^[ \t]*{name}: (on|off)(?: \[(?:fixed|requested (?:on|off))\])?$", text, re.M)
        flags[switch] = value == "on"
    return flags


def set_features(flags):
    command("ethtool", "-K", "lo", *(v for k in FEATURES for v in (k, "on" if flags[k] else "off")))


def baseline():
    guard()
    for family in ("-4", "-6"):
        require(json.loads(command("ip", family, "-j", "route", "show", "default")) == [])
    raw = command("tc", "qdisc", "show", "dev", "lo").strip()
    require(re.fullmatch(r"qdisc noqueue 0: root(?: refcnt [1-9][0-9]*)?", raw))
    return link(), features()


def disciplines():
    return json.loads(command("tc", "-d", "-s", "-j", "qdisc", "show", "dev", "lo"))


def priority(rows):
    root, = [row for row in rows if row.get("root") is True]
    require(root["kind"] == "prio" and root["handle"] == "1:")
    return root.get("options", {})


def verify(discs, filters, protocol, port, seed):
    options = priority(discs)
    require(options["bands"] == 3 and options["priomap"] == [2] * 16 and not options.get("multiqueue")
            and len(discs) == 3 and len(filters) == 4)
    counters = {}
    for i, name in enumerate(DIRECTIONS, 1):
        row, = [d for d in discs if d["handle"] == f"{i}0:"]
        require(row["kind"] == "netem" and row["parent"] == f"1:{i}" and row["options"] == {
            "limit": 1000, "delay": {"delay": .025, "jitter": 0, "correlation": 0},
            "loss-random": {"loss": .005, "correlation": 0}, "seed": seed + i - 1, "ecn": False, "gap": 0,
        })
        header = {"protocol": "ip", "pref": i, "kind": "flower", "chain": 0}
        keys = {"eth_type": "ipv4", "ip_proto": protocol, ("dst_port" if i == 1 else "src_port"): port}
        first, second = [f for f in filters if f["pref"] == i]
        handle = second["options"]["handle"]
        require(first == header and type(handle) is int and handle > 0 and second == {
            **header, "options": {"handle": handle, "classid": f"1:{i}", "keys": keys, "not_in_hw": True},
        })
        require(all(row[k] == 0 for k in ("backlog", "qlen", "overlimits", "requeues")))
        counters[name] = {k: row[k] for k in ("packets", "bytes", "drops")}
        require(all(type(n) is int and 0 <= n < 2**64 for n in counters[name].values()))
    return counters


def observe(protocol, port, seed, *, settle=False):
    guard()
    require(link() == 1500 and features() == OFF)
    filters = json.loads(command("tc", "-j", "filter", "show", "dev", "lo", "parent", "1:"))
    deadline = time.monotonic() + 1
    rows = disciplines()
    # A final connection-close datagram can still be inside the 25 ms delay.
    while settle and time.monotonic() < deadline and any(r.get("qlen") or r.get("backlog") for r in rows):
        time.sleep(.025)
        rows = disciplines()
    return verify(rows, filters, protocol, port, seed)


def configure(protocol, port, seed):
    for i, field in enumerate(("dst_port", "src_port"), 1):
        require(not INTERRUPTED)
        command("tc", "qdisc", "add", "dev", "lo", "parent", f"1:{i}", "handle", f"{i}0:", "netem",
                "limit", "1000", "delay", "25ms", "loss", "random", "0.5%", "seed", str(seed + i - 1))
        command("tc", "filter", "add", "dev", "lo", "parent", "1:", "protocol", "ip", "pref", str(i),
                "flower", "ip_proto", protocol, field, str(port), "classid", f"1:{i}")


def restore(original, acquired):
    # Attempt all independent reversals, including after a partial ethtool change.
    clean = True
    if acquired:
        try:
            priority(disciplines())
            command("tc", "qdisc", "del", "dev", "lo", "root", "handle", "1:")
        except ERRORS:
            clean = False
    try:
        set_features(original[1])
    except ERRORS:
        clean = False
    try:
        command("ip", "link", "set", "dev", "lo", "mtu", str(original[0]))
    except ERRORS:
        clean = False
    try:
        return baseline() == original and clean
    except ERRORS:
        return False


def finish():
    deadline = time.monotonic() + 260
    incoming = b""
    while incoming != b"finish\n":
        left = deadline - time.monotonic()
        require(left > 0 and not INTERRUPTED)
        if select.select([0], [], [], min(left, .25))[0]:
            part = os.read(0, 8)
            incoming += part
            require(part and b"finish\n".startswith(incoming))


def emit(body):
    print(json.dumps(body, separators=(",", ":"), allow_nan=False), flush=True)


def run(args):
    result = {"event": "end", "stage": "inputs", "status": "FAIL", "restored": False}
    original, acquired, valid = None, False, False
    try:
        protocol, raw_port, raw_seed, *scope = args
        require(not scope or (scope == ["reads-v1"] and protocol == "udp"))
        allowed = range(20261222, 20261246, 2) if scope else (20261222, 20261224)
        require(protocol in {"tcp", "udp"} and raw_seed in set(map(str, allowed))
                and re.fullmatch("[1-9][0-9]{3,4}", raw_port) and 1024 <= int(raw_port) <= 65535)
        port, seed = int(raw_port), int(raw_seed)
        result.update(protocol=protocol, port=port, seed=seed, stage="guard")
        saved = baseline()
        require(not INTERRUPTED)
        original = saved
        result["stage"] = "link"
        command("ip", "link", "set", "dev", "lo", "mtu", "1500")
        set_features(OFF)
        require(not INTERRUPTED)
        result["stage"] = "priority"
        try:
            command("tc", "qdisc", "add", "dev", "lo", "root", "handle", "1:", "prio", "bands", "3",
                    "priomap", *("2",) * 16)
        except subprocess.TimeoutExpired:
            # The add may have reached the kernel before the acknowledgement.
            acquired = True
            raise
        acquired = True
        result["stage"] = "filters"
        configure(protocol, port, seed)
        result["stage"] = "before"
        before = observe(protocol, port, seed)
        require(not INTERRUPTED and not any(sum(c.values()) for c in before.values()))
        profile = {"mtu": 1500, "delay_ms_per_direction": 25, "loss_percent_per_direction": .5,
                   "offloads": OFF, "seeds": dict(zip(DIRECTIONS, (seed, seed + 1)))}
        result.update(profile=profile, stage="finish")
        emit({"event": "ready", "protocol": protocol, "port": port, "seed": seed,
              "profile": profile, "counters": before})
        finish()
        require(not INTERRUPTED)
        result["stage"] = "after"
        after = result["counters"] = observe(protocol, port, seed, settle=True)
        result["stage"] = "coverage"
        require(all(c["packets"] > 0 and c["bytes"] > 0 for c in after.values()))
        result["observed_loss_percent"] = {
            name: 100 * c["drops"] / (c["packets"] + c["drops"]) for name, c in after.items()
        }
        result["stage"] = "restore"
        valid = True
    except ERRORS:
        result["error"] = "unverified"
    finally:
        if original is not None:
            result["restored"] = restore(original, acquired)
    if valid and result["restored"] and not INTERRUPTED:
        result.update(status="PASS", stage="finished")
    emit(result)
    return int(result["status"] != "PASS")


def interrupt(*_):
    global INTERRUPTED
    INTERRUPTED = True


if __name__ == "__main__":
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)
    raise SystemExit(run(sys.argv[1:]))
