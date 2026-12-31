"""Paired conventional confirmation on the original offline Mac host."""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import random
import tempfile
import time

import http3_delivery_protocols as study
import http3_delivery_screen as screen
from http3_static_cells import integer, require
from http3_delivery_screen import lab, ref
import run_http3_delivery_screen as controls
import stage_http3_artifacts as stage

SCHEMA = "app-engine.delivery-mac-confirmation.v1"
ARMS = ("nginx", "stock", "identity", "worker")
PAIRS = [("worker", name) for name in ARMS[:-1]] + [
    ("identity", "nginx"), ("stock", "nginx"), ("identity", "stock")]
BLOCKS = 20
N = 1024


def schedule():
    blocks = []
    for i in range(BLOCKS):
        order = [ARMS[(n + i) % 4] for n in (0, 1, 3, 2)]
        cells = lab.specs(("warm",))
        random.Random(controls.SEED + i + 1).shuffle(cells)
        blocks.append({"number": i + 1, "order": order, "cells": cells, "n": N})
    return blocks


def _bin(name, probe):
    # Both candidate arms execute the same file.
    require(name in ARMS)
    return ("probe-" if probe else "") + ("identity" if name == "worker" else name)


def inputs(root, client):
    env = lab.environment(client)
    archives, builds = {}, {}
    for revision in (env["source"], lab.server.REFERENCE):
        source = root / revision
        stage.archive(source, revision, lab.server.FILES)
        archives[revision] = ref.digest(stage.collect(source, lab.server.FILES))
    for name in ("stock", "identity"):
        for probe in (True, False):
            exe = _bin(name, probe)
            builds[exe] = lab.build(root / exe, env["source"], name, probe)
    return {"schema": SCHEMA, "environment": env, "reference": lab.server.REFERENCE, "archives": archives,
            "builds": builds, "nginx": controls.incumbent(), "schedule": schedule(), "release": "BLOCKED",
            "probes": [{"number": 0, "order": list(ARMS), "cells": lab.specs((mode,)), "n": 32}
                       for mode in ("warm", "fresh")]}


def check_plan(plan):
    require(plan["schema"] == SCHEMA and plan["schedule"] == schedule() and plan["release"] == "BLOCKED")
    require(plan["reference"] == lab.server.REFERENCE and plan["nginx"]["version"] == "1.31.7")
    require(plan["probes"] == [{"number": 0, "order": list(ARMS), "cells": lab.specs((mode,)), "n": 32}
                               for mode in ("warm", "fresh")])
    env = plan["environment"]
    require(env["go_default"] is False and env["tls"] == "hybrid-required" and env["network"] == "loopback")
    require(env["gates"] == ref.GATES and env["loss"] == 0 and env["client"]["sha256"] == lab.CLIENT_SHA)
    require(plan["archives"].keys() == {env["source"], plan["reference"]})
    require(len(plan["builds"]) == len({v["sha256"] for v in plan["builds"].values()}) == 4)
    for name in ("stock", "identity"):
        for probe in (True, False):
            tags = [*study.build_tags(name), *([lab.PROFILE] if probe else [])]
            require(plan["builds"][_bin(name, probe)]["tags"] == tags)


def check_arm(row, probe):
    name, cells = row["name"], row["cells"]
    require(name in ARMS and row["released"] is True and row["tcp_released"] == 2 and row["udp_rebound"] is False)
    require(row["stack"] == ["engine", "edge"] and ("workers" in row) == (name == "worker"))
    require(("counters" in row) == (name != "nginx"))
    if name != "nginx":
        totals = row["counters"]
        study.counters(ref.packed(totals), probe, name)
        require(lab.clean(totals))
    if not cells or not all(lab.complete(c) for c in cells):
        return False
    if name == "nginx":
        return True
    return check_transfer(row, probe)


def check_transfer(row, probe):
    name, cells, totals = row["name"], row["cells"], row["counters"]
    fresh = cells[0]["mode"] == "fresh"
    require(all(c["mode"] == cells[0]["mode"] for c in cells))
    n = sum(c["n"] + len(c["primes"]) for c in cells)
    files = sum(c["n"] + len(c["primes"]) for c in cells if c["workload"] != "small_json")
    leases = totals.get("private_reads", {"hits": 0, "dials": 0})
    if name in ("identity", "worker"):
        require(not leases.get("late_empty_fresh") and all(leases[k] == 0 for k in study.IDENTITY_FIELDS))
        require(leases["dials"] > 0 and leases["hits"] + leases["dials"] == files and (leases["hits"] == 0) == fresh)
    if name == "worker":
        require(study.checked_workers(row["workers"])["completed"] == files)
    if probe:
        size = sum(c["expected_bytes"] * (c["n"] + len(c["primes"])) for c in cells)
        study._meter(totals["delivery"], files, n, size, "stock" if name == "stock" else "both", leases)
    return True



