"""Managed cancellation and active drain with the opt-in scheduler treatments."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path
import os
import signal
import sys
import tempfile

import run_http3_delivery_scheduling as trial
from run_http3_delivery_scheduling import ARMS, lab, ref, stage, study, cells, require
import verify_transport_cancel as cancel
import verify_transport_drain as drain

SCHEMA = "app-engine.delivery-scheduling-safety.v1"
PROFILES = ("edge-h1", "edge-h2", "edge-h3")


def design():
    result = []
    for i, spec in enumerate(trial.schedule()[:6]):
        offset = i % len(PROFILES)
        result.append({"number": i + 1, "operation": "cancel" if i < 5 else "drain",
                       "profiles": list(PROFILES[offset:] + PROFILES[:offset]), "order": spec["order"]})
    return result


def check_delivery(receipt, name):
    trial.parallelism(receipt["parallelism"], name)
    require(receipt.keys() == {"parallelism", "counters", "workers"})
    totals = study.counters(ref.packed(receipt["counters"]), False, study.WORKER)
    require(lab.clean(totals))
    leases = totals["private_reads"]
    require(not any(leases[k] for k in (*study.IDENTITY_FIELDS, "dials", "hits", "peak_idle")))
    require(not leases.get("late_empty_fresh"))
    report = study.worker_snapshot(receipt["workers"])
    require(report == dict.fromkeys(report, 0) | {"limit": 8, "chunk": 65536})


class Delivery:
    def __init__(self, name):
        require(name in ARMS)
        self.name = name

    def configure(self, profile, env):
        require(profile in PROFILES and env["APP_ENGINE_TRANSPORT_PROFILE"] == "go-lab")
        require(env["APP_ENGINE_NATIVE_HTTP3"] == env["APP_ENGINE_TRANSPORT_DIAGNOSTICS"] == "1")
        require(env["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required")
        env.update(APP_ENGINE_HTTP3_STATIC_LAB="1", APP_ENGINE_HTTP3_STATIC_WORKER="1",
                   APP_ENGINE_HTTP3_ADVERTISE="0")

    def inspect(self, log):
        totals = lab.counters(log, False, study.WORKER)
        prefix = b"app-engine file resources "
        with log.open("rb") as stream:
            row, = (s[len(prefix):] for s in stream if s.startswith(prefix))
        receipt = {"counters": totals, "workers": study.worker_snapshot(cells.decode(row, 1024)),
                   "parallelism": trial.read_parallelism(log.parent, self.name, filename=log.name)}
        check_delivery(receipt, self.name)
        return receipt


def options(root, name, curl):
    return argparse.Namespace(client=root / "cancel-client", edge=root / name, curl=curl, n=cancel.N)


def pins(root, curl):
    return {name: cancel.checked_inputs(options(root, name, curl)) for name in ARMS}


def inputs(root, curl):
    revision = stage.identity()
    require(curl.is_absolute() and curl.is_file())
    stage.run("go", "build", "-p", "1", "-mod=readonly", "-trimpath", "-o", root / "cancel-client",
              "./cmd/cancel-client", cwd=stage.ROOT / "scripts/http3-edge", directory=root, seconds=240)
    builds = {k: trial.edge(root, k, revision, audit=True) for k in ARMS}
    return {"schema": SCHEMA, "source": revision, "host": ref._host(), "inputs": pins(root, curl), "builds": builds,
            "network": "loopback", "loss": 0, "advertise": False, "release": "BLOCKED", "go_default": False,
            "schedule": design()}


def check_plan(plan):
    require(plan["schema"] == SCHEMA and plan["release"] == "BLOCKED" and plan["go_default"] is False)
    require(plan["schedule"] == design() and plan["advertise"] is False and plan["host"]["cores"] == 16)
    require(plan["network"] == "loopback" and plan["loss"] == 0)
    require(plan["inputs"].keys() == plan["builds"].keys() == set(ARMS))
    require(len({v["sha256"] for v in plan["builds"].values()}) == len(ARMS))
    for name in ARMS:
        data = plan["inputs"][name]
        build = plan["builds"][name]
        require(build["option"] == "audit-" + trial.OPTIONS[name] and build["tags"] == trial.TAGS)
        require(data["source"] == data["edge"]["revision"] == data["client"]["revision"] == plan["source"])
        require(data["frozen"] == drain.FROZEN and data["edge"]["sha256"] == build["sha256"])
        require(all(data[key] == plan["inputs"]["auto"][key] for key in ("client", "curl", "curl_sha256")))


def check_row(row, operation, name, profile):
    require(row["name"] == name and row["profile"] == profile and "error" not in row)
    check_delivery(row["delivery"], name)
    resources = row["resources"]
    require(resources["tcp_refused"] == 3 and resources["udp_rebound"] == 1)
    require(all(resources[k] == 0 for k in ("ledger_entries", "live_process_groups", "runtime_active",
                                            "edge_active", "recovery_attempts")))
    alpn = drain.ALPN[drain.PROFILES[profile]]
    if operation == "cancel":
        require(resources["alpn"] == alpn and resources["busy_buffers"] == 0)
        require(row["stage"] == "complete" and row["lease_invalidated"] and row["stopped"])
        require(row["same_child_before_release"] is True and 0 < row["shutdown_ns"] <= drain.DRAIN)
        require(0 < row["cleanup_ns"] <= row["all_work_ns"] <= drain.CLEANUP)
        client = row["client"]
        base = {k: client[k] for k in ("reason", "observations", "connections", "denied", "reconnect_ns")}
        require(cancel.decode(base, profile, cancel.BLOCK) == client and not client["reason"])
        require(not client["unproved_overlap"] and client["reconnect_ns"] <= cancel.FRESH)
    else:
        require(operation == "drain")
        drain.check_times(row)
        require(row["engine_exit"] == 0 and resources["frontend_alpn"] == alpn)
        require(all(resources[k + "_version"] == "TLS1.3" and resources[k + "_group"] == "X25519MLKEM768"
                    and resources[k + "_resumed"] is False for k in ("frontend", "private")))
        require(resources["stream_status"] == 200 and resources["busy_response_buffers"] == 0)
        require(row["events"] == drain.COUNT and row["bytes"] == drain.BODY_SIZE)
        require(row["sha256"] == hashlib.sha256(b"".join(drain.FRAMES)).hexdigest())
        require(row["request_ns"] <= row["first_ns"] <= 0 and 1 <= row["emitted_when_probed"] < drain.COUNT)
        require(row["sent_ns"] < row["request_ns"] + (drain.COUNT - 1) * drain.INTERVAL_MS * 1_000_000)


def replay(folder):
    plan = ref.load(folder / "plan.json.gz")
    check_plan(plan)
    profiles = {k: {p: [] for p in PROFILES} for k in ARMS}
    drains = {k: {} for k in ARMS}
    for spec in plan["schedule"]:
        block = ref.load(folder / f"block-{spec['number']:02d}.json.gz")
        require(block["plan"] == ref.digest(plan) and block["number"] == spec["number"])
        require(block["status"] == "complete" and "error" not in block)
        pairs = [(name, p) for p in spec["profiles"] for name in spec["order"]]
        for row, (name, profile) in zip(block["rows"], pairs, strict=True):
            check_row(row, spec["operation"], name, profile)
            if spec["operation"] == "cancel":
                profiles[name][profile].append(row)
            else:
                drains[name][profile] = row["drain_ns"]
    summary = {name: {p: cancel.timing(rows, cancel.N) for p, rows in series.items()}
               for name, series in profiles.items()}
    return {"schema": SCHEMA, "plan": ref.digest(plan), "go_default": False, "release": "BLOCKED",
            "cancel": summary, "drain_ns": drains,
            "within_bounds": all(r["status"] == "PASS" for cells in summary.values() for r in cells.values())}


def capture(root, curl, output, plan, spec):
    operation = spec["operation"]
    block = {"number": spec["number"], "plan": ref.digest(plan), "rows": [], "status": "incomplete"}
    try:
        for profile in spec["profiles"]:
            for name in spec["order"]:
                row = {"name": name, "profile": profile}
                block["rows"].append(row)
                runner = cancel if operation == "cancel" else drain
                runner.run_profile(profile, options(root, name, curl), row, delivery=Delivery(name))
                check_row(row, operation, name, profile)
                print(spec["number"], operation, profile, name, "verified", flush=True)
        require(pins(root, curl) == plan["inputs"])
        block["status"] = "complete"
    except (Exception, KeyboardInterrupt, SystemExit, asyncio.CancelledError) as exc:
        block.update(error=type(exc).__name__, status="stopped")
        raise
    finally:
        ref.save(output / f"block-{spec['number']:02d}.json.gz", block)


def run(output, curl):
    require(output.is_absolute() and output.resolve() == output)
    stage.new_folder(output, stage.ROOT)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        root = Path(folder)
        plan = inputs(root, curl)
        check_plan(plan)
        ref.save(output / "plan.json.gz", plan)
        for spec in plan["schedule"]:
            capture(root, curl, output, plan, spec)
    result = replay(output)
    ref.save(output / "summary.json.gz", result)
    require(result["within_bounds"])
    print("Verified managed cancellation and active drain within the loopback budgets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    signal.signal(signal.SIGTERM, drain.managed.terminate_benchmark)
    sys.path.insert(0, str(drain.ROOT))
    run(args.output, args.curl.resolve(strict=True))
