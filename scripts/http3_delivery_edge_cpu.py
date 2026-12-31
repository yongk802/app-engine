"""Offline replay of the Linux sender, CPU and compiler investigation."""
from __future__ import annotations

import re

import http3_delivery_cost as cost
import http3_delivery_path as proof
from http3_delivery_path import inputs, path, ref, runner, screen
from http3_static_cells import integer, require

SCHEMA = "app-engine.edge-cost.v1"
NATIVE = "app-engine.edge-cost-native.v1"
WRITE_KEYS = frozenset(("calls", "bytes", "gso", "batched", "datagrams", "errors"))
BINS = tuple(f"rx_{i}" for i in range(1, 9))
FILL_KEYS = frozenset((*BINS, "interrupted", "receives", "messages", "overlap", "gso_20k", "short_tail", "no_room"))
PATTERNS = {
    **cost.PATTERNS,
    "udp_write": r"WriteMsgUDP|writeMsgInet4|WriteMsgInet4|\.WritePacket$|\.SendmsgN$",
    "udp_read": r"\.ReadBatch$|\.RecvMsgs$|\.recvmmsg$|\.ReadPacket$",
    "quic_queue": r"quic-go\.\(\*sendQueue\)\.",
    "quic_packing": r"quic-go\..*\.(?:[Aa]ppendOneShortHeaderPacket|[Pp]ack.*Packet|sendPackets|sendPacket)",
    "quic_ack": r"quic-go/(?:internal/)?(?:ackhandler|congestion)/?|quic-go\..*\.(?:handleAck|[Rr]eceivedAck)",
    "quic_stream": r"quic-go\.\(\*(?:sendStream|receiveStream|Stream|SendStream|ReceiveStream)\)\.",
    "quic_protection": r"quic-go/internal/handshake\..*(?:Seal|Open|[Hh]eader|[Cc]ipher)",
    "aes": r"crypto/.*(?:aes|gcm|[Gg][Cc][Mm])",
    "timer": r"runtime\.\(\*timer|runtime\.(?:checkTimers|timeSleep)|time\.\(\*Timer",
    "poll": r"runtime\.netpoll|runtime\.epoll|\.EpollWait$",
    "futex": r"runtime\.futex|runtime\.(?:semasleep|semawakeup)",
    "scheduler_work": r"runtime\.(?:findRunnable|park_m|schedule|stopm|wakep)",
    "private": r"crypto/tls\.\(\*Conn\)|net/http\.\(\*persistConn\)|net\.\(\*TCPConn\)\.",
    "profile": r"runtime/pprof\.|runtime\.sigprof",
}
RULES = tuple(re.compile(expr).search for expr in PATTERNS.values())
TAGS = inputs.tags("one", False)
METER_TAGS = [*TAGS, "appengine_linkmeter"]
CASES = ("file_download", "small_json")
CONTROLS = ("one", "nginx", "caddy")


def mask(stack):
    return sum(1 << i for i, f in enumerate(RULES) if any(f(name) for name in stack))


def counts(rows):
    require(rows)
    return cost.counts(rows, patterns=PATTERNS)


