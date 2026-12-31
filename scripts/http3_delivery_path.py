"""Recompute the preflight and paired delivery results without launching a guest."""
from __future__ import annotations

import re

import http3_delivery_path_guest as path
import run_http3_mixed_diagnostic as mixed
from http3_delivery_replay import reading, runner, screen
from http3_static_cells import integer, require
from run_http3_delivery_guest import box, inputs, ref, study

SCHEMA = "app-engine.delivery-path.v2"
SCHEDULER = "app-engine.delivery-path-scheduler.v1"
SHAPER = "3e5fd9cd886c35ddc0845b84269d882ac5fbc11889327ccd2a7ae730ff0464ba"
ARCHIVES = {
    "reference": "31dc1d23dd3c15d275803aa2a1e6482307f8eee807f866933724be3d4ec8d2d8",
    "candidate": "2e997c19eda6ee11d0f2056357af8fdb1fddb416a16694f0724ec8961c9b9e3e",
}


def pairs(schema):
    require(schema in (SCHEMA, SCHEDULER))
    names = path.SCHEDULED if schema == SCHEDULER else path.ARMS
    return [(names[i], names[j]) for i in range(1, 4) for j in range(i)]


PAIRS = pairs(SCHEMA)
MODULES = {*inputs.MODULES, "http3_delivery_path_guest"}


def check_plan(plan):
    cfg = plan["inputs"]
    require(plan["schema"] in (SCHEMA, SCHEDULER) and plan["release"] == "BLOCKED" and plan["go_default"] is False)
    scheduling = plan["schema"] == SCHEDULER
    require(plan["advertise"] is False and plan["schedule"] == path.schedule(plan["mode"], scheduling=scheduling))
    require(plan["profiles"] == [mixed.profile(seed) for seed in mixed.SEEDS] and path.SEEDS == mixed.SEEDS)
    require(plan["mode"] in ("timing", "probe") and (plan["mode"] == "probe") == (plan["probe"] is None))
    require(cfg["tls"] == "hybrid-required" and cfg["gates"] == ref.GATES and cfg["reference"] == inputs.server.REFERENCE)
    require(cfg["payloads"] == {k: list(v) for k, v in inputs.PAYLOADS.items()})
    require(cfg["go"] == "go1.27.5" and cfg["quic_go"] == "v0.67.0" and re.fullmatch("[0-9a-f]{40}", cfg["source"]))
    require(cfg["network"] == "loopback" and cfg["loss"] == 0.5 and cfg["image"] == inputs.IMAGE)
    require(cfg["nginx"] == study.NGINX and cfg["caddy_source"] == box.IMAGE and cfg["caddy"] == study.CADDY)
    require(set(cfg["scripts"]) == {"scripts/" + k + ".py" for k in MODULES})
    names = {"auto", "one"} if scheduling else {"stock", study.WORKER}
    require(set(cfg["builds"]) == {"driver", *names})
    require(len({b["sha256"] for b in cfg["builds"].values()}) == 3)
    for name, build in cfg["builds"].items():
        if name in inputs.SCHEDULING:
            require(build["option"] == inputs.SCHEDULING[name])
            require(build["tags"] == [*study.build_tags(study.WORKER), "appengine_schedtrial"])
        else:
            require("option" not in build)
        require(build["tags"] == inputs.tags(name, False) and re.fullmatch("[a-f0-9]{64}", build["sha256"]))
    require(cfg["shaper"] == SHAPER and cfg["archive"] == ARCHIVES)
    require(re.fullmatch("[a-f0-9]{64}", plan["certificate"]))


def usage(name, row, count):
    require(row["released"] is True and row["mode"] == "warm" and row["name"] == name)
    if name in inputs.SCHEDULING:
        name = study.WORKER
    require(("workers" in row) == (name == study.WORKER))
    if name in ("nginx", "caddy"):
        require("counters" not in row)
        return {}
    counters = study.counters(ref.packed(row["counters"]), False, name)
    require(study.clean(counters))
    if name == "stock":
        return {}
    reads = counters["private_reads"]
    late = reads.get("late_empty_fresh", 0)
    require(sum(reads[k] for k in study.IDENTITY_FIELDS) == count)
    require(reads["identity_dials"] > 0 and reads["identity_hits"] > 0)
    dials = reads["dials"] - reads["identity_dials"]
    hits = reads["hits"] - reads["identity_hits"]
    # A slow file may outlive the idle reuse window. Do not assume a hit.
    require(dials > 0 and hits >= 0 and dials + hits + late == count)
    require(study.checked_workers(row["workers"])["completed"] == count - late)
    return {"file": [dials, hits, late], "metadata": [reads["identity_dials"], reads["identity_hits"],
                                                    reads["late_identity_fresh"]]}


def check_diagnostics(row, name):
    require(("proxy_errors" in row) == (name in ("nginx", "caddy")))
    for field, expected in (("engine_errors", path.ENGINE), ("proxy_errors", path.PROXY)):
        if field == "proxy_errors" and field not in row:
            continue
        errors = row[field]
        require(errors.keys() == expected.keys())
        require(all(integer(n) and n == 0 for n in errors.values()))


def parallelism(row, name, scheduling):
    if not scheduling or name == "nginx":
        require("parallelism" not in row)
    elif name == "caddy":
        require(type(row["parallelism"]) is int and row["parallelism"] == 1)
    else:
        require(name in inputs.SCHEDULING)
        value = 1 if name == "one" else 2
        data = row["parallelism"]
        require(data == {"automatic": 2, "selected": value, "final": value} and
                all(integer(v, 1) for v in data.values()))


