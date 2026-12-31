"""Screen edge scheduling on the same private H1, H2 and H3 delivery candidate."""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import random
import re
import tempfile
import time

import http3_delivery_protocols as study
import http3_delivery_screen as screen
from http3_delivery_screen import lab, ref
import http3_static_cells as cells
from http3_static_cells import DELIVERY_WIRE, integer, require
import run_http3_delivery_cost as cost
import stage_http3_artifacts as stage

SCHEMA = "app-engine.delivery-scheduling.v1"
TAG = "appengine_schedtrial"
TAGS = [*study.build_tags(study.WORKER), TAG]
OPTIONS = {"auto": "auto", "one": "1", "two": "2", "four": "4"}
ARMS = tuple(OPTIONS)
BLOCKS = 12
N = 256
PAIRS = [(name, "auto") for name in ARMS[1:]]
METRICS = ("throughput", "cpu", "first_p95", "p95")
PROTOCOLS = ("h1", "h2", "h3")


def cases(mode, tasks=cells.WORKLOADS):
    return [dict(protocol=p, workload=w, mode=mode, workers=4) for p in PROTOCOLS for w in tasks]


def probes():
    return [dict(number=0, order=list(ARMS), cells=cases(mode), n=32) for mode in ("warm", "fresh")]


def schedule():
    blocks = []
    for i in range(BLOCKS):
        order = [ARMS[(n + i) % 4] for n in (0, 1, 3, 2)]
        profiles = cases("warm") + cases("fresh", ["small_json"])
        random.Random(study.SEED + i + 1).shuffle(profiles)
        blocks.append(dict(number=i + 1, order=order, cells=profiles, n=N))
    return blocks


def edge(root, name, source, *, audit=False):
    binary = root / name
    require(name in ARMS and not binary.exists())
    tags = "-tags=" + ",".join(TAGS)
    setting = ("audit-" if audit else "") + OPTIONS[name]
    option = "-ldflags=-X=main.studyProcs=" + setting
    stage.run("go", "build", "-p", "1", "-mod=readonly", "-trimpath", tags, option, "-o", binary, ".",
              cwd=stage.ROOT / "scripts/http3-edge", directory=root, seconds=240)
    info = stage.run("go", "version", "-m", binary)
    stage.build_info(info, source, "darwin", "arm64")
    flags = [line.split()[1] for line in info.splitlines()[1:] if line.split()[0] == "build"]
    require("-trimpath=true" in flags and [v for v in flags if v.startswith("-tags=")] == [tags])
    return {"tags": TAGS, "option": setting, "sha256": stage.sha(binary)}


def inputs(root, client):
    env = lab.environment(client)
    src = env["source"]
    stage.archive(root / src, src, lab.server.FILES)
    builds = {name: edge(root, name, src) for name in ARMS}
    builds["driver"] = cost.build(root, "driver", src)
    return {"schema": SCHEMA, "environment": env, "schedule": schedule(), "probes": probes(),
            "archive": ref.digest(stage.collect(root / src, lab.server.FILES)), "builds": builds,
            "release": "BLOCKED", "advertise": False, "udp": True}


def check_plan(plan):
    env = plan["environment"]
    require(plan["schema"] == SCHEMA and plan["schedule"] == schedule() and plan["probes"] == probes())
    require(plan["release"] == "BLOCKED" and plan["advertise"] is False and plan["udp"] is True)
    require(env["go_default"] is False and env["tls"] == "hybrid-required" and env["host"]["cores"] == 16)
    require(env["client"]["sha256"] == lab.CLIENT_SHA and env["gates"] == ref.GATES)
    require(env["toolchain"] == "go1.27.5" and env["quic_go"] == stage.QUIC[2])
    require(env["network"] == "loopback" and env["loss"] == 0 and re.fullmatch("[a-f0-9]{40}", env["source"]))
    builds = plan["builds"]
    require(builds.keys() == {*ARMS, "driver"} and len({v["sha256"] for v in builds.values()}) == len(builds))
    require(all(re.fullmatch("[a-f0-9]{64}", v["sha256"]) for v in builds.values()))
    require(builds["driver"]["tags"] == ["appengine_cellh3"])
    for name in ARMS:
        require(builds[name]["tags"] == TAGS and builds[name]["option"] == OPTIONS[name])


