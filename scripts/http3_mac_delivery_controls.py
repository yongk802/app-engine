"""Balanced matched Mac controls, accounting and offline replay."""
from __future__ import annotations

import random
import re

from http3_static_cells import DELIVERY_WIRE, integer, require
import http3_delivery_caddy_mac as caddy
import run_http3_delivery_scheduling as trial
from run_http3_delivery_scheduling import lab, ref, screen, study

SCHEMA = "app-engine.delivery-mac-controls.v1"
ARMS = ("nginx", "caddy", "caddy2", "auto", "two")
N = 1024
BLOCKS = 20
METRICS = ("throughput", "cpu", "first_p95", "first_p99", "p95", "p99")


def protocols(name, workers):
    require(name in ARMS and workers in (4, 16))
    if name in caddy.OPTIONS:
        return ("h3",)
    tcp = ("h1", "h2") if workers == 4 else ("h2",)
    return tcp if name == "nginx" else (*tcp, "h3")


def schedule(workers, probe):
    require(workers in (4, 16) and type(probe) is bool)
    cases = trial.cases("warm")
    if workers == 4:
        cases.extend(trial.cases("fresh", ["small_json"]))
    cases = [cell | {"workers": workers} for cell in cases if cell["protocol"] in protocols("two", workers)]
    rows = []
    for i in range(2 if probe else BLOCKS):
        order = [ARMS[(j + i // 2) % 5] for j in (0, 1, 4, 2, 3)]
        shuffled = list(cases)
        random.Random(study.SEED + 100 * workers + i + 1).shuffle(shuffled)
        rows.append({"number": i + 1, "order": order if i % 2 == 0 else order[::-1],
                     "cases": shuffled, "n": 32 if probe else N})
    return rows


def profiles(spec, name):
    return [c for c in spec["cases"] if c["protocol"] in protocols(name, c["workers"])]


def check_plan(plan):
    env, builds = plan["environment"], plan["builds"]
    require(plan["schema"] == SCHEMA and plan["schedule"] == schedule(plan["workers"], plan["probe"]))
    require(plan["release"] == "BLOCKED" and plan["reference"] == lab.server.REFERENCE)
    require(plan["nginx"]["version"] == "1.31.7" and plan["caddy"] == caddy.CONTROL)
    require(env["go_default"] is False and env["tls"] == "hybrid-required" and env["host"]["cores"] == 16)
    require(env["client"]["sha256"] == lab.CLIENT_SHA and env["gates"] == ref.GATES)
    require(env["network"] == "loopback" and env["loss"] == 0 and env["toolchain"] == "go1.27.5")
    require(env["quic_go"] == trial.stage.QUIC[2] and re.fullmatch("[a-f0-9]{40}", env["source"]))
    require(plan["archives"].keys() == {env["source"], plan["reference"]})
    require(builds.keys() == {"auto", "two", "driver"} and len({v["sha256"] for v in builds.values()}) == 3)
    require(builds["driver"]["tags"] == ["appengine_cellh3"])
    for name in ("auto", "two"):
        require(builds[name]["tags"] == trial.TAGS and builds[name]["option"] == trial.OPTIONS[name])
    if plan["probe"]:
        require(plan["preflight"] is None)
    else:
        require(isinstance(plan["preflight"], str) and re.fullmatch("[a-f0-9]{64}", plan["preflight"]))


def observation(block, spec, plan):
    require(block["plan"] == ref.digest(plan) and block["number"] == spec["number"])
    require(block["status"] == "complete" and "error" not in block and integer(block["wall_ns"], 1))
    require([a["label"] for a in block["arms"]] == spec["order"])
    require(re.fullmatch("[a-f0-9]{64}", block["certificate_sha256"]))
    calibration = block["calibration"]
    screen.frozen._calibration(calibration)
    values, successes, primes = {}, 0, 0
    for arm in block["arms"]:
        label = arm["label"]
        require(arm["released"] is True and arm["tcp_released"] == 2 and arm["stack"] == ["engine", "edge"])
        require(arm["udp_rebound"] is (label != "nginx"))
        if label in ("auto", "two"):
            trial.accounting(arm, stress=plan["workers"] == 16)
        else:
            require(arm["name"] == label and "counters" not in arm and "workers" not in arm)
            require(arm.get("parallelism") == caddy.OPTIONS.get(label))
        metrics = values[label] = {}
        for c, profile in zip(arm["cells"], profiles(spec, label), strict=True):
            if plan["probe"]:
                result = screen.timings(c, profile, spec["n"], wire=DELIVERY_WIRE)
                cpu = screen.frozen._cpu(c, ("engine", "edge"), calibration)
                require(result and cpu and cpu > 0)
                result["cpu"] = cpu
            else:
                result = screen.observe(c, profile, N, calibration, wire=DELIVERY_WIRE)
                require(result)
                result["p99"] = c["p99_ns"]
                result["first_p99"] = screen.cells._stats(c["ttfb_ns"])["p99_ns"]
                require(all(result[k] > 0 for k in METRICS))
            metrics[screen.cell_key(profile)] = result
            successes += c["successes"]
            primes += len(c["primes"])
    return {"number": spec["number"], "arms": values, "successes": successes, "primes": primes}


def comparisons(blocks):
    effects = {}

    def compare(a, ap, b, bp):
        pair = effects.setdefault(f"{a}.{ap}/{b}.{bp}", {})
        for key in sorted(blocks[0]["arms"][a]):
            if not key.startswith(ap + "-"):
                continue
            control = bp + key[2:]
            matches = [(block["arms"][a][key], block["arms"][b][control]) for block in blocks]
            pair[key] = {k: screen.interval(k, [x[k] / y[k] for x, y in matches], count=BLOCKS) for k in METRICS}
        require(pair)

    compare("caddy2", "h3", "caddy", "h3")
    for proto in ("h1", "h2", "h3"):
        if proto == "h1" and not any(k.startswith("h1-") for k in blocks[0]["arms"]["auto"]):
            continue
        compare("two", proto, "auto", proto)
        for name in ("auto", "two"):
            compare(name, proto, "nginx", "h2" if proto == "h3" else proto)
            if proto == "h3":
                for c in caddy.OPTIONS:
                    compare(name, proto, c, proto)
    return effects


def replay(folder, preflight=None):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    if not plan["probe"]:
        require(preflight is not None and plan["preflight"] == ref.digest(replay(preflight)))
        first = ref.load(preflight / "plan.json.gz")
        require(first == plan | {"probe": True, "preflight": None, "schedule": schedule(plan["workers"], True)})
    blocks, certs = [], set()
    for spec in plan["schedule"]:
        block = ref.load(folder / f"block-{spec['number']:02d}.json.gz")
        require(block["certificate_sha256"] not in certs)
        certs.add(block["certificate_sha256"])
        blocks.append(observation(block, spec, plan))
    cases = 40 if plan["workers"] == 4 else 21
    successes = sum(b["successes"] for b in blocks)
    primes = sum(b["primes"] for b in blocks)
    require(successes == len(blocks) * cases * plan["schedule"][0]["n"])
    require(primes == len(blocks) * (120 if plan["workers"] == 4 else 336))
    return {"schema": SCHEMA, "plan": ref.digest(plan), "complete": True, "release": "BLOCKED",
            "go_default": False, "successes": successes, "primes": primes, "blocks": blocks,
            "comparisons": {} if plan["probe"] else comparisons(blocks)}
