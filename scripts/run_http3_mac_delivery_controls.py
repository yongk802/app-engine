"""Loopback-only Mac confirmation of delivery against matched conventional controls."""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import tempfile
import time

from http3_mac_delivery_controls import SCHEMA, check_plan, profiles, replay, schedule, observation
import http3_delivery_caddy_mac as caddy
import run_http3_delivery_scheduling as trial
from run_http3_delivery_scheduling import lab, ref, require, stage, study
import run_http3_delivery_screen as controls


def inputs(root, options):
    environment = lab.environment(options.client)
    src = environment["source"]
    archives = {}
    for revision in (src, lab.server.REFERENCE):
        source = root / revision
        stage.archive(source, revision, lab.server.FILES)
        archives[revision] = ref.digest(stage.collect(source, lab.server.FILES))
    builds = {name: trial.edge(root, name, src) for name in ("auto", "two")}
    builds["driver"] = trial.cost.build(root, "driver", src)
    probe = options.preflight is None
    plan = {"schema": SCHEMA, "environment": environment, "reference": lab.server.REFERENCE, "archives": archives,
            "workers": options.workers, "builds": builds, "nginx": controls.incumbent(), "caddy": caddy.pin(options.caddy),
            "schedule": schedule(options.workers, probe), "probe": probe,
            "preflight": options.preflight_sha256, "release": "BLOCKED"}
    check_plan(plan)
    if not probe:
        earlier = ref.load(options.preflight / "plan.json.gz")
        require(earlier == plan | {"probe": True, "preflight": None, "schedule": schedule(options.workers, True)})
        checked = replay(options.preflight)
        require(checked == ref.load(options.preflight / "summary.json.gz"))
        require(ref.digest(checked) == plan["preflight"])
    return plan


def control(arm, spec, source, root, certs, context, clock, options):
    label = arm["label"]
    if label == "nginx":
        lab.launch(certs / label, clock, options.client, root / label, source,
                   (certs, context), spec["cells"], spec["n"], arm, False, True)
        require(all(lab.complete(c) for c in arm["cells"]))
        return
    folder, cleanup = certs / label, {}
    try:
        with lab.server.serve(label, clock, source, folder, options.caddy, None,
                              certs, context, cleanup) as (port, procs):
            for cell in spec["cells"]:
                require(cell["protocol"] == "h3")
                cmd = lab.driver.command(root / "driver", cell, spec["n"], port, certs / "ca.pem", allow_h3=True)
                result = lab.driver.drive(cmd, cell, spec["n"], clock, procs, allow_h3=True)
                arm["cells"].append(result)
                require(lab.complete(result))
    finally:
        for key in ("released", "tcp_released", "udp_rebound", "stack"):
            if key in cleanup:
                arm[key] = cleanup[key]
    arm["parallelism"] = caddy.parallelism(folder / "caddy.log", label)


def capture(plan, spec, output, root, options):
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
            for label in spec["order"]:
                go = label in ("auto", "two")
                arm = {"name": study.WORKER if go else label, "label": label, "cells": []}
                block["arms"].append(arm)
                role = {"cells": profiles(spec, label), "n": spec["n"]}
                if go:
                    trial.launch(arm, role, root / plan["environment"]["source"], root, certs, context,
                                 clock, options.client, stress=options.workers == 16)
                else:
                    control(arm, role, root / plan["reference"], root, certs, context, clock, options)
                print(spec["number"], label, sum(c["successes"] for c in arm["cells"]), flush=True)
        controls.pins(plan, root, options.client)
        require(caddy.pin(options.caddy) == plan["caddy"])
        block["wall_ns"] = time.monotonic_ns() - start
        block["status"] = "complete"
        observation(block, spec, plan)
    except (Exception, KeyboardInterrupt, SystemExit) as failure:
        block["status"] = "stopped"
        block["error"] = type(failure).__name__
        raise
    finally:
        block.setdefault("wall_ns", time.monotonic_ns() - start)
        ref.save(output / f"block-{spec['number']:02d}.json.gz", block)


def run(options):
    output = options.output
    require(output.is_absolute() and output.resolve() == output)
    require((options.preflight is None) == (options.preflight_sha256 is None))
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        root = Path(folder)
        plan = inputs(root, options)
        ref.save(output / "plan.json.gz", plan)
        print("Plan", ref.digest(plan), flush=True)
        for spec in plan["schedule"]:
            capture(plan, spec, output, root, options)
    summary = replay(output, options.preflight)
    ref.save(output / "summary.json.gz", summary)
    print("Verified", summary["successes"], "plus", summary["primes"], "primes", ref.digest(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--caddy", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(4, 16), required=True)
    parser.add_argument("--preflight", type=Path)
    parser.add_argument("--preflight-sha256")
    run(parser.parse_args())