def pins(plan, root, client):
    src = plan["environment"]["source"]
    require(lab.environment(client) == plan["environment"])
    require(ref.digest(stage.collect(root / src, lab.server.FILES)) == plan["archive"])
    for name, build in plan["builds"].items():
        ref.pinned(root / name, build["sha256"])


def parallelism(report, name):
    selected = 16 if name == "auto" else int(OPTIONS[name])
    require(report == {"automatic": 16, "selected": selected, "final": selected})
    require(all(integer(n, 1) for n in report.values()))
    return report


def read_parallelism(folder, name, *, filename="owner.log"):
    require(filename in ("owner.log", "fixture.log"))
    path = folder / filename
    prefix = b"app-engine edge scheduling "
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 32 << 20)
    with path.open("rb") as stream:
        row, = (s[len(prefix):] for s in stream if s.startswith(prefix))
    return parallelism(cells.decode(row, 256), name)


def saturated_workers(workers, expected):
    """Only for a separate 16-client series exceeding the eight-worker capacity."""
    report = study.worker_snapshot(workers)
    require(report["limit"] == 8 and report["chunk"] == 65536 and 0 < report["peak"] <= 8)
    require(not report["fallback"] or report["peak"] == 8)
    require(report["admitted"] == report["completed"] > 0)
    require(report["completed"] + report["fallback"] == expected)
    if study.SHARED <= report.keys():
        require(0 < report["shared_peak"] <= min(56, report["fallback"]))
        require(report["shared_completed"] == report["fallback"])
        require(report["shared_active"] == report["shared_failed"] == report["shared_refused"] == 0)
    require(not any(report[k] for k in ("active", "failed", "failed_before_eof", "failed_at_terminal")))


def accounting(arm, *, stress=False):
    require(arm["name"] == study.WORKER and arm["released"] is True and arm["udp_rebound"] is True)
    require(arm["stack"] == ["engine", "edge"] and arm["tcp_released"] == 2)
    parallelism(arm["parallelism"], arm["label"])
    totals = study.counters(ref.packed(arm["counters"]), False, study.WORKER)
    require(lab.clean(totals))
    leases = totals["private_reads"]
    rows = arm["cells"]
    files = sum(c["n"] + len(c["primes"]) for c in rows if c["workload"] != "small_json")
    h3_files = sum(c["n"] + len(c["primes"]) for c in rows
                   if c["workload"] != "small_json" and c["protocol"] == "h3")
    identities = sum(c["n"] + len(c["primes"]) for c in rows
                     if c["workload"] == "small_json" and c["protocol"] == "h3")
    late = leases.get("late_empty_fresh", 0)
    require(late <= h3_files)
    hits = leases["hits"] - leases["identity_hits"]
    dials = leases["dials"] - leases["identity_dials"]
    require(dials > 0 and hits >= 0 and dials + hits + late == files)
    require(leases["identity_dials"] > 0 and sum(leases[k] for k in study.IDENTITY_FIELDS) == identities)
    fresh = all(c["mode"] == "fresh" for c in rows)
    require((hits == 0) == fresh and (leases["identity_hits"] == 0) == fresh)
    if stress:
        require(all(c["workers"] == 16 for c in rows))
        saturated_workers(arm["workers"], files - late)
    else:
        require(study.checked_workers(arm["workers"])["completed"] == files - late)


