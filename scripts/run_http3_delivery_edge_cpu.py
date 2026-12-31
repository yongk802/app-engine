"""Private, bounded profile collection followed by an uninstrumented paired PGO comparison."""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import signal
import tempfile
import time
from pathlib import Path

import http3_delivery_edge_cpu as audit
import run_http3_delivery_path as trial
from http3_delivery_edge_cpu import cost, inputs, path, proof, ref, require, runner
from run_http3_delivery_path import box, mixed, stage


def observer_source(root):
    # The test compiler sees a single substitution at the UDP constructor.
    # Keep the ordinary, profiling and PGO executables on the original code.
    main = inputs.GO / "main.go"
    key = "cfg.UDP, net.ListenPacket)"
    text = main.read_text()
    require(text.count(key) == 1)
    probe = root / "observer.go"
    probe.write_text(text.replace(key, "cfg.UDP, observeListener)"))
    overlay = root / "observer.json"
    overlay.write_text(json.dumps({"Replace": {str(main): str(probe)}}))
    return overlay


def ldflags(kind):
    require(kind in ("cpu", "socket", "pgo"))
    if kind == "pgo":
        return "-ldflags=-X=main.studyProcs=1"
    # go test -c gives package main to its own generated entry point.
    return ("-ldflags=-X=app-engine-http3-edge.studyProcs=1 "
            "-X=app-engine-http3-edge.linkMeasure=" + kind)


def check_symbols(kind, symbols):
    if kind == "pgo":
        require("main.studyProcs.str" in symbols)
        require(not any(s.endswith((".linkMeasure", ".linkMeasure.str", ".observeListener")) for s in symbols))
    else:
        require({"app-engine-http3-edge.studyProcs.str", "app-engine-http3-edge.linkMeasure.str"} <= symbols)
        require(("app-engine-http3-edge.observeListener" in symbols) == (kind == "socket"))


def compile_edge(root, source, kind, profile=None):
    require(kind in ("socket", "cpu", "pgo") and (kind == "pgo") == (profile is not None))
    binary = root / kind
    require(not binary.exists())
    action = ["test", "-c", "-buildvcs=true"] if profile is None else ["build"]
    tags = audit.METER_TAGS if profile is None else audit.TAGS
    option = ldflags(kind)
    flags = []
    if kind == "socket":
        flags.append("-overlay=" + str(observer_source(root)))
    if profile is not None:
        require(profile == root / "training.pprof" and profile.is_file() and not profile.is_symlink())
        flags.append("-pgo=" + str(profile))
    stage.run("go", *action, "-p", "1", "-mod=readonly", "-trimpath", "-tags=" + ",".join(tags),
              option, *flags, "-o", binary, ".", cwd=inputs.GO, directory=root,
              flags={"GOOS": "linux", "GOARCH": "arm64"}, seconds=240)
    symbols = stage.run("go", "tool", "nm", binary, directory=root)
    check_symbols(kind, {line.split()[-1] for line in symbols.splitlines() if line.strip()})
    lines = stage.run("go", "version", "-m", binary).splitlines()
    target = "app-engine-http3-edge" + (".test" if profile is None else "")
    require(lines[1].split() == ["path", target])
    lines[1] = "path app-engine-http3-edge"
    stage.build_info("\n".join(lines), source, "linux", "arm64")
    opts = [s.split()[1] for s in lines if s.split()[0] == "build"]
    require("-trimpath=true" in opts and [s for s in opts if s.startswith("-tags=")] == ["-tags=" + ",".join(tags)])
    result = {"mode": kind, "sha256": stage.sha(binary), "option": "1", "tags": tags,
              "udp_observer": kind == "socket"}
    if profile is not None:
        result["profile"] = stage.sha(profile)
    return result


def prepare(docker, root, version, *, native=False):
    cfg = trial.configuration(docker, root, version, scheduling=True)
    require(not (inputs.GO / "default.pgo").exists())
    data, cert = inputs.payload(root, cfg)
    base = {"schema": proof.SCHEDULER, "schedule": path.schedule("probe", scheduling=True), "mode": "probe",
            "probe": None, "certificate": cert, "inputs": cfg, "profiles": [mixed.profile(s) for s in path.SEEDS],
            "go_default": False, "release": "BLOCKED", "advertise": False}
    observers = {kind: compile_edge(root, cfg["source"], kind) for kind in ("socket", "cpu")}
    plan = {"schema": audit.NATIVE if native else audit.SCHEMA, "base": base,
            "schedule": audit.schedule(native=native), "observers": observers,
            "go_default": False, "release": "BLOCKED", "patterns": list(audit.PATTERNS),
            "rules": ref.digest(audit.PATTERNS)}
    audit.check_plan(plan)
    return plan, data


def variant(root, plan, binary):
    base = plan["base"]
    cfg = base["inputs"]
    build = cfg["builds"] | {"one": binary}
    data, cert = inputs.pack_payload(root, cfg | {"builds": build}, root / "identity", one=root / binary["mode"])
    require(cert == base["certificate"])
    return data


