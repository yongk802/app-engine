"""Recompute private read diagnostics from the saved, bounded workload records."""
from __future__ import annotations

import gzip
import json
import math
from statistics import mean, median

from http3_mixed_diagnostic import require
from http3_timing_audit import mixed_timing
import run_http3_mixed_diagnostic as mixed
from run_linux_provider import unique
from run_linux_switch import sha

SCHEMA = "app-engine.private-reads.v1"
VARIANTS = ("fresh", "reuse")
PHASES = ("probe", "control", "pairs")
PAIRS = 12


def schedule(phase):
    require(phase in PHASES)
    count = {"probe": 1, "control": 2, "pairs": PAIRS}[phase]
    return [[20261222 + 2 * i, ["fresh", "fresh"] if phase == "control" else
             list(VARIANTS[::(-1 if i % 2 else 1)])] for i in range(count)]


def resources(record, variant, full):
    require(variant in VARIANTS and set(record) == (
        {"connections", "exchanges", "private_reads"} if variant == "reuse" else {"connections", "exchanges"}))
    require(all(type(v) is int and 0 <= v < 2**31 for group in record.values() for v in group.values()))
    for key, limit in (("connections", 32), ("exchanges", 64)):
        info = record[key]
        require(info == {"active": 0, "limit": limit, "peak": info["peak"], "refused": 0}
                and 0 < info["peak"] <= limit)
    if variant == "reuse":
        r = record["private_reads"]
        require(set(r) == {"dials", "hits", "peak_idle", "idle", "active", "idle_limit", "remaining_sockets"})
        require(r["idle_limit"] == 16 and r["idle"] <= r["peak_idle"] <= 16
                and r["active"] == r["remaining_sockets"] == 0)
        if full:
            # 512 short GETs, five health primers and four health lookups
            # after release. SSE has query parameters. Uploads are POSTs.
            # Require more hits than all possible non-short candidates.
            # A slow empty-body probe may legitimately select a fresh socket.
            require(9 < r["hits"] <= 509 and r["dials"] > 0 and r["hits"] + r["dials"] <= 521
                    and 0 < r["peak_idle"] <= 5 and r["hits"] + r["dials"] >= r["peak_idle"])
        else:
            require(r["dials"] == r["hits"] == r["peak_idle"] == 0)


def check(row, variant, seed, phase):
    full = phase != "probe"
    require(row["arm"] == "go_h3" and row["seed"] == seed and row["variant"] == variant
            and row["status"] == "PASS" and row["stage"] == "finished" and row["released"] is True
            and row["teardown"] == {"shape": "absent", "app": "absent"})
    require(mixed.verify_shape(row["before"], "go_h3", None, seed, False))
    below = mixed.verify_shape(row["after"], "go_h3", None, seed, True)
    require(below == row["observed_below_one_percent"] and (below or not full))
    resources(row["resources"], variant, full)
    data = row["workload"]
    mixed.validate("go_h3", data, full)
    if not full:
        return {}
    timing = mixed_timing(data)
    require(0 < timing["sampling_ns"] < data["primary"]["duration_ms"] * 1e6)
    shorts = [(r, r["session_index"] == e["upload"]["session_index"])
              for e in data["primary"]["epochs"] for r in e["short_requests"]]
    require(len(shorts) == 512 and sum(upload for _, upload in shorts) == 128)
    tail = sorted(shorts, key=lambda pair: pair[0]["latency_ms"])[-26:]
    require(tail[0][0]["latency_ms"] == data["p95_ms"])
    return {"cpu_ns": data["cpu"]["total_ns"], "role_ns": data["cpu"]["delta_ns"],
            "p95_ms": data["p95_ms"], "shorts": len(shorts),
            "tail_upload_session": sum(upload for _, upload in tail),
            "tail_client_ms": mean(r["queue_ms"] for r, _ in tail),
            "timing": timing, "loss_percent": row["after"]["observed_loss_percent"]}


def compare(arms, phase):
    require([(a["seed"], a["variant"]) for a in arms] ==
            [(s, v) for s, order in schedule(phase) for v in order])
    require(all(a["status"] == "PASS" for a in arms))
    if phase == "probe":
        return {"decision": "CONNECTIVITY_ONLY"}
    output = {"decision": "CONTROL_ONLY", "pairs": []}
    for index in range(0, len(arms), 2):
        left, right = arms[index:index + 2]
        if left["variant"] == "reuse":
            left, right = right, left
        ratios = {}
        for k in ("cpu_ns", "p95_ms"):
            require(all(math.isfinite(a[k]) and a[k] > 0 for a in (left, right)))
            ratios[k] = right[k] / left[k]
        output["pairs"].append({"seed": left["seed"], **ratios})
    if phase == "pairs":
        for k in ("cpu_ns", "p95_ms"):
            values = sorted(p[k] for p in output["pairs"])
            output[k] = {"median": median(values), "interval": [values[1], values[-2]],
                         "range": [values[0], values[-1]], "lower_count": sum(x < 1 for x in values)}
        cpu, p95 = output["cpu_ns"], output["p95_ms"]
        advance = cpu["median"] <= .90 and cpu["interval"][1] < 1 and p95["interval"][1] <= 1.10
        output["decision"] = "FURTHER_TESTING_ONLY" if advance else "HOLD"
    return output


def load(path, pin, *, compressed=False):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < 3 << 20)
    raw = path.read_bytes()
    require(sha(raw) == pin)
    if compressed:
        with gzip.open(path, "rb") as stream:
            raw = stream.read(3 << 20)
            require(len(raw) < 3 << 20)
    return json.loads(raw, object_pairs_hook=unique)


def replay(folder, pin, phase, prefix=""):
    report = load(folder / (prefix + "summary.json"), pin)
    plan = load(folder / (prefix + "plan.json"), report["plan_sha256"])
    require(report["schema"] == SCHEMA and report["phase"] == phase and report["status"] == "PASS"
            and report["release"] == "BLOCKED" and report["go_default"] is False and report["stage"] == "finished")
    require(plan == {"inputs": report["inputs"], "daemon": report["daemon"], "phase": phase,
                     "order": schedule(phase), "profiles": [mixed.profile(s) for s, _ in schedule(phase)]})
    require(report["comparison"] == compare(report["arms"], phase))
    seen = {}
    for i, item in enumerate(report["arms"], 1):
        row = load(folder / f"{prefix}arm-{i:02d}.json.gz", item["sha256"], compressed=True)
        seed, variant = item["seed"], item["variant"]
        require(row["identity"] == seen.setdefault(seed, row["identity"]))
        require(row["edge_sha256"] == report["inputs"]["binaries"][variant]["sha256"])
        require(item == {"variant": variant, "seed": seed, "seconds": row["seconds"], "sha256": item["sha256"],
                         "status": "PASS", "stage": "finished", "resources": row["resources"],
                         **check(row, variant, seed, phase)})
    require(len({x["certificate_sha256"] for x in seen.values()}) == len(schedule(phase)))
    return report
