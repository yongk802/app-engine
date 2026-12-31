"""Balanced, uninstrumented conventional screen for the two private delivery changes."""
from __future__ import annotations

import argparse
import datetime
import os
from pathlib import Path
import random
import subprocess
import tempfile
import time

from http3_static_cells import require
from http3_static_cpu import Darwin
import http3_static_server as server
import run_http3_delivery_profile as lab
import run_http3_static_reference as ref
import stage_http3_artifacts as stage

SCHEMA = "app-engine.delivery-screen.v1"
ARMS = ("nginx", "stock", "batch", "lease", "both")
N = 256
BLOCKS = 10
SEED = 20261222


def order(index):
    """Odd Williams design. Balance position and directed adjacent pairs."""
    require(type(index) is int and 1 <= index <= BLOCKS)
    shift = (index - 1) // 2
    arms = [ARMS[(value + shift) % 5] for value in (0, 1, 4, 2, 3)]
    return arms if index % 2 else arms[::-1]


def schedule():
    result = []
    for number in range(1, BLOCKS + 1):
        cells = lab.specs(("warm",))
        random.Random(SEED + number).shuffle(cells)
        result.append({"number": number, "order": order(number), "cells": cells})
    return result


def incumbent():
    nginx = ref.NGINX.resolve(strict=True)
    require(nginx.is_relative_to(Path("/opt/homebrew")) and os.access(nginx, os.X_OK))
    version = subprocess.run([nginx, "-V"], check=True, capture_output=True, env={"LC_ALL": "C"}, timeout=5)
    require(b"nginx/1.31.7" in version.stderr and b"--with-http_v2_module" in version.stderr
            and b"--with-http_ssl_module" in version.stderr)
    return {"version": "1.31.7", "sha256": stage.sha(nginx), "libraries": stage.libraries(nginx)}


def inputs(root, client):
    env = lab.environment(client)
    archives = {}
    for revision in (env["source"], server.REFERENCE):
        source = root / revision
        stage.archive(source, revision, server.FILES)
        archives[revision] = ref.digest(stage.collect(source, server.FILES))
    builds = {name: lab.build(root / name, env["source"], name, False) for name in ARMS if name != "nginx"}
    return {"schema": SCHEMA, "environment": env, "reference": server.REFERENCE, "archives": archives,
            "builds": builds, "nginx": incumbent(), "schedule": schedule(), "n": N, "release": "BLOCKED",
            "paired": {"seed": SEED, "resamples": 10000, "estimand": "median of paired ratios"}}


def pins(plan, root, client):
    require(plan["environment"] == lab.environment(client) and plan["nginx"] == incumbent())
    for revision, digest in plan["archives"].items():
        require(ref.digest(stage.collect(root / revision, server.FILES)) == digest)
    for name, build in plan["builds"].items():
        lab.ref.pinned(root / name, build["sha256"])


def accounting(arm):
    name = arm["name"]
    if name != "nginx":
        counts = arm["counters"]
        require(lab.clean(counts) and "delivery" not in counts)
        if lab.LEASE in lab.BUILDS[name]:
            used = counts["private_reads"]
            files = [x for x in arm["cells"] if x["workload"] != "small_json"]
            attempts = sum(x["issued"] + len(x["primes"]) for x in files)
            if used["hits"] + used["dials"] != attempts:
                return False
            if any(x["mode"] == "warm" for x in files) != bool(used["hits"]):
                return False
    return bool(arm["cells"]) and all(lab.complete(x) for x in arm["cells"])


def run_block(plan, spec, attempt, root, client, block):
    clock = Darwin()
    block["calibration"] = clock.calibrate()
    certs = attempt, server.identity(attempt)
    block["certificate_sha256"] = stage.sha(attempt / "server.pem")
    for name in spec["order"]:
        conventional = name == "nginx"
        rev = plan["reference"] if conventional else plan["environment"]["source"]
        arm = {"name": name, "source": rev, "cells": []}
        block["arms"].append(arm)
        lab.launch(attempt / name, clock, client, root / name, root / rev, certs, spec["cells"],
                   plan["n"], arm, False, conventional)
        arm["accounted"] = accounting(arm)
        print(spec["number"], name, sum(x["successes"] for x in arm["cells"]), arm["accounted"], flush=True)
    pins(plan, root, client)


def capture(plan, spec, output, root, client):
    start = time.monotonic_ns()
    number = spec["number"]
    record = {"schema": SCHEMA, "registration_sha256": ref.digest(plan), "number": number,
              "status": "stopped", "arms": [], "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        with tempfile.TemporaryDirectory(dir=output) as folder:
            run_block(plan, spec, Path(folder), root, client, record)
        record["status"] = "complete" if all(a["accounted"] for a in record["arms"]) else "failed"
    except Exception as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["wall_ns"] = time.monotonic_ns() - start
        ref.save(output / f"block-{number:02d}.json.gz", record)
    return record["status"] == "complete"


def run(output, client):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        root = Path(temp)
        plan = inputs(root, client)
        ref.save(output / "plan.json.gz", plan)
        print("Registration", ref.digest(plan), flush=True)
        results = [capture(plan, spec, output, root, client) for spec in plan["schedule"]]
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    raise SystemExit(int(not run(options.output, options.client)))
