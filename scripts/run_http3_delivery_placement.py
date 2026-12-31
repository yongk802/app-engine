"""Compare shared and separate CPUs on the existing private Linux delivery guest."""
from __future__ import annotations

import argparse
import datetime
import os
import signal
import tempfile
import time
from pathlib import Path

import http3_delivery_placement as audit
import run_http3_delivery_path as trial
from http3_delivery_placement import path, proof, ref, require, runner
from run_http3_delivery_path import box, inputs, mixed, stage


def setup(docker, root, version, *, controls=False):
    cfg = trial.configuration(docker, root, version, scheduling=True)
    data, cert = inputs.payload(root, cfg)
    base = {"schema": proof.SCHEDULER, "schedule": path.schedule("probe", scheduling=True), "mode": "probe",
            "probe": None, "certificate": cert, "inputs": cfg, "profiles": [mixed.profile(s) for s in path.SEEDS],
            "go_default": False, "release": "BLOCKED", "advertise": False}
    plan = {"schema": audit.CONTROLS if controls else audit.SCHEMA,
            "base": base, "schedule": audit.schedule(controls=controls),
            "go_default": False, "release": "BLOCKED"}
    audit.check_plan(plan)
    return plan, data


def pair(docker, output, plan, data, item, platform, stop):
    base = plan["base"]
    cfg = base["inputs"]
    index = item["index"]
    block = {"index": index, "plan": ref.digest(plan), "mode": item["mode"], "arms": [], "status": "incomplete",
             "started": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        for name in item["order"]:
            require(time.time() + 320 < stop and stage.identity() == cfg["source"])
            role, binary, mode = audit.identity(name, cfg, item)
            arm = {"name": role, "variant": name, "binary": binary,
                   "status": "incomplete", "cleanup": {}}
            block["arms"].append(arm)
            start = time.monotonic_ns()
            try:
                with tempfile.TemporaryDirectory(dir=output) as work:
                    trial.exchange(docker, Path(work), data, arm, item["spec"],
                                   audit.context(base, item, platform), placement=mode)
                arm["wall_ns"] = time.monotonic_ns() - start
                audit.check_arm(arm, name, base, item, platform)
                if platform is None:
                    platform = runner.platform(arm["ready"])
            except (Exception, KeyboardInterrupt, SystemExit):
                arm["status"] = "FAIL"
                raise
            print(index, item["mode"], name, mode, round(arm["wall_ns"] / 1e9, 1), "loss",
                  *(round(x, 4) for x in arm["after"]["observed_loss_percent"].values()), flush=True)
        require(stage.identity() == cfg["source"])
        block["status"] = "complete"
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        block.update(status="stopped", error=type(error).__name__)
        raise
    finally:
        ref.save(output / f"block-{index:02d}.json.gz", block)
    return platform


def run(output, stop, *, controls=False):
    require(output.is_absolute() and output.resolve() == output and time.time() + 320 < stop)
    os.umask(0o077)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as work:
        root = Path(work)
        docker, version = box.daemon(root)
        plan, data = setup(docker, root, version, controls=controls)
        ref.save(output / "plan.json.gz", plan)
        platform = None
        for item in plan["schedule"]:
            platform = pair(docker, output, plan, data, item, platform, stop)
    summary = audit.replay(output)
    ref.save(output / "summary.json.gz", summary)
    print("Verified", summary["successes"], summary["primes"], ref.digest(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stop-epoch", required=True, type=int)
    parser.add_argument("--controls", action="store_true", help="separate balanced four-stack comparison")
    opts = parser.parse_args()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, mixed.interrupted)
    run(opts.output, opts.stop_epoch, controls=opts.controls)
