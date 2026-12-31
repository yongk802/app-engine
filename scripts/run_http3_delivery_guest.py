"""Capture the registered, isolated Linux delivery probes and paired timing blocks."""
from __future__ import annotations

import argparse
import datetime
import hashlib
from pathlib import Path
import tempfile
import time

import http3_delivery_inputs as inputs
import http3_delivery_protocols as study
import http3_mixed_containers as box
from http3_static_cells import integer, require
import run_http3_static_reference as ref
import stage_http3_artifacts as stage

LAUNCH = r"""
set -eu
umask 077
cd /tmp
mkdir study
cd study
unset SSLKEYLOGFILE PYTHONPATH PYTHONOPTIMIZE
export HOME=/tmp TMPDIR=/tmp LC_ALL=C PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export PATH=/tmp/study:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
head -c "$1" > stage.tar.gz
printf '%s  stage.tar.gz\n' "$2" | sha256sum -c - >/dev/null
tar xzf stage.tar.gz
exec /opt/hybrid-python/bin/python -I -B -u -c \
    'import sys;sys.path.insert(0,"/tmp/study/scripts");import http3_delivery_guest as g;sys.exit(g.main())' "$3" "$4" "$5"
"""


def application(mode, number, raw, design=study.BASE):
    require(integer(number, 1) and number <= len(study.schedule(mode, design)) and 0 < len(raw) < 200 << 20)
    return ["--network=none", "--user=65534:65534", "--init", "--memory=1536m", "--cpus=4",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777,size=768m", "--entrypoint", "/bin/sh",
            inputs.IMAGE, "-ec", LAUNCH, "runner", str(len(raw)), hashlib.sha256(raw).hexdigest(), mode, str(number), design]


def custody(job):
    require(job.cid.is_file() and not job.cid.is_symlink())
    cid = job.cid.read_text().strip()
    require(box.PRIVATE_ID.fullmatch(cid) and box.find(job.docker, job.label) == cid)
    fields = ("{{.Id}} {{.Image}} {{.State.Running}} {{.HostConfig.NetworkMode}} {{.HostConfig.Privileged}} "
              "{{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{if index .HostConfig \"PortBindings\"}}1{{else}}0{{end}} "
              "{{if .HostConfig.Binds}}1{{else}}0{{end}} {{if .HostConfig.CapAdd}}1{{else}}0{{end}}")
    require(stage.run(*job.docker, "inspect", "--format", fields, cid, seconds=10) ==
            f"{cid} {inputs.IMAGE} true none false true 65534:65534 0 0 0")
    return cid


def platform(row):
    host = dict(row["host"])
    del host["cert_sha256"]
    return host


def check_ready(row, plan):
    require(row["event"] == "ready")
    host, cpu = row["host"], row["calibration"]
    require(host["client_sha256"] == plan["inputs"]["builds"]["driver"]["sha256"])
    require(host["cert_sha256"] == plan["certificate"] and host["arch"] == "aarch64")
    require(host["python"] == "3.15.2" and host["openssl"].startswith("OpenSSL 3.5.10 "))
    require(host["uvicorn"] == "0.54.0" and host["fastapi"] == "0.163.2")
    require(len(host["server_cpus"]) == len(host["driver_cpus"]) == 2 and
            len(set(host["server_cpus"] + host["driver_cpus"])) == 4)
    quota, period = map(int, host["quota"].split())
    require(quota == 4 * period > 0 and integer(cpu["ticks_per_second"], 1))
    require(0 < cpu["reference_ns"] and .98 <= cpu["measured_ns"] / cpu["reference_ns"] <= 1.02)
    if plan["mode"] == "timing":
        require(platform(row) == plan["probe"]["platform"])


def check_rows(rows, spec, probe):
    expected = [(name, mode) for name in spec["order"] for mode in spec["modes"]]
    require([(r["name"], r["mode"]) for r in rows] == expected)
    complete = True
    for row in rows:
        require(row.get("design", study.BASE) == spec.get("design", study.BASE))
        for cell, profile in zip(row["cells"], study.expected(spec, row["name"], row["mode"]), strict=True):
            require(profile.items() <= cell.items() and cell["n"] == spec["n"])
        valid = study.accounting(row, probe)
        require(valid is row["accounted"])
        complete &= valid
    return complete


