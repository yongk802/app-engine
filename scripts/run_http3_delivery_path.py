"""Run paired, isolated delivery comparisons with the existing half-percent shaper."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import signal
import tempfile
import time
from pathlib import Path

import http3_delivery_path as proof
import stage_http3_artifacts as stage
from http3_delivery_path import box, inputs, mixed, path, ref, require, runner, study


def configuration(docker, root, version, *, scheduling=False):
    # Use exactly the same non-profiling binaries in preflight and timing.
    cfg = inputs.inputs(docker, root, version, "timing", study.WORKER, scheduling=scheduling)
    if not scheduling:
        require(cfg["builds"].pop(study.IDENTITY) == cfg["builds"][study.WORKER])
        cfg["builds"]["stock"] = inputs.build(root, "stock", cfg["source"], False)
    cfg["scripts"].update(stage.collect(stage.ROOT, ["scripts/http3_delivery_path_guest.py"]))
    cfg.update(loss=0.5, shaper=stage.sha(box.SHAPER))
    require(stage.identity() == cfg["source"])
    return cfg


def application(mode, spec, name, raw):
    scheduling = spec.get("scheduling", False)
    require(spec in path.schedule(mode, scheduling=scheduling) and name in spec["order"] and 0 < len(raw) < 200 << 20)
    if scheduling:
        mode += "-scheduler"
    require(runner.LAUNCH.count("import http3_delivery_guest as g") == 1)
    launch = runner.LAUNCH.replace("import http3_delivery_guest as g", "import http3_delivery_path_guest as g")
    return ["--network=none", "--user=65534:65534", "--init", "--memory=1536m", "--cpus=4",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777,size=768m", "--entrypoint", "/bin/sh",
            inputs.IMAGE, "-ec", launch, "runner", str(len(raw)), hashlib.sha256(raw).hexdigest(),
            mode, str(spec["number"]), name]


def finish(job, event, arm):
    require(event["event"] == "end")
    if event.get("row") is not None:
        data = arm.setdefault("result", {})
        require("cells" not in event["row"] or "cells" not in data or event["row"]["cells"] == data["cells"])
        data.update(event["row"])
    arm["guest"] = {k: v for k, v in event.items() if k != "row"}
    job.finish(event["status"])
    require(arm["guest"] == {"event": "end", "stage": "finished", "status": "PASS"})


def exchange(docker, work, raw, arm, spec, plan, *, collector=None, placement=None):
    name, seed, jobs = arm["name"], spec["seed"], arm["cleanup"]
    args = application(plan["mode"], spec, name, raw)
    if placement is not None:
        require(collector is None and placement in path.PLACEMENT and name == "one" and spec.get("scheduling") is True)
        args[-3] += "-place-" + placement
    if collector is not None:
        require(spec.get("scheduling") is True and name == "one")
        args[-3] += "-meter"
    arm["stage"] = "listen"
    with box.start(docker, work, "app", args, jobs) as app:
        app.write(raw)
        ready = app.frames.read(8192, "ready")
        if ready["event"] == "end":
            finish(app, ready, arm)
            raise ValueError("missing readiness")
        require(ready["arm"] == path.ROLES[name] and ready["name"] == name)
        arm["ready"] = {k: ready[k] for k in ("host", "calibration", "event")}
        runner.check_ready(arm["ready"], plan)
        cid = runner.custody(app)
        arm["stage"] = "shape"
        require(stage.sha(box.SHAPER) == plan["inputs"]["shaper"])
        shape_args = box.shaper(ready, cid, seed)
        with box.start(docker, work, "shape", shape_args, jobs) as shape:
            start = shape.frames.read(4096, "ready")
            arm["before"] = mixed.public_shape(start)
            if start["event"] == "end":
                shape.finish(start["status"])
                raise ValueError("shape unavailable")
            shape.check("container:" + cid, "0:0")
            require(mixed.verify_shape(start, ready["arm"], ready["port"], seed, False))
            arm["stage"] = "measuring"
            app.write(b"go\n")
            response = app.frames.read(6 << 20, "result")
            if response["event"] == "result":
                arm["result"] = {"cells": response["cells"]}
            else:
                arm["guest"] = response
            arm["stage"] = "restore"
            shape.write(b"finish\n")
            end = shape.frames.read(4096, "end")
            arm["after"] = mixed.public_shape(end)
            shape.finish(end["status"])
        arm["stage"] = "cleanup"
        if response["event"] == "result":
            app.write(b"stop\n")
            if collector is not None:
                meter = app.frames.read(6 << 20, "meter")
                if meter["event"] == "end":
                    finish(app, meter, arm)
                    raise ValueError("missing private observation")
                collector(meter)
            response = app.frames.read(6 << 20, "end")
        finish(app, response, arm)
    require(mixed.verify_shape(end, ready["arm"], ready["port"], seed, True))
    arm.update(stage="finished", status="PASS")


def capture(docker, output, spec, plan, raw):
    start = time.monotonic_ns()
    block = {"number": spec["number"], "plan": ref.digest(plan), "status": "incomplete", "arms": [],
             "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        for name in spec["order"]:
            require(stage.identity() == plan["inputs"]["source"])
            arm = {"name": name, "cleanup": {}, "status": "incomplete"}
            block["arms"].append(arm)
            attempt = time.monotonic_ns()
            try:
                with tempfile.TemporaryDirectory(dir=output) as work:
                    exchange(docker, Path(work), raw, arm, spec, plan)
            finally:
                arm["wall_ns"] = time.monotonic_ns() - attempt
            try:
                proof.check_arm(arm, name, spec, plan)
            except (Exception, KeyboardInterrupt, SystemExit):
                arm["status"] = "FAIL"
                raise
            print(spec["number"], name, round(arm["wall_ns"] / 1e9, 2),
                  "loss %", *(round(v, 4) for v in arm["after"]["observed_loss_percent"].values()), flush=True)
        require(stage.identity() == plan["inputs"]["source"])
        block.update(status="complete", wall_ns=time.monotonic_ns() - start)
        proof.observation(block, spec, plan)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        block.update(error=type(error).__name__, status="stopped")
        raise
    finally:
        block.setdefault("wall_ns", time.monotonic_ns() - start)
        ref.save(output / f"block-{spec['number']:02d}.json.gz", block)


def run(output, pre=None, pin=None, *, scheduling=False):
    require(output.is_absolute() and output.resolve() == output and (pre is None) == (pin is None))
    mode = "probe" if pre is None else "timing"
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as work:
        root = Path(work)
        docker, version = box.daemon(root)
        config = configuration(docker, root, version, scheduling=scheduling)
        prior = None if pre is None else proof.prerequisite(pre, pin, config)
        raw, cert = inputs.payload(root, config)
        schema = proof.SCHEDULER if scheduling else proof.SCHEMA
        plan = {
            "schema": schema, "schedule": path.schedule(mode, scheduling=scheduling), "mode": mode,
            "probe": prior, "certificate": cert, "inputs": config,
            "profiles": [mixed.profile(seed) for seed in path.SEEDS],
            "go_default": False, "release": "BLOCKED", "advertise": False,
        }
        proof.check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        for spec in plan["schedule"]:
            capture(docker, output, spec, plan, raw)
    result = proof.replay(output, pre)
    ref.save(output / "summary.json.gz", result)
    print("Verified", result["successes"], result["primes"], ref.digest(result))
    if scheduling and mode == "probe":
        print("Continue to timing", proof.continue_trial(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--probe-sha256")
    parser.add_argument("--scheduler", action="store_true")
    options = parser.parse_args()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, mixed.interrupted)
    run(options.output, options.probe, options.probe_sha256, scheduling=options.scheduler)
