"""Replay the isolated Linux CPU placement experiment offline."""
from __future__ import annotations

import http3_delivery_path as proof
from http3_delivery_path import path, ref, runner, screen
from http3_static_cells import integer, require

SCHEMA = "app-engine.delivery-placement.v1"
CONTROLS = "app-engine.delivery-placement-controls.v1"
SHARED, SPLIT = "shared", "split"
# Each factor balances against seed, body order and the other factor.
SPLIT_FIRST = "1101010011010100"
EDGE_FIRST_CPU = "0110011001101100"


def schedule(*, controls=False):
    rows = []
    for mode in ("probe", "timing"):
        for i, spec in enumerate(path.schedule(mode, scheduling=True)):
            lead = bool(i) if mode == "probe" else SPLIT_FIRST[i] == "1"
            first = not i if mode == "probe" else EDGE_FIRST_CPU[i] == "1"
            order = [SPLIT, SHARED] if lead else [SHARED, SPLIT]
            if controls:
                # One occurrence of each order, each seed/body combination and
                # each position for all four arms. Only one Go binary is used.
                if spec["number"] not in (1, 2, 7, 8):
                    continue
                first = not i if mode == "probe" else i in (0, 1)
                aliases = {"one": SHARED, "auto": SPLIT}
                order = [aliases.get(n, n) for n in spec["order"]]
            rows.append({"index": len(rows) + 1, "spec": spec, "mode": mode, "order": order,
                         "assigned": "first" if first else "second"})
    return rows


def check_plan(plan):
    require(plan["schema"] in (SCHEMA, CONTROLS))
    require(plan["schedule"] == schedule(controls=plan["schema"] == CONTROLS))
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


def identity(candidate, cfg, item):
    require(candidate in item["order"])
    if candidate in ("nginx", "caddy"):
        return candidate, cfg[candidate], None
    require(candidate in (SHARED, SPLIT))
    return "one", cfg["builds"]["one"]["sha256"], item["assigned"] if candidate == SPLIT else SHARED


def check_arm(arm, candidate, base, item, platform):
    require(candidate in item["order"] and arm["variant"] == candidate and "observation" not in arm)
    role, binary, assignment = identity(candidate, base["inputs"], item)
    require(arm["binary"] == binary)
    values, _ = proof.check_arm(arm, role, item["spec"], context(base, item, platform))
    if platform is not None:
        require(runner.platform(arm["ready"]) == platform)
    require(("placement" in arm["result"]) == (assignment is not None))
    if assignment is not None:
        check_placement(arm["result"]["placement"], assignment, arm["ready"]["host"]["server_cpus"])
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
    controls = plan["schema"] == CONTROLS
    require(len(timing) == (4 if controls else 16))
    pairs = [(SPLIT, SHARED)]
    if controls:
        pairs.extend((v, p) for v in (SHARED, SPLIT) for p in ("nginx", "caddy"))
    comparison = screen.comparisons(timing, pairs=pairs, count=len(timing))
    return {"schema": plan["schema"], "release": "BLOCKED", "go_default": False, "plan": ref.digest(plan),
            "blocks": timing, "platform": platform, "comparisons": comparison,
            "successes": sum(len(b["arms"]) * 400 for b in timing),
            "primes": sum(len(b["arms"]) * 8 for b in timing)}