def verify(block, spec, plan):
    require(block["number"] == spec["number"] and block["plan"] == ref.digest(plan))
    require(block["cleanup"] == {"app": "absent"} and integer(block["wall_ns"], 1))
    require(block["end"]["stage"] == "complete" and block["end"]["event"] == "end" and "error" not in block)
    check_ready(block["ready"], plan)
    passed = check_rows(block["arms"], spec, plan["mode"] == "probe")
    require(block["end"]["status"] == ("PASS" if passed else "FAIL"))
    return passed


def prerequisite(root, pin, config, design=study.BASE):
    require(root.is_absolute() and root.resolve() == root and root.is_dir())
    plan = ref.load(root / "plan.json.gz")
    block = ref.load(root / "block-01.json.gz")
    require(ref.digest(block) == pin and plan["schema"] == study.schema(design) and plan["mode"] == "probe")
    require(plan["schedule"] == study.schedule("probe", design) and plan["release"] == "BLOCKED" and not plan["go_default"])
    previous = plan["inputs"]
    require(previous.keys() == config.keys() and all(previous[k] == config[k] for k in config if k != "builds"))
    require(previous["builds"]["driver"] == config["builds"]["driver"])
    require(set(previous["builds"]) == set(config["builds"]) == {"driver", *study.builds(design)})
    for name in study.builds(design):
        require(previous["builds"][name]["tags"] == inputs.tags(name, True) and
                config["builds"][name]["tags"] == inputs.tags(name, False))
    require(verify(block, plan["schedule"][0], plan))
    return {"plan": ref.digest(plan), "block": pin, "platform": platform(block["ready"])}


def collect(job, plan, raw, record):
    job.write(raw)
    event = job.frames.read(8192, "ready")
    if event["event"] == "ready":
        record["ready"] = event
        custody(job)
        check_ready(event, plan)
        job.write(b"go\n")
        while True:
            event = job.frames.read(6 << 20, "arm")
            if event["event"] == "end":
                break
            require(len(record["arms"]) < 12)
            record["arms"].append(event["row"])
    record["end"] = event
    job.finish(event["status"])


def capture(docker, output, spec, plan, raw):
    number = spec["number"]
    record = {"number": number, "plan": ref.digest(plan), "arms": [], "cleanup": {},
              "start": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    start = time.monotonic_ns()
    try:
        require(stage.identity() == plan["inputs"]["source"])
        args = application(plan["mode"], number, raw, spec.get("design", study.BASE))
        with tempfile.TemporaryDirectory(dir=output) as attempt:
            with box.start(docker, Path(attempt), "app", args, record["cleanup"]) as job:
                collect(job, plan, raw, record)
        require(stage.identity() == plan["inputs"]["source"])
    except Exception as failure:
        record["error"] = type(failure).__name__
        raise
    finally:
        record["wall_ns"] = time.monotonic_ns() - start
        ref.save(output / f"block-{number:02d}.json.gz", record)
        print(number, record.get("end", {}).get("status", "incomplete"), len(record["arms"]),
              round(record["wall_ns"] / 1e9, 2), ref.digest(record), flush=True)
    return verify(record, spec, plan)


def run(output, probe=None, pin=None, design=study.BASE):
    require(output.is_absolute() and output.resolve() == output and (probe is None) == (pin is None))
    mode = "probe" if probe is None else "timing"
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as work:
        root = Path(work)
        docker, version = box.daemon(root)
        config = inputs.inputs(docker, root, version, mode, design)
        if design in (study.WORKER, study.CONFIRM):
            require(config["builds"][study.WORKER] == config["builds"][study.IDENTITY])
        proof = None if probe is None else prerequisite(probe, pin, config, design)
        raw, cert = inputs.payload(root, config)
        plan = {"schema": study.schema(design), "mode": mode, "schedule": study.schedule(mode, design), "certificate": cert,
                "inputs": config, "probe": proof, "go_default": False, "release": "BLOCKED"}
        ref.save(output / "plan.json.gz", plan)
        print(mode, ref.digest(plan), flush=True)
        results = [capture(docker, output, spec, plan, raw) for spec in plan["schedule"]]
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--probe-sha256")
    parser.add_argument("--design", choices=tuple(study.DESIGNS), default=study.BASE)
    options = parser.parse_args()
    raise SystemExit(int(not run(options.output, options.probe, options.probe_sha256, options.design)))