def reduce_private(root, index, packets):
    frame, = packets
    require(set(frame) == {"data", "event"} and frame["event"] == "meter")
    raw = base64.b64decode(frame["data"], validate=True)
    require(0 < len(raw) <= 4 << 20)
    if index <= 2:
        require(len(raw) <= 1024)
        return audit.socket_counts(json.loads(raw, object_pairs_hook=box.unique), 36 * (1048576 + 39), fill=True)
    require(index in (3, 4) and raw.startswith(b"\x1f\x8b"))
    profile = root / f"cpu-{index}.pprof"
    with profile.open("xb") as output:
        output.write(raw)
    require(profile.stat().st_mode & 0o777 == 0o600)
    digest = stage.sha(profile)
    text = stage.run("go", "tool", "pprof", "-raw", "-symbolize=none", profile, directory=root)
    hist = cost.parse(text, rules=audit.RULES)
    ref.pinned(profile, digest)
    return {"sha256": digest, "histogram": hist, "counts": audit.counts(hist)}


def train(root, plan, blocks):
    audit.check_plan(plan)
    profiles = [root / f"cpu-{i}.pprof" for i in (3, 4)]
    pins = [b["arms"][0]["observation"]["sha256"] for b in blocks[2:]]
    for file, pin in zip(profiles, pins, strict=True):
        ref.pinned(file, pin)
    merged = root / "training.pprof"
    stage.run("go", "tool", "pprof", "-proto", "-symbolize=none", "-output=" + str(merged),
              *profiles, directory=root)
    require(merged.is_file() and not merged.is_symlink() and 0 < merged.stat().st_size <= 8 << 20)
    require(merged.stat().st_mode & 0o777 == 0o600)
    pin = stage.sha(merged)
    info = compile_edge(root, plan["base"]["inputs"]["source"], "pgo", merged)
    build = {"training": [ref.digest(b) for b in blocks], "input_profiles": pins, "profile": pin,
             "candidate": info, "plan": ref.digest(plan)}
    audit.check_build(build, plan, blocks)
    for file in (*profiles, merged):
        file.unlink()
    return build


def capture(docker, output, root, plan, build, item, platform, payloads, stop):
    index = item["index"]
    source = plan["base"]["inputs"]["source"]
    block = {"index": index, "plan": ref.digest(plan), "phase": item["phase"], "arms": [],
             "build": None if build is None else ref.digest(build), "status": "incomplete",
             "started": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        for name in item["order"]:
            require(time.time() + 320 < stop and stage.identity() == source)
            role = name if name in ("nginx", "caddy") else "one"
            entry = {"variant": name, "name": role, "status": "incomplete", "cleanup": {},
                     "binary": audit.binary(plan, build, name)}
            block["arms"].append(entry)
            private = []
            collect = private.append if name in ("socket", "cpu") else None
            start = time.monotonic_ns()
            try:
                with tempfile.TemporaryDirectory(dir=output) as scratch:
                    trial.exchange(docker, Path(scratch), payloads[name], entry, item["spec"],
                                   audit.view(plan, item, platform), collector=collect)
                if collect:
                    entry["observation"] = reduce_private(root, index, private)
                entry["wall_ns"] = time.monotonic_ns() - start
                audit.check_arm(entry, name, plan, item, platform, build)
                if platform is None:
                    platform = runner.platform(entry["ready"])
            except (Exception, KeyboardInterrupt, SystemExit):
                entry["status"] = "FAIL"
                raise
            finally:
                private.clear()
            print(index, item["phase"], name, round(entry["wall_ns"] / 1e9, 1), "loss",
                  *(round(x, 4) for x in entry["after"]["observed_loss_percent"].values()), flush=True)
        require(stage.identity() == source)
        block["status"] = "complete"
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        block.update(status="stopped", error=type(error).__name__)
        raise
    finally:
        ref.save(output / f"block-{index:02d}.json.gz", block)
    return block, platform


def run(output, stop, *, native=False):
    require(output.is_absolute() and output.resolve() == output and time.time() + 320 < stop)
    os.umask(0o077)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as working:
        root = Path(working)
        docker, version = box.daemon(root)
        plan, ordinary = prepare(docker, root, version, native=native)
        ref.save(output / "plan.json.gz", plan)
        payloads = dict.fromkeys(audit.CONTROLS, ordinary)
        platform = build = None
        training = []
        for item in plan["schedule"]:
            phase = item["phase"]
            if phase in plan["observers"] and phase not in payloads:
                payloads[phase] = variant(root, plan, plan["observers"][phase])
            if item["index"] == 5:
                del payloads["cpu"], payloads["socket"]
                build = train(root, plan, training)
                ref.save(output / "build.json.gz", build)
                payloads["pgo"] = variant(root, plan, build["candidate"])
            block, platform = capture(docker, output, root, plan, build, item, platform, payloads, stop)
            if item["index"] <= 4:
                training.append(block)
    result = audit.replay(output)
    ref.save(output / "summary.json.gz", result)
    print("Verified", result["successes"], result["primes"], "preserved", result["preserved"], ref.digest(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stop-epoch", required=True, type=int)
    parser.add_argument("--native-only", action="store_true", help="independent paired study without proxy controls")
    opts = parser.parse_args()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, mixed.interrupted)
    run(opts.output, opts.stop_epoch, native=opts.native_only)
