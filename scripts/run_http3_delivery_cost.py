"""Offline CPU attribution in a Go test executable on the private delivery lab."""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import re
import tempfile
import time

import http3_delivery_cost as cost
import http3_delivery_protocols as study
import http3_delivery_screen as screen
from http3_delivery_screen import lab, ref
from http3_static_cells import DELIVERY_WIRE, integer, require
import stage_http3_artifacts as stage

SCHEMA = "app-engine.delivery-cost.v1"
EDGE = "delivery-cpu.test"
TAGS = {"edge": [*study.build_tags(study.WORKER), "appengine_deliverycpu"],
        "driver": ["appengine_cellh3"]}


def schedule():
    cases = [("large_json", "warm", 2048), ("file_download", "warm", 2048),
             ("small_json", "warm", 8192), ("small_json", "fresh", 1024)]
    order = [(dict(protocol=p, workload=w, mode=mode, workers=4), n)
             for p in ("h1", "h2", "h3") for w, mode, n in cases]
    probe = [(s, 32) for s, _ in order if s["workload"] != "large_json" and s["mode"] == "warm"]
    entries = [*probe, *order, *reversed(order)]
    return [{"number": i + 1, "pass": 0 if i < len(probe) else 1 + (i - len(probe)) // len(order),
             "cell": cell, "n": n} for i, (cell, n) in enumerate(entries)]


def build(root, name, revision):
    is_edge = name == "edge"
    binary = root / (EDGE if is_edge else "driver")
    action = ["test", "-c", "-buildvcs=true"] if is_edge else ["build"]
    tags = "-tags=" + ",".join(TAGS[name])
    require(not binary.exists())
    stage.run("go", *action, "-p", "1", "-mod=readonly", "-trimpath", tags, "-o", binary,
              "." if is_edge else "./cmd/cell-client", cwd=stage.ROOT / "scripts/http3-edge",
              directory=root, seconds=240)
    info = stage.run("go", "version", "-m", binary).splitlines()
    target = "app-engine-http3-edge" + (".test" if is_edge else "/cmd/cell-client")
    require(info[1].split() == ["path", target])
    info[1] = "path app-engine-http3-edge"
    stage.build_info("\n".join(info), revision, "darwin", "arm64")
    flags = [line.split()[1] for line in info[1:] if line.split()[0] == "build"]
    require("-trimpath=true" in flags and [s for s in flags if s.startswith("-tags=")] == [tags])
    return {"sha256": stage.sha(binary), "tags": TAGS[name]}


def inputs(root, client):
    env = lab.environment(client)
    src = env["source"]
    stage.archive(root / src, src, lab.server.FILES)
    return {"schema": SCHEMA, "environment": env, "schedule": schedule(),
            "archive": ref.digest(stage.collect(root / src, lab.server.FILES)),
            "builds": {name: build(root, name, src) for name in TAGS},
            "groups": list(cost.PATTERNS), "rules": ref.digest(cost.PATTERNS),
            "release": "BLOCKED", "timing_credit": False}


def check_plan(plan):
    env = plan["environment"]
    require(plan["schema"] == SCHEMA and plan["schedule"] == schedule() and plan["timing_credit"] is False)
    require(plan["release"] == "BLOCKED" and env["go_default"] is False and env["tls"] == "hybrid-required")
    require(env["loss"] == 0 and env["network"] == "loopback" and env["gates"] == ref.GATES)
    require(env["client"]["sha256"] == lab.CLIENT_SHA and env["toolchain"] == "go1.27.5")
    require(env["quic_go"] == stage.QUIC[2] and re.fullmatch("[a-f0-9]{40}", env["source"]))
    require(plan["groups"] == list(cost.PATTERNS) and plan["rules"] == ref.digest(cost.PATTERNS))
    require(plan["builds"].keys() == TAGS.keys())
    for name, tags in TAGS.items():
        row = plan["builds"][name]
        require(row["tags"] == tags and re.fullmatch("[a-f0-9]{64}", row["sha256"]))


def pins(plan, root, client):
    src = plan["environment"]["source"]
    require(lab.environment(client) == plan["environment"])
    require(ref.digest(stage.collect(root / src, lab.server.FILES)) == plan["archive"])
    for name, file in (("edge", EDGE), ("driver", "driver")):
        ref.pinned(root / file, plan["builds"][name]["sha256"])


def reduce_private(path):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4 << 20)
    require(path.stat().st_mode & 0o777 == 0o600)
    digest = stage.sha(path)
    text = stage.run("go", "tool", "pprof", "-raw", "-symbolize=none", path, directory=path.parent)
    histogram = cost.parse(text)
    require(digest == stage.sha(path))
    path.unlink()
    return {"sha256": digest, "histogram": histogram, "counts": cost.counts(histogram)}