def check_arm(arm, name, spec, plan):
    require(arm["name"] == name and arm["stage"] == "finished" and arm["status"] == "PASS")
    require(arm["cleanup"] == {"app": "absent", "shape": "absent"} and "error" not in arm)
    require(arm["guest"] == {"event": "end", "stage": "finished", "status": "PASS"})
    require(integer(arm["wall_ns"], 1))
    ready = arm["ready"]
    runner.check_ready(ready, plan)
    require(ready["host"]["starlette"] == "1.10.0")
    for key in ("before", "after"):
        shape = arm[key]
        require(shape == mixed.public_shape(shape))
        require(mixed.verify_shape(shape, path.ROLES[name], None, spec["seed"], key == "after"))
    row = arm["result"]
    require(integer(row["driver_ns"], 1) and row["driver_ns"] < arm["wall_ns"])
    if plan["mode"] == "probe":
        require(row["driver_ns"] <= 32_000_000_000)
    parallelism(row, name, plan["schema"] == SCHEDULER)
    check_diagnostics(row, name)
    leases = usage(name, row, spec["n"] + 4)
    data = {}
    for cell, profile in zip(row["cells"], study.expected(spec, name, "warm"), strict=True):
        values = reading(cell, profile, spec["n"], ready["calibration"]["ticks_per_second"])
        require(values is not None and cell["p99_ns"] is None)
        require((values["p95"] is None) == (plan["mode"] == "probe"))
        # Every request, including each prime, must traverse the delayed port.
        require(all(ns >= 45_000_000 for ns in cell["ttfb_ns"]))
        require(all(p["ttfb_ns"] >= 45_000_000 for p in cell["primes"]))
        data[profile["workload"]] = values
    require(sum(c["bracket_ns"] for c in row["cells"]) <= row["driver_ns"])
    floor = sum((cell["n"] + len(cell["primes"])) * cell["expected_bytes"] for cell in row["cells"])
    require(arm["after"]["counters"]["edge_to_client"]["bytes"] >= floor)
    return data, leases


def observation(block, spec, plan):
    require(block["number"] == spec["number"] and block["plan"] == ref.digest(plan))
    require(block["status"] == "complete" and "error" not in block and integer(block["wall_ns"], 1))
    require([a["name"] for a in block["arms"]] == spec["order"])
    arms, loss, leases = {}, {}, {}
    total = primed = throttles = usec = 0
    for arm in block["arms"]:
        name = arm["name"]
        arms[name], usage_counts = check_arm(arm, name, spec, plan)
        loss[name] = arm["after"]["observed_loss_percent"]
        if name in inputs.SCHEDULING:
            leases[name] = usage_counts
        elif name == study.WORKER:
            leases = usage_counts
        for cell in arm["result"]["cells"]:
            total += cell["successes"]
            primed += len(cell["primes"])
            throttles += cell["cgroup"]["nr_throttled"]
            usec += cell["cgroup"]["throttled_usec"]
    return {
        "number": block["number"], "arms": arms, "seed": spec["seed"], "loss": loss, "leases": leases,
        "successes": total, "primes": primed, "throttles": throttles, "throttled_usec": usec,
    }


def continue_trial(result):
    """Two preflight seeds can stop a trial for futility or harm, never qualify one."""
    require(result["schema"] == SCHEDULER and result["complete"] is True and not result["comparisons"])
    blocks = result["blocks"]
    require([b["seed"] for b in blocks] == list(path.SEEDS))
    samples = [b["arms"] for b in blocks]
    if not any(a["one"]["file_download"]["cpu"] <= 0.90 * a["auto"]["file_download"]["cpu"] or
               a["one"]["file_download"]["cpu"] <= 1.10 * a["nginx"]["file_download"]["cpu"] for a in samples):
        return False
    for case in ("file_download", "small_json"):
        comparisons = [(a["one"][case], a["auto"][case]) for a in samples]
        if all(x["throughput"] < 0.90 * y["throughput"] for x, y in comparisons):
            return False
        for key in ("cpu", "first_p50", "p50"):
            if all(x[key] > 1.10 * y[key] for x, y in comparisons):
                return False
    return True


def prerequisite(pre, pin, config):
    require(pre.is_absolute() and pre.resolve() == pre and pre.is_dir())
    probe = ref.load(pre / "plan.json.gz")
    require(probe["mode"] == "probe" and probe["inputs"] == config)
    verified = replay(pre)
    require(verified == ref.load(pre / "summary.json.gz") and ref.digest(verified) == pin)
    if probe["schema"] == SCHEDULER:
        require(continue_trial(verified))
    return {"plan": ref.digest(probe), "summary": pin, "platform": verified["platform"]}


def replay(folder, pre=None):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    probe = plan["mode"] == "probe"
    require(probe == (pre is None))
    if not probe:
        require(prerequisite(pre, plan["probe"]["summary"], plan["inputs"]) == plan["probe"])
    blocks = []
    host = None
    for spec in plan["schedule"]:
        block = ref.load(folder / f"block-{spec['number']:02d}.json.gz")
        blocks.append(observation(block, spec, plan))
        for arm in block["arms"]:
            current = runner.platform(arm["ready"])
            if host is None:
                host = current
            require(current == host)
    comparisons = {} if probe else screen.comparisons(blocks, pairs=pairs(plan["schema"]), count=path.BLOCKS)
    return {
        "schema": plan["schema"], "plan": ref.digest(plan), "release": "BLOCKED", "go_default": False,
        "platform": host, "complete": True, "successes": sum(b["successes"] for b in blocks),
        "primes": sum(b["primes"] for b in blocks), "blocks": blocks, "comparisons": comparisons,
    }
