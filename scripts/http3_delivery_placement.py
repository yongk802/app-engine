"""Replay the isolated Linux CPU placement experiment offline."""
from __future__ import annotations

import http3_delivery_path as proof
from http3_delivery_path import path, ref, runner, screen
from http3_static_cells import integer, require

SCHEMA = "app-engine.delivery-placement.v1"
SHARED, SPLIT = "shared", "split"
# Each factor balances against seed, body order and the other factor.
SPLIT_FIRST = "1101010011010100"
EDGE_FIRST_CPU = "0110011001101100"


def schedule():
    rows = []
    for mode in ("probe", "timing"):
        for i, spec in enumerate(path.schedule(mode, scheduling=True)):
            lead = bool(i) if mode == "probe" else SPLIT_FIRST[i] == "1"
            first = not i if mode == "probe" else EDGE_FIRST_CPU[i] == "1"
            order = [SPLIT, SHARED] if lead else [SHARED, SPLIT]
            rows.append({"index": len(rows) + 1, "spec": spec, "mode": mode, "order": order,
                         "assigned": "first" if first else "second"})
    return rows


def check_plan(plan):
    require(plan["schema"] == SCHEMA and plan["schedule"] == schedule())
    require(plan["release"] == "BLOCKED" and plan["go_default"] is False)
    proof.check_plan(plan["base"])
    require(plan["base"]["schema"] == proof.SCHEDULER and plan["base"]["mode"] == "probe")


def context(base, item, platform):
    if item["mode"] == "probe":
        return base
    require(platform is not None)
    return base | {"mode": "timing", "probe": {"platform": platform}}


def check_placement(info, expected, cpus):
    require(set(info) == {"mode", "original", "start", "end"} and info["mode"] == expected)
    for phase in ("original", "start", "end"):
        masks = path.masks(SHARED if phase == "original" else expected, cpus)
        require(info[phase].keys() == masks.keys())
        for name, record in info[phase].items():
            require(set(record) == {"cpus", "threads"} and record["cpus"] == masks[name])
            require(all(integer(v) for v in record["cpus"]) and integer(record["threads"], 1))
            require(record["threads"] <= 128)


def check_arm(arm, candidate, base, item, platform):
    require(candidate in item["order"] and arm["variant"] == candidate and "observation" not in arm)
    require(arm["binary"] == base["inputs"]["builds"]["one"]["sha256"])
    values, _ = proof.check_arm(arm, "one", item["spec"], context(base, item, platform))
    if platform is not None:
        require(runner.platform(arm["ready"]) == platform)
    check_placement(arm["result"]["placement"], item["assigned"] if candidate == SPLIT else SHARED,
                    arm["ready"]["host"]["server_cpus"])
    return values


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    platform = None
    timing = []
    for item in plan["schedule"]:
        index = item["index"]
        block = ref.load(folder / f"block-{index:02d}.json.gz")
        require(block["status"] == "complete" and "error" not in block)
        require(block["index"] == index and block["plan"] == ref.digest(plan) and block["mode"] == item["mode"])
        arms = {}
        for name, arm in zip(item["order"], block["arms"], strict=True):
            arms[name] = check_arm(arm, name, plan["base"], item, platform)
            if platform is None:
                platform = runner.platform(arm["ready"])
        if item["mode"] == "timing":
            timing.append({"index": index, "arms": arms, "seed": item["spec"]["seed"], "assigned": item["assigned"]})
    require(len(timing) == 16)
    comparison = screen.comparisons(timing, pairs=[(SPLIT, SHARED)], count=16)
    return {"schema": SCHEMA, "release": "BLOCKED", "go_default": False, "plan": ref.digest(plan),
            "blocks": timing, "platform": platform, "comparisons": comparison,
            "successes": sum(len(b["arms"]) * 400 for b in timing),
            "primes": sum(len(b["arms"]) * 8 for b in timing)}
