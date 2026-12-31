"""Matched cost of keeping the private file checks at 16 clients."""
from __future__ import annotations

import argparse
import datetime
from itertools import permutations
from pathlib import Path
import random
import re
import shutil
import tempfile
import time

import run_http3_delivery_scheduling as trial
from run_http3_delivery_scheduling import DELIVERY_WIRE, integer, lab, ref, require, screen, stage, study

EARLIER = "baf045383ab2cd96d788372dd75bb433c947c3d9"
SCHEMA = "app-engine.checked-overflow.v1"
TREATMENTS = ["ordinary", "checked"]
FIRST_CHECKED = "50e9772196ad2e91570507820120fd0373b2e004"
QUEUE_SCHEMA = "app-engine.checked-overflow.v2"
THREE = ["ordinary", "per_pull", "checked"]
WORKER = "app_engine/http3_file_worker.py"
BLOCKS = 12


SHIELDED = "133a5d6bbc1bc7a4455ab6a62cc4ebd3f667b38c"
HANDOFF_SCHEMA = "app-engine.checked-overflow.v3"
REOPEN = "5548a4aeae6cc8841cd0958ff0c41c45b08f9e40"
HANDLE_SCHEMA = "app-engine.checked-overflow.v4"
DELAYED = "92d85575b0d00b34d6fc3f04ff69aba4dcca9606"
READY_SCHEMA = "app-engine.checked-overflow.v5"
IMMEDIATE = "84ab90d7282ced4bcf244adb2ecb2209c95f053d"
FAIR_SCHEMA = "app-engine.checked-overflow.v6"
PARALLEL = "f79c0f1de8f13d52d922a2658b324b748de47667"
BURST_SCHEMA = "app-engine.checked-overflow.v7"
CONFIRM_SCHEMA = "app-engine.checked-overflow.v8"
CURRENT = CONFIRM_SCHEMA
CONFIRM_METRICS = ("throughput", "cpu", "first_p95", "first_p99", "p95", "p99")
CONFIRM_ARCHIVES = {
    "ordinary": "aed8afb43bf3c2f7c4db6fb6d9a06b50f6e219a22c51e411b669d3cfc6210449",
    "checked": "2e997c19eda6ee11d0f2056357af8fdb1fddb416a16694f0724ec8961c9b9e3e",
}
CONTROLS = {
    SCHEMA: {},
    QUEUE_SCHEMA: {"per_pull": FIRST_CHECKED},
    HANDOFF_SCHEMA: {"shielded": SHIELDED},
    HANDLE_SCHEMA: {"reopen": REOPEN},
    READY_SCHEMA: {"delayed": DELAYED},
    FAIR_SCHEMA: {"immediate": IMMEDIATE},
    BURST_SCHEMA: {"parallel": PARALLEL},
    CONFIRM_SCHEMA: {},
}


def revisions(current, schema):
    require(schema in CONTROLS)
    return {"ordinary": EARLIER, **CONTROLS[schema], "checked": current}


def schedule(schema=SCHEMA):
    choices = list(revisions(None, schema))
    orders = list(permutations(choices))
    specs = []
    blocks, count = (20, 1024) if schema == CONFIRM_SCHEMA else (BLOCKS, 256)
    for i in range(blocks + 1):
        cells = [s | {"workers": 16} for s in trial.cases("warm") if s["protocol"] in ("h2", "h3")]
        random.Random(study.SEED + i).shuffle(cells)
        order = list(orders[(i - 1) % len(orders)]) if i else choices
        specs.append({"number": i, "n": count if i else 32, "cells": cells, "order": order})
    return specs


def archives(root, current, *, schema=SCHEMA):
    trees = {k: stage.collect(root / rev, lab.server.FILES) for k, rev in revisions(current, schema).items()}
    old = trees["ordinary"]
    for key, other in trees.items():
        if key != "ordinary":
            require(old.keys() == other.keys() and {k for k in old if old[k] != other[k]} == {WORKER})
    require(len({tree[WORKER] for tree in trees.values()}) == len(trees))
    return {k: {"archive": ref.digest(v), "worker": v[WORKER]} for k, v in trees.items()}