def observation(block, spec, plan):
    require(block["plan"] == ref.digest(plan) and block["number"] == spec["number"])
    require([r["name"] for r in block["arms"]] == spec["order"] and "error" not in block)
    require(block["status"] in ("complete", "failed") and integer(block["wall_ns"], 1))
    calibration = block["calibration"]
    screen.frozen._calibration(calibration)
    probe = not spec["number"]
    readings, errors, successes, primes = {}, [], 0, 0
    for row in block["arms"]:
        name = row["name"]
        require(row["source"] == (plan["reference"] if name == "nginx" else plan["environment"]["source"]))
        require(row["accounted"] == check_arm(row, probe))
        metrics = readings[name] = {}
        for c, profile in zip(row["cells"], spec["cells"], strict=True):
            key = screen.cell_key(profile)
            primes += len(c["primes"]) - c["prime_errors"]
            successes += c["successes"]
            if probe:
                result = screen.timings(c, profile, spec["n"])
                require(result and screen.frozen._cpu(c, ("engine", "edge"), calibration))
            else:
                result = screen.observe(c, profile, N, calibration)
                if result:
                    result["p99"] = c["p99_ns"]
                    result["first_p99"] = screen.cells._stats(c["ttfb_ns"])["p99_ns"]
                    require(integer(result["p99"], 1) and integer(result["first_p99"], 1))
                else:
                    errors.append({"arm": name, "cell": key, "prime_errors": c["prime_errors"],
                                   "errors": c["errors"], "unissued": c["n"] - c["issued"]})
            metrics[key] = result
    require(block["status"] == ("failed" if errors else "complete"))
    return {"number": spec["number"], "arms": readings, "errors": errors, "successes": successes, "primes": primes}


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    probes = [observation(ref.load(folder / ("probe-" + mode + ".json.gz")), spec, plan)
              for mode, spec in zip(("warm", "fresh"), plan["probes"], strict=True)]
    blocks = [observation(ref.load(folder / f"block-{s['number']:02d}.json.gz"), s, plan) for s in plan["schedule"]]
    effects = screen.comparisons(blocks, pairs=PAIRS, count=BLOCKS,
                                 metrics_list=(*screen.METRICS, "first_p99", "p99"))
    return {"schema": SCHEMA, "plan": ref.digest(plan), "complete": not any(b["errors"] for b in blocks),
            "release": "BLOCKED", "go_default": False, "expected": 20 * 4 * 6 * 1024,
            "successes": sum(b["successes"] for b in blocks), "primes": sum(b["primes"] for b in blocks),
            "probe": {"successes": sum(b["successes"] for b in probes), "primes": sum(b["primes"] for b in probes)},
            "blocks": blocks, "comparisons": effects}


def run_block(plan, spec, attempt, root, client, block):
    clock = lab.Darwin()
    block["calibration"] = clock.calibrate()
    certs = attempt, lab.server.identity(attempt)
    block["certificate_sha256"] = stage.sha(attempt / "server.pem")
    probe = not spec["number"]
    for name in spec["order"]:
        conventional = name == "nginx"
        rev = plan["reference"] if conventional else plan["environment"]["source"]
        arm = {"name": name, "source": rev, "cells": []}
        block["arms"].append(arm)
        lab.launch(attempt / name, clock, client, root / _bin(name, probe), root / rev, certs, spec["cells"],
                   spec["n"], arm, probe, conventional)
        arm["accounted"] = check_arm(arm, probe)
        print(spec["number"], name, sum(c["successes"] for c in arm["cells"]), arm["accounted"], flush=True)
    controls.pins(plan, root, client)


def capture(plan, spec, output, root, client):
    number = spec["number"]
    filename = f"block-{number:02d}" if number else "probe-" + spec["cells"][0]["mode"]
    start = time.monotonic_ns()
    record = {"plan": ref.digest(plan), "number": number, "arms": [], "status": "incomplete",
              "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        with tempfile.TemporaryDirectory(dir=output) as folder:
            run_block(plan, spec, Path(folder), root, client, record)
        record["status"] = "complete" if all(a["accounted"] for a in record["arms"]) else "failed"
    except Exception as failure:
        record["error"] = type(failure).__name__
        raise
    finally:
        record["wall_ns"] = time.monotonic_ns() - start
        ref.save(output / (filename + ".json.gz"), record)
    return observation(record, spec, plan)


def run(output, client):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        root = Path(temp)
        plan = inputs(root, client)
        check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        print("Plan", ref.digest(plan), flush=True)
        for spec in plan["probes"]:
            require(not capture(plan, spec, output, root, client)["errors"])
        for spec in plan["schedule"]:
            require(not capture(plan, spec, output, root, client)["errors"])
    result = replay(output)
    ref.save(output / "summary.json.gz", result)
    print("Verified", result["successes"], "of", result["expected"], "plus", result["primes"], "primes")
    return result["complete"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    options = parser.parse_args()
    raise SystemExit(int(not run(options.output, options.client)))