def digest(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def socket_counts(row, floor, *, fill=False):
    # Retain the original write-only receipt format for historical replay.
    extended = set(row) == WRITE_KEYS | FILL_KEYS
    require(extended or (not fill and set(row) == WRITE_KEYS))
    require(all(integer(v) for v in row.values()) and row["errors"] == 0)
    require(row["calls"] > 0 and row["bytes"] >= floor)
    require(row["calls"] >= row["gso"] >= row["batched"])
    require(row["calls"] + row["batched"] <= row["datagrams"] <= row["calls"] + 63 * row["batched"])
    require(row["datagrams"] <= row["bytes"] <= 1472 * row["datagrams"])
    if extended:
        require(row["interrupted"] <= 1)
        require(0 < row["receives"] == sum(row[k] for k in BINS))
        require(row["messages"] == sum(i * row[k] for i, k in enumerate(BINS, 1)))
        require(row["overlap"] < row["calls"] and row["gso_20k"] == row["gso"])
        require(row["no_room"] <= row["batched"] and row["short_tail"] + row["no_room"] <= row["gso"])
    return row


def schedule(*, native=False):
    pre = path.schedule("probe", scheduling=True)
    full = path.schedule("timing", scheduling=True)
    rows = []
    for phase, specs in (("socket", pre), ("cpu", full[:2]), ("preflight", pre), ("timing", full[:12])):
        for i, spec in enumerate(specs):
            if phase in ("socket", "cpu"):
                order = [phase]
            elif i < 8:
                order = ["pgo" if v == "auto" else v for v in spec["order"]]
            else:
                order = ["one", "pgo"] if i in (8, 11) else ["pgo", "one"]
            rows.append({"phase": phase, "spec": spec, "order": order, "index": len(rows) + 1})
    if native:
        for item in rows[4:]:
            item["order"] = [n for n in item["order"] if n in ("one", "pgo")]
    return rows


def check_plan(plan):
    require(plan["schema"] in (SCHEMA, NATIVE))
    require(plan["schedule"] == schedule(native=plan["schema"] == NATIVE))
    require(plan["go_default"] is False and plan["release"] == "BLOCKED")
    require(plan["patterns"] == list(PATTERNS) and plan["rules"] == ref.digest(PATTERNS))
    base = plan["base"]
    proof.check_plan(base)
    require(base["schema"] == proof.SCHEDULER and base["mode"] == "probe")
    require(set(plan["observers"]) == {"cpu", "socket"})
    hashes = {b["sha256"] for b in base["inputs"]["builds"].values()}
    for name, report in plan["observers"].items():
        require(report["tags"] == METER_TAGS and report["option"] == "1" and report["mode"] == name)
        require(report["udp_observer"] is (name == "socket"))
        hashes.add(digest(report["sha256"]))
    require(len(hashes) == 5)


def check_build(build, plan, training):
    require(build["plan"] == ref.digest(plan) and len(training) == 4)
    require(build["training"] == [ref.digest(b) for b in training])
    require(build["input_profiles"] == [b["arms"][0]["observation"]["sha256"] for b in training[2:]])
    digest(build["profile"])
    info = build["candidate"]
    require(info["mode"] == "pgo" and info["option"] == "1" and info["tags"] == TAGS)
    require(info["udp_observer"] is False and info["profile"] == build["profile"])
    require(digest(info["sha256"]) not in {b["sha256"] for b in
            [*plan["observers"].values(), *plan["base"]["inputs"]["builds"].values()]})


def view(plan, item, platform):
    context = plan["base"]
    if item["phase"] in ("cpu", "timing"):
        require(platform is not None)
        return context | {"mode": "timing", "probe": {"platform": platform}}
    return context


def binary(plan, build, name):
    if name in ("cpu", "socket"):
        return plan["observers"][name]["sha256"]
    if name == "pgo":
        return build["candidate"]["sha256"]
    if name in ("nginx", "caddy"):
        return plan["base"]["inputs"][name]
    require(name == "one")
    return plan["base"]["inputs"]["builds"]["one"]["sha256"]


def check_observer(record, kind, n, *, fill=False):
    require(("observation" in record) == (kind in ("cpu", "socket")))
    if kind == "socket":
        socket_counts(record["observation"], (n + 4) * (1048576 + 39), fill=fill)
    if kind == "cpu":
        report = record["observation"]
        require(set(report) == {"histogram", "counts", "sha256"})
        digest(report["sha256"])
        totals = counts(report["histogram"])
        require(totals == report["counts"] and totals["samples"] >= 100)
        require(totals["symbol"] * 10 >= 9 * totals["samples"])


def check_arm(record, name, plan, item, platform, build):
    require(record["variant"] == name and record["binary"] == binary(plan, build, name))
    role = name if name in ("nginx", "caddy") else "one"
    context = view(plan, item, platform)
    values, leases = proof.check_arm(record, role, item["spec"], context)
    if platform is not None:
        require(runner.platform(record["ready"]) == platform)
    check_observer(record, name, item["spec"]["n"], fill=plan["schema"] == NATIVE)
    return values, leases


def preserved(metrics):
    require(set(metrics) == set(screen.METRICS))
    return (metrics["cpu"]["upper"] < 1 and metrics["throughput"]["lower"] >= 0.95 and
            all(metrics[k]["upper"] <= 1.10 for k in ("p50", "p95", "first_p50", "first_p95")))


def compare(blocks, *, native=False):
    require(len(blocks) == 12)
    pairs = {}
    if native:
        require(all(set(b["arms"]) == {"one", "pgo"} for b in blocks))
    for other in (("one",) if native else CONTROLS):
        selected = [b for b in blocks if other in b["arms"]]
        expected = 12 if other == "one" else 8
        require(len(selected) == expected)
        key = "pgo/" + other
        pairs.update(screen.comparisons(selected, pairs=[("pgo", other)], count=expected))
        require(set(pairs[key]) == set(CASES))
    return pairs


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    build = ref.load(folder / "build.json.gz")
    training, timing = [], []
    platform = None
    for item in plan["schedule"]:
        i = item["index"]
        if i == 5:
            check_build(build, plan, training)
        block = ref.load(folder / f"block-{i:02d}.json.gz")
        require(block["index"] == i and block["status"] == "complete" and "error" not in block)
        require(block["plan"] == ref.digest(plan) and block["phase"] == item["phase"])
        require(block["build"] == (None if i <= 4 else ref.digest(build)))
        values, leases = {}, {}
        for arm, name in zip(block["arms"], item["order"], strict=True):
            values[name], leases[name] = check_arm(arm, name, plan, item, platform, build)
            if platform is None:
                platform = runner.platform(arm["ready"])
        if i <= 4:
            training.append(block)
        if item["phase"] == "timing":
            timing.append({"index": i, "arms": values, "leases": leases, "seed": item["spec"]["seed"]})
    comparisons = compare(timing, native=plan["schema"] == NATIVE)
    return {"schema": plan["schema"], "release": "BLOCKED", "go_default": False, "plan": ref.digest(plan),
            "build": ref.digest(build), "blocks": timing, "platform": platform, "comparisons": comparisons,
            "preserved": all(preserved(m) for m in comparisons["pgo/one"].values()),
            "successes": sum(len(b["arms"]) * 400 for b in timing),
            "primes": sum(len(b["arms"]) * 8 for b in timing)}