def inputs(root, client):
    env = lab.environment(client)
    source = env["source"]
    for rev in revisions(source, CURRENT).values():
        stage.run("git", "merge-base", "--is-ancestor", rev, source)
        stage.archive(root / rev, rev, lab.server.FILES)
    return {"schema": CURRENT, "environment": env, "earlier": EARLIER, "release": "BLOCKED",
            "advertise": False, "udp": True, "schedule": schedule(CURRENT), **CONTROLS[CURRENT],
            "archives": archives(root, source, schema=CURRENT),
            "builds": {"two": trial.edge(root, "two", source), "driver": trial.cost.build(root, "driver", source)}}


def check_plan(plan):
    env, builds = plan["environment"], plan["builds"]
    schema = plan["schema"]
    require(schema in CONTROLS and plan["release"] == "BLOCKED" and plan["earlier"] == EARLIER)
    require(plan.get("first_checked") == (FIRST_CHECKED if schema == QUEUE_SCHEMA else None))
    for version, controls in CONTROLS.items():
        if version != QUEUE_SCHEMA:
            for key, commit in controls.items():
                require(plan.get(key) == (commit if schema == version else None))
    require(env["source"] not in CONTROLS[schema].values())
    require(plan["advertise"] is False and plan["udp"] is True and env["host"]["cores"] == 16)
    require(plan["schedule"] == schedule(schema) and env["go_default"] is False and env["tls"] == "hybrid-required")
    require(env["loss"] == 0 and env["network"] == "loopback" and env["gates"] == ref.GATES)
    require(env["client"]["sha256"] == lab.CLIENT_SHA and env["toolchain"] == "go1.27.5")
    require(env["quic_go"] == stage.QUIC[2] and re.fullmatch("[a-f0-9]{40}", env["source"]))
    require(builds.keys() == {"two", "driver"} and builds["driver"]["tags"] == ["appengine_cellh3"])
    require(len({v["sha256"] for v in builds.values()}) == 2 and env["source"] != EARLIER)
    require(all(re.fullmatch("[a-f0-9]{64}", v["sha256"]) for v in builds.values()))
    require(builds["two"]["tags"] == trial.TAGS and builds["two"]["option"] == "2")
    expected = set(revisions(env["source"], schema))
    require(plan["archives"].keys() == expected)
    if schema == CONFIRM_SCHEMA:
        require({k: v["archive"] for k, v in plan["archives"].items()} == CONFIRM_ARCHIVES)
    for key in ("archive", "worker"):
        digests = {v[key] for v in plan["archives"].values()}
        require(len(digests) == len(expected) and all(re.fullmatch("[a-f0-9]{64}", v) for v in digests))


def pins(plan, root, client):
    env = lab.environment(client)
    require(env == plan["environment"] and plan["archives"] == archives(root, env["source"], schema=plan["schema"]))
    for name, data in plan["builds"].items():
        ref.pinned(root / name, data["sha256"])


def accounting(arm):
    name = arm["treatment"]
    require((name in TREATMENTS or any(name in group for group in CONTROLS.values())) and arm["label"] == "two")
    trial.accounting(arm, stress=True)
    report = arm["workers"]
    require(report["fallback"] > 0 and (study.SHARED <= report.keys()) == (name != "ordinary"))


