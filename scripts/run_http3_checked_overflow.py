"""Matched cost of keeping the private file checks at 16 clients."""
from __future__ import annotations

import argparse
import datetime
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
WORKER = "app_engine/http3_file_worker.py"
BLOCKS = 12


def schedule():
    specs = []
    for i in range(BLOCKS + 1):
        cells = [s | {"workers": 16} for s in trial.cases("warm") if s["protocol"] in ("h2", "h3")]
        random.Random(study.SEED + i).shuffle(cells)
        specs.append({"number": i, "n": 256 if i else 32, "cells": cells,
                      "order": TREATMENTS[::-1] if i and i % 2 == 0 else TREATMENTS[:]})
    return specs


def archives(root, current):
    old, new = [stage.collect(root / rev, lab.server.FILES) for rev in (EARLIER, current)]
    require(old.keys() == new.keys() and {k for k in old if old[k] != new[k]} == {WORKER})
    return {k: {"archive": ref.digest(v), "worker": v[WORKER]} for k, v in zip(TREATMENTS, (old, new))}


def inputs(root, client):
    env = lab.environment(client)
    source = env["source"]
    stage.run("git", "merge-base", "--is-ancestor", EARLIER, source)
    for rev in (EARLIER, source):
        stage.archive(root / rev, rev, lab.server.FILES)
    return {"schema": SCHEMA, "environment": env, "earlier": EARLIER, "release": "BLOCKED",
            "advertise": False, "udp": True, "schedule": schedule(),
            "archives": archives(root, source), "builds": {"two": trial.edge(root, "two", source),
                                                           "driver": trial.cost.build(root, "driver", source)}}


def check_plan(plan):
    env, builds = plan["environment"], plan["builds"]
    require(plan["schema"] == SCHEMA and plan["release"] == "BLOCKED" and plan["earlier"] == EARLIER)
    require(plan["advertise"] is False and plan["udp"] is True and env["host"]["cores"] == 16)
    require(plan["schedule"] == schedule() and env["go_default"] is False and env["tls"] == "hybrid-required")
    require(env["loss"] == 0 and env["network"] == "loopback" and env["gates"] == ref.GATES)
    require(env["client"]["sha256"] == lab.CLIENT_SHA and env["toolchain"] == "go1.27.5")
    require(env["quic_go"] == stage.QUIC[2] and re.fullmatch("[a-f0-9]{40}", env["source"]))
    require(builds.keys() == {"two", "driver"} and builds["driver"]["tags"] == ["appengine_cellh3"])
    require(len({v["sha256"] for v in builds.values()}) == 2 and env["source"] != EARLIER)
    require(all(re.fullmatch("[a-f0-9]{64}", v["sha256"]) for v in builds.values()))
    require(builds["two"]["tags"] == trial.TAGS and builds["two"]["option"] == "2")
    require(plan["archives"].keys() == set(TREATMENTS))
    for key in ("archive", "worker"):
        digests = {v[key] for v in plan["archives"].values()}
        require(len(digests) == 2 and all(re.fullmatch("[a-f0-9]{64}", v) for v in digests))


def pins(plan, root, client):
    env = lab.environment(client)
    require(env == plan["environment"] and plan["archives"] == archives(root, env["source"]))
    for name, data in plan["builds"].items():
        ref.pinned(root / name, data["sha256"])


def accounting(arm):
    name = arm["treatment"]
    require(name in TREATMENTS and arm["label"] == "two")
    trial.accounting(arm, stress=True)
    report = arm["workers"]
    require(report["fallback"] > 0 and (study.SHARED <= report.keys()) == (name == "checked"))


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
                require(data and c["p99_ns"] is None)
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
    result = screen.comparisons(blocks, pairs=[("checked", "ordinary")], count=BLOCKS, metrics_list=trial.METRICS)
    return {"schema": SCHEMA, "plan": ref.digest(plan), "release": "BLOCKED", "go_default": False, "complete": True,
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
                rev = EARLIER if name == "ordinary" else plan["environment"]["source"]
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