def observation(block, spec, plan):
    require(block["plan"] == ref.digest(plan) and block["number"] == spec["number"])
    require(block["status"] == "complete" and "error" not in block and integer(block["wall_ns"], 1))
    require([a["label"] for a in block["arms"]] == spec["order"])
    require(re.fullmatch("[a-f0-9]{64}", block["certificate_sha256"]))
    calibration = block["calibration"]
    screen.frozen._calibration(calibration)
    readings, successes, primes = {}, 0, 0
    for arm in block["arms"]:
        accounting(arm)
        metrics = readings[arm["label"]] = {}
        for c, profile in zip(arm["cells"], spec["cells"], strict=True):
            if spec["number"]:
                result = screen.observe(c, profile, spec["n"], calibration, wire=DELIVERY_WIRE)
                require(result and result["first_p95"] and c["p99_ns"] is None)
                metrics[screen.cell_key(profile)] = result
            else:
                require(screen.timings(c, profile, spec["n"], wire=DELIVERY_WIRE))
                require(screen.frozen._cpu(c, ("engine", "edge"), calibration) > 0)
            successes += c["successes"]
            primes += len(c["primes"])
    return {"number": spec["number"], "arms": readings, "successes": successes, "primes": primes}


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    preflight, blocks, certs = [], [], set()
    for spec in plan["probes"] + plan["schedule"]:
        block = ref.load(folder / filename(spec))
        require(block["certificate_sha256"] not in certs)
        certs.add(block["certificate_sha256"])
        values = observation(block, spec, plan)
        (blocks if spec["number"] else preflight).append(values)
    effects = screen.comparisons(blocks, pairs=PAIRS, count=BLOCKS, metrics_list=METRICS)
    probe = {key: sum(b[key] for b in preflight) for key in ("successes", "primes")}
    return {"schema": SCHEMA, "plan": ref.digest(plan), "complete": True, "release": "BLOCKED",
            "go_default": False, "expected": BLOCKS * len(ARMS) * len(blocks[0]["arms"]["auto"]) * N,
            "successes": sum(b["successes"] for b in blocks), "primes": sum(b["primes"] for b in blocks),
            "probe": probe, "blocks": blocks, "comparisons": effects}


def filename(spec):
    n = spec["number"]
    return f"block-{n:02d}.json.gz" if n else "probe-" + spec["cells"][0]["mode"] + ".json.gz"


def launch(arm, spec, source, root, certs, context, clock, client, *, stress=False):
    name = arm["label"]
    folder, evidence = certs / name, {}
    try:
        with lab.server.serve("hidden_h3", clock, source, folder, root / name, None, certs, context,
                              evidence, static_lab=True, file_worker=True) as (port, procs):
            for cell in spec["cells"]:
                h3 = cell["protocol"] == "h3"
                driver = root / "driver" if h3 else client
                cmd = lab.driver.command(driver, cell, spec["n"], port, certs / "ca.pem", allow_h3=h3)
                result = lab.driver.drive(cmd, cell, spec["n"], clock, procs, allow_h3=h3)
                arm["cells"].append(result)
                require(lab.complete(result))
    finally:
        for key in ("released", "tcp_released", "udp_rebound", "stack"):
            if key in evidence:
                arm[key] = evidence[key]
    lab.read_shutdown(folder, arm, False)
    arm["parallelism"] = read_parallelism(folder, name)
    accounting(arm, stress=stress)


def capture(plan, spec, output, root, client):
    start = time.monotonic_ns()
    record = {"plan": ref.digest(plan), "number": spec["number"], "arms": [], "status": "incomplete",
              "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        clock = lab.Darwin()
        record["calibration"] = clock.calibrate()
        with tempfile.TemporaryDirectory(dir=output) as temp:
            certs = Path(temp)
            context = lab.server.identity(certs)
            record["certificate_sha256"] = stage.sha(certs / "server.pem")
            for name in spec["order"]:
                arm = {"name": study.WORKER, "label": name, "cells": []}
                record["arms"].append(arm)
                launch(arm, spec, root / plan["environment"]["source"], root, certs, context, clock, client)
                print(filename(spec), name, arm["parallelism"]["selected"],
                      sum(c["successes"] for c in arm["cells"]), flush=True)
        pins(plan, root, client)
        record["wall_ns"] = time.monotonic_ns() - start
        record["status"] = "complete"
        observation(record, spec, plan)
    except Exception as failure:
        record["status"] = "stopped"
        record["error"] = type(failure).__name__
        raise
    finally:
        record.setdefault("wall_ns", time.monotonic_ns() - start)
        ref.save(output / filename(spec), record)


def run(output, client):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        root = Path(temp)
        plan = inputs(root, client)
        check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        print("Plan", ref.digest(plan), flush=True)
        for spec in plan["probes"] + plan["schedule"]:
            capture(plan, spec, output, root, client)
    result = replay(output)
    ref.save(output / "summary.json.gz", result)
    print("Verified", result["successes"], "of", result["expected"], "plus", result["primes"], "primes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    options = parser.parse_args()
    run(options.output, options.client)