def observation(block, spec, plan):
    require(block["plan"] == ref.digest(plan) and block["number"] == spec["number"])
    require(block["status"] == "complete" and integer(block["wall_ns"], 1) and "error" not in block)
    require([a["treatment"] for a in block["arms"]] == spec["order"])
    require(re.fullmatch("[0-9a-f]{64}", block["certificate_sha256"]))
    calibration = block["calibration"]
    screen.frozen._calibration(calibration)
    values, total, primes = {}, 0, 0
    for arm in block["arms"]:
        accounting(arm)
        metrics = values[arm["treatment"]] = {}
        for c, profile in zip(arm["cells"], spec["cells"], strict=True):
            if spec["number"]:
                data = screen.observe(c, profile, spec["n"], calibration, wire=DELIVERY_WIRE)
                require(data)
                if plan["schema"] == CONFIRM_SCHEMA:
                    data["p99"] = c["p99_ns"]
                    data["first_p99"] = screen.cells._stats(c["ttfb_ns"])["p99_ns"]
                    require(all(data[k] > 0 for k in CONFIRM_METRICS))
                else:
                    require(c["p99_ns"] is None)
                metrics[screen.cell_key(profile)] = data
            else:
                require(screen.timings(c, profile, spec["n"], wire=DELIVERY_WIRE))
                require(screen.frozen._cpu(c, ("engine", "edge"), calibration) > 0)
            total += c["successes"]
            primes += len(c["primes"])
    return {"number": spec["number"], "arms": values, "successes": total, "primes": primes}


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    blocks, certs = [], set()
    for spec in plan["schedule"]:
        block = ref.load(folder / trial.filename(spec))
        require(block["certificate_sha256"] not in certs)
        certs.add(block["certificate_sha256"])
        blocks.append(observation(block, spec, plan))
    probe = blocks.pop(0)
    pairs = [("checked", "ordinary")]
    for control in CONTROLS[plan["schema"]]:
        pairs += [("checked", control), (control, "ordinary")]
    confirm = plan["schema"] == CONFIRM_SCHEMA
    result = screen.comparisons(blocks, pairs=pairs, count=20 if confirm else BLOCKS,
                                metrics_list=CONFIRM_METRICS if confirm else trial.METRICS)
    return {"schema": plan["schema"], "plan": ref.digest(plan), "release": "BLOCKED", "go_default": False, "complete": True,
            "successes": sum(b["successes"] for b in blocks), "primes": sum(b["primes"] for b in blocks),
            "probe": {k: probe[k] for k in ("successes", "primes")}, "blocks": blocks, "comparisons": result}


def capture(plan, spec, root, output, client):
    start = time.monotonic_ns()
    block = {"plan": ref.digest(plan), "number": spec["number"], "arms": [], "status": "incomplete",
             "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        clock = lab.Darwin()
        block["calibration"] = clock.calibrate()
        with tempfile.TemporaryDirectory(dir=output) as temp:
            certs = Path(temp)
            context = lab.server.identity(certs)
            block["certificate_sha256"] = stage.sha(certs / "server.pem")
            for name in spec["order"]:
                arm = {"name": study.WORKER, "label": "two", "treatment": name, "cells": []}
                block["arms"].append(arm)
                folder = certs / name
                folder.mkdir(mode=0o700)
                for file in ("ca.pem", "server.pem", "server.key"):
                    shutil.copy(certs / file, folder / file)
                rev = revisions(plan["environment"]["source"], plan["schema"])[name]
                trial.launch(arm, spec, root / rev, root, folder, context, clock, client, stress=True)
                accounting(arm)
                print(spec["number"], name, sum(c["successes"] for c in arm["cells"]),
                      "overflow", arm["workers"]["fallback"], flush=True)
        pins(plan, root, client)
        block.update(status="complete", wall_ns=time.monotonic_ns() - start)
        observation(block, spec, plan)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        block.update(error=type(error).__name__, status="stopped")
        raise
    finally:
        block.setdefault("wall_ns", time.monotonic_ns() - start)
        ref.save(output / trial.filename(spec), block)


def run(output, client):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        root = Path(temp)
        plan = inputs(root, client)
        check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        for spec in plan["schedule"]:
            capture(plan, spec, root, output, client)
    results = replay(output)
    ref.save(output / "summary.json.gz", results)
    print("Verified", results["successes"], "plus", results["primes"], "primes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    options = parser.parse_args()
    run(options.output, options.client)
