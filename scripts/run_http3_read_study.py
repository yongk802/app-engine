"""Run a preregistered private read study in networkless App Engine lab guests."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import signal
import sys
import tempfile
import time

import http3_mixed_containers as containers
from http3_mixed_diagnostic import require
import http3_read_study as study
import run_http3_mixed_diagnostic as mixed
from run_linux_provider import interrupted
from run_linux_switch import sha
import stage_http3_artifacts as stage

TAG = "appengine_readreuse"


def verify(binary, rev, variant):
    require(variant in study.VARIANTS and binary.is_file() and not binary.is_symlink()
            and 0 < binary.stat().st_size < 64 << 20)
    text = stage.run("go", "version", "-m", binary)
    stage.build_info(text, rev, "linux", "arm64")
    flags = [line.split()[1] for line in text.splitlines() if line.split()[:1] == ["build"]]
    tags = [key for key in flags if key.startswith("-tags")]
    require(tags == (["-tags=" + TAG] if variant == "reuse" else []))
    return {"sha256": stage.sha(binary), "bytes": binary.stat().st_size, "tags": tags}


def snapshots(rev, temp):
    src = temp / "source"
    stage.archive(src, rev, mixed.FILES)
    table = stage.collect(src, mixed.FILES)
    source = {k: (src / k).read_bytes() for k in table}
    modules = {name + ".py": (stage.ROOT / "scripts" / (name + ".py")).read_bytes() for name in mixed.MODULES}
    info = {"runner": rev, "go": "go1.27.5", "library": "quic-go v0.67.0",
            "archive_sha256": sha(mixed.encoded(table)), "image": containers.IMAGE,
            "modules": {k: sha(v) for k, v in modules.items()}, "shaper": stage.sha(containers.SHAPER),
            "go_mod": stage.sha(stage.ROOT / "scripts/http3-edge/go.mod"),
            "go_sum": stage.sha(stage.ROOT / "scripts/http3-edge/go.sum")}
    return ({rev: source}, modules), info


def build(out, temp, report, rev):
    directory = stage.ROOT / "scripts/http3-edge"
    require(stage.run("go", "mod", "verify", cwd=directory) == "all modules verified")
    _, info = snapshots(rev, temp)
    report["inputs"] = info
    info["binaries"] = {}
    for variant in study.VARIANTS:
        for number, target in enumerate((out / variant, temp / variant)):
            tags = ["-tags=" + TAG] if variant == "reuse" else []
            stage.run("go", "build", "-trimpath", "-p=1", "-mod=readonly", *tags, "-o", target, ".",
                      cwd=directory, directory=temp, flags={"GOOS": "linux", "GOARCH": "arm64"}, seconds=240)
            checked = verify(target, rev, variant)
            if number == 0:
                info["binaries"][variant] = checked
            else:
                require(info["binaries"][variant] == checked)
    require(info["binaries"]["fresh"]["sha256"] != info["binaries"]["reuse"]["sha256"])
    require(stage.identity() == rev)
    report.update(stage="finished", status="PASS", builds_per_variant=2)


def prepare(args, rev, temp, report):
    report["stage"] = "preflight"
    receipt = study.load(args.build / "summary.json", args.pin)
    require(receipt["schema"] == study.SCHEMA and receipt["phase"] == "build"
            and receipt["status"] == "PASS" and receipt["stage"] == "finished" and receipt["builds_per_variant"] == 2)
    inputs, info = snapshots(rev, temp)
    info["binaries"] = {}
    binaries = {}
    for variant in study.VARIANTS:
        edge = args.build / variant
        info["binaries"][variant] = verify(edge, rev, variant)
        binaries[variant] = edge.read_bytes()
        require(sha(binaries[variant]) == info["binaries"][variant]["sha256"])
    require(info == receipt["inputs"])
    report.update(inputs=info, build_sha256=args.pin)
    docker, report["daemon"] = containers.daemon(temp)
    if args.phase != "probe":
        last = "probe" if args.phase == "control" else "control"
        previous = study.replay(args.previous, args.previous_pin, last)
        require(previous["inputs"] == info and previous["daemon"] == report["daemon"]
                and previous["build_sha256"] == args.pin)
        report["previous_sha256"] = args.previous_pin
    return docker, inputs, binaries


def attempt(args, report, docker, work, data, identity, seed, variant):
    rev = report["inputs"]["runner"]
    i = len(report["arms"]) + 1
    row = {"stage": "payload", "status": "BLOCKED", "arm": "go_h3", "seed": seed,
           "identity": identity, "variant": variant, "edge_sha256": sha(data[-1])}
    started = time.monotonic()
    metrics = {}
    try:
        require(stage.identity() == rev and row["edge_sha256"] == report["inputs"]["binaries"][variant]["sha256"])
        job = work / str(i)
        job.mkdir(mode=0o700)
        raw = mixed.payload("go_h3", work, data, candidate=rev)
        row.update(stage="startup", status="FAIL")
        mixed.exchange(docker, job, "go_h3", seed, args.phase != "probe", raw, row, study=True)
        metrics = study.check(row, variant, seed, args.phase)
    except (Exception, KeyboardInterrupt) as error:  # static-gate: allow-silent-fallback preserve bounded failure evidence
        if row["stage"] == "finished":
            row["stage"] = "audit"
        row.update(status="FAIL", error=type(error).__name__)
    finally:
        row["seconds"] = round(time.monotonic() - started, 3)
        pin = mixed.write(args.out / f"arm-{i:02d}.json.gz", row, compressed=True)
        entry = {k: row[k] for k in ("seed", "variant", "stage", "status", "seconds", "resources") if k in row}
        entry.update(sha256=pin, **metrics)
        report["arms"].append(entry)
        print(json.dumps({k: entry[k] for k in ("seed", "variant", "stage", "status", "seconds")}), flush=True)
    return row["status"] == "PASS"


def run(args, report):
    require(sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() != 0
            and not sys.flags.optimize and not os.environ.get("SSLKEYLOGFILE"))
    rev = stage.identity()
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        root = Path(tmp)
        if args.phase == "build":
            return build(args.out, root, report, rev)
        docker, inputs, edges = prepare(args, rev, root, report)
        order = study.schedule(args.phase)
        report["plan_sha256"] = mixed.write(args.out / "plan.json", {
            "order": order, "profiles": [mixed.profile(s) for s, _ in order], "daemon": report["daemon"],
            "phase": args.phase, "inputs": report["inputs"]})
        report["stage"] = "measurement"
        for seed, variants in order:
            work = root / str(seed)
            work.mkdir(mode=0o700)
            identity = mixed.certificate(work)
            for variant in variants:
                data = (*inputs, edges[variant])
                if not attempt(args, report, docker, work, data, identity, seed, variant):
                    report.update(status="FAIL", stage="stopped")
                    return
        require(stage.identity() == rev)
        report["comparison"] = study.compare(report["arms"], args.phase)
    report.update(status="PASS", stage="finished")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("build", *study.PHASES))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--pin")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--previous-pin")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    require(args.out.is_absolute())
    stage.new_folder(args.out, stage.ROOT)
    report = {"schema": study.SCHEMA, "phase": args.phase, "release": "BLOCKED",
              "status": "BLOCKED", "stage": "initial", "go_default": False, "arms": []}
    try:
        run(args, report)
    except (Exception, KeyboardInterrupt) as error:  # static-gate: allow-silent-fallback never export credentials
        report["error"] = type(error).__name__
    pin = mixed.write(args.out / "summary.json", report)
    print(json.dumps({"status": report["status"], "stage": report["stage"], "sha256": pin}))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