def accounting(arm, spec):
    c, = arm["cells"]
    total = spec["n"] + len(c["primes"])
    protocol = spec["cell"]["protocol"]
    require(arm["released"] is True and arm["tcp_released"] == 2 and arm["stack"] == ["engine", "edge"])
    require(arm["udp_rebound"] is (protocol == "h3") and arm["name"] == study.WORKER)
    counters = arm["counters"]
    study.counters(ref.packed(counters), False, study.WORKER)
    require(lab.clean(counters))
    leases, files = counters["private_reads"], arm["workers"]
    opens, hits = leases["dials"], leases["hits"]
    late = leases.get("late_empty_fresh", 0)
    require(protocol == "h3" or not late)
    if spec["cell"]["workload"] != "small_json":
        require(not any(leases[k] for k in study.IDENTITY_FIELDS))
        require(opens > 0 and hits > 0 and opens + hits + late == total)
        require(study.checked_workers(files)["completed"] == total - late)
        return
    require(study.worker_snapshot(files) == dict.fromkeys(files, 0) | {"limit": 8, "chunk": 65536})
    require(not late and opens == leases["identity_dials"] and hits == leases["identity_hits"])
    if protocol == "h3":
        require(opens > 0 and opens + hits + leases["late_identity_fresh"] == total)
        require((c["mode"] == "fresh") == (hits == 0))
    else:
        require(opens + hits + leases["late_identity_fresh"] == 0)


def observation(row, plan, spec):
    require(row["plan"] == ref.digest(plan) and row["number"] == spec["number"] and "error" not in row)
    require(integer(row["wall_ns"], 1) and row["status"] == "complete")
    screen.frozen._calibration(row["calibration"])
    arm = row["arm"]
    c, = arm["cells"]
    require(screen.timings(c, spec["cell"], spec["n"], wire=DELIVERY_WIRE) is not None)
    require(screen.frozen._cpu(c, ("engine", "edge"), row["calibration"]) > 0)
    accounting(arm, spec)
    sample = row["profile"]
    require(set(sample) == {"histogram", "counts", "sha256"})
    require(re.fullmatch("[a-f0-9]{64}", sample["sha256"]))
    values = cost.counts(sample["histogram"])
    require(values == sample["counts"])
    require(not spec["pass"] or values["samples"] > 0)
    return values


def replay(root):
    plan = ref.load(root / "plan.json.gz")
    check_plan(plan)
    counts, runs, probes = {}, [], []
    for spec in plan["schedule"]:
        row = ref.load(root / f"block-{spec['number']:02d}.json.gz")
        measured = observation(row, plan, spec)
        cell, = row["arm"]["cells"]
        if not spec["pass"]:
            probes.append(cell)
            continue
        key = screen.cell_key(spec["cell"])
        counts.setdefault(key, []).append(measured)
        runs.append(cell)
    return {"schema": SCHEMA, "plan": ref.digest(plan), "release": "BLOCKED", "go_default": False,
            "timing_credit": False, "successes": sum(c["successes"] for c in runs),
            "primes": sum(len(c["primes"]) for c in runs),
            "probe": {"successes": sum(c["successes"] for c in probes), "primes": sum(len(c["primes"]) for c in probes)},
            "groups": {key: cost.aggregate(values) for key, values in counts.items()}}


def measure(row, root, client, spec, plan, certs):
    binary, source = root / EDGE, root / plan["environment"]["source"]
    h3 = spec["cell"]["protocol"] == "h3"
    driver, name = (root / "driver", "hidden_h3") if h3 else (client, "tcp_only")
    context = lab.server.identity(certs)
    row["certificate_sha256"] = stage.sha(certs / "server.pem")
    clock = lab.Darwin()
    row["calibration"] = clock.calibrate()
    folder = certs / "run"
    arm, cleanup = row["arm"], {}
    try:
        with lab.server.serve(name, clock, source, folder, binary, None, certs, context, cleanup,
                              static_lab=True, file_worker=True) as (port, procs):
            cmd = lab.driver.command(driver, spec["cell"], spec["n"], port, certs / "ca.pem", allow_h3=h3)
            arm["cells"].append(lab.driver.drive(cmd, spec["cell"], spec["n"], clock, procs, allow_h3=h3))
    finally:
        arm.update({k: cleanup[k] for k in ("released", "tcp_released", "udp_rebound", "stack") if k in cleanup})
    lab.read_shutdown(folder, arm, False)
    row["profile"] = reduce_private(root / (EDGE + ".pprof"))
    pins(plan, root, client)


def capture(plan, spec, output, root, client):
    start = time.monotonic_ns()
    row = {"plan": ref.digest(plan), "number": spec["number"], "status": "incomplete",
           "arm": {"name": study.WORKER, "cells": []},
           "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        with tempfile.TemporaryDirectory(dir=output) as folder:
            measure(row, root, client, spec, plan, Path(folder))
        row["wall_ns"] = time.monotonic_ns() - start
        row["status"] = "complete"
        values = observation(row, plan, spec)
        print(spec["number"], screen.cell_key(spec["cell"]), spec["n"], values["samples"], flush=True)
    except Exception as failure:
        row["status"] = "stopped"
        row["error"] = type(failure).__name__
        raise
    finally:
        row.setdefault("wall_ns", time.monotonic_ns() - start)
        ref.save(output / f"block-{spec['number']:02d}.json.gz", row)


def run(output, client):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        root = Path(folder)
        plan = inputs(root, client)
        check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        for spec in plan["schedule"]:
            capture(plan, spec, output, root, client)
    results = replay(output)
    ref.save(output / "summary.json.gz", results)
    print("Verified", results["successes"], "plus", results["primes"], "primes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    options = parser.parse_args()
    run(options.output, options.client)
