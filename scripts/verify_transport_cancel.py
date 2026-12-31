"""Cancel an active synthetic SSE with a sibling, then verify a fresh connection."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import uvicorn

import benchmark_managed_transport as managed
import verify_transport_drain as drain
from http3_mcp_lab import clean_output, environment
from http3_mcp_wire import LOCAL, require

N, BLOCK, UPPER, FRESH = 200, 40, 100_000_000, 2_000_000_000
CODES = {"", "input", "setup", "initial", "target", "sibling", "overlap", "inactive", "probe", "timeout",
         "ordering", "integrity", "completion", "continuity", "connection", "close", "fresh", "gate", "restore"}


def number(v, lower, upper):
    return type(v) is int and lower <= v <= upper


def decode(data, profile, n):
    require(n in (2, BLOCK, N) and profile in drain.PROFILES and type(data) is dict
            and set(data) - {"failed"} == {"reason", "observations", "connections", "denied", "reconnect_ns"}
            and type(data["reason"]) is str and data["reason"] in CODES, "client schema")
    rows = data["observations"]
    require(type(rows) is list and len(rows) <= n, "invalid denominator")
    extra = {}
    if "failed" in data:
        partial = data["failed"]
        fields = {"upper_ns", "polls", "events", "sibling_later"}
        if data["reason"] == "timeout" and type(partial) is dict:
            fields.add("poll_elapsed_ns")
            require(number(partial.get("poll_elapsed_ns"), 1, 75 * drain.SECOND)
                    and partial.get("upper_ns") == 0, "unobserved cancellation")
        require(data["reason"] and len(rows) < n and type(partial) is dict and set(partial) == fields
                and number(partial["upper_ns"], 0, 75 * drain.SECOND) and number(partial["events"], 0, 200)
                and number(partial["polls"], 0, 500) and type(partial["sibling_later"]) is bool, "partial schema")
        extra["failed_ordinal"] = len(rows) + 1
    for row in rows:
        require(type(row) is dict and set(row) == {"upper_ns", "polls", "events", "sibling_later"}
                and number(row["upper_ns"], 1, 75 * drain.SECOND) and number(row["events"], 1, 199)
                and number(row["polls"], 1, 500) and type(row["sibling_later"]) is bool, "observation schema")
    require(number(data["connections"], 0, 32*n) and number(data["denied"], 0, 8)
            and number(data["reconnect_ns"], 0, 75 * drain.SECOND), "reconnect schema")
    if not data["reason"]:
        require(len(rows) == n and data["denied"] > 0 and data["reconnect_ns"] > 0, "missing outcomes")
        if profile in ("edge-h2", "edge-h3"):
            require(data["connections"] == 1, "multiplexing")
        else:
            require(data["connections"] >= 2, "H1 sibling connection")
    tail = sorted(r["upper_ns"] for r in rows)[189] if len(rows) == N and not data["reason"] else None
    return {**data, **extra, "p95_ns": tail, "unproved_overlap": sum(not r["sibling_later"] for r in rows)}


def on_time(data, cleanup_ns):
    return (not data["reason"] and not data["unproved_overlap"]
            and data["p95_ns"] is not None and data["p95_ns"] <= UPPER
            and data["reconnect_ns"] <= FRESH and 0 < cleanup_ns <= drain.CLEANUP)


def timing(blocks, n):
    width = min(n, BLOCK)
    require(n in (2, N) and len(blocks) == n // width
            and all(not b["client"]["reason"] and len(b["client"]["observations"]) == width for b in blocks),
            "incomplete series")
    rows = [row for b in blocks for row in b["client"]["observations"]]
    maximum = max(b["all_work_ns"] for b in blocks)
    summary = {"count": len(rows), "reason": "", "all_work_ns_max": maximum,
               "unproved_overlap": sum(not row["sibling_later"] for row in rows),
               "reconnect_ns": max(b["client"]["reconnect_ns"] for b in blocks),
               "p95_ns": sorted(r["upper_ns"] for r in rows)[189] if n == N else None}
    smoke = (n == 2 and not summary["unproved_overlap"] and 0 < maximum <= drain.CLEANUP
             and 0 < summary["reconnect_ns"] <= FRESH)
    summary["status"] = "SMOKE" if smoke else "PASS" if on_time(summary, maximum) else "FAIL"
    return summary


async def observe(root, client, args, hidden):
    process = None
    try:
        with drain.defer_interrupts():
            process = await asyncio.create_subprocess_exec(
                client, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=root, env={"GOMAXPROCS": "1"})
        output, errors = await asyncio.wait_for(process.communicate(json.dumps(args).encode()), timeout=80)
        clean_output(output, hidden)
        require(not errors and len(output) < 65536, "unexpected client output")
        return process.returncode, decode(json.loads(output), args["profile"], args["samples"])
    finally:
        if process is not None and process.returncode is None:
            with drain.defer_interrupts():
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await asyncio.wait_for(process.communicate(), timeout=2)


async def exercise(root, engine, profile, port, ca, options, groups, hidden, evidence):
    origin = f"{'https' if ca else 'http'}://{LOCAL}:{port}"
    trust = ssl.create_default_context(cafile=ca) if ca else True
    async with httpx.AsyncClient(base_url=origin, verify=trust, trust_env=False, timeout=10) as client:
        suite = managed.ManagedBenchmark(client, port, argparse.Namespace())
        await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        session, _ = await suite.open_session()
        hidden.extend([session["session_id"], session["launch_id"]])
        child = await suite.child_pid(session)
        groups[:] = drain.owned_groups(root, engine.pid, child, bool(ca))
        args = {"profile": profile, "port": port, "session": session["session_id"], "child": child,
                "root": await asyncio.to_thread(Path(ca).read_text) if ca else "", "samples": min(BLOCK, options.n)}
        evidence["stage"] = "client"
        # This process owns only the control connection. The engine, managed
        # child and independent client each have their own event loop.
        before_client = time.monotonic_ns()
        exit_code, data = await observe(root, options.client, args, hidden)
        evidence["client"] = data
        require(exit_code == 0 and not data["reason"], "incomplete observation series")
        evidence["stage"] = "lease"
        require(await suite.child_pid(session) == child, "managed identity changed before release")
        evidence["same_child_before_release"] = True
        start = time.monotonic_ns()
        release = await suite.release_sessions([session], child)
        require(release["launch_state"] == "stopped" and release["closed_sessions"] == 1
                and release["active_launches"] == 0 and release["child_exited"] is True, "release")
        evidence.update(lease_invalidated=True, stopped=True)
    return before_client, start


def audit(root, owner, child, ports, profile, hidden, n):
    log = root / "fixture.log"
    data = drain.bounded_log(log, hidden)
    app = drain.bounded_log(root / "managed.log", hidden)
    drain.uvicorn_exit(data, owner)
    drain.uvicorn_exit(app, child)
    child_port, = drain.BIND.findall(app)
    edge = profile.startswith("edge-")
    engine, report = drain.diagnostics.parse(log, edge=edge)
    counters = engine["reports"]
    role = profile.split("-")[0]
    # Diagnostic rings intentionally retain at most 32 traces. Check totals
    # against the mandatory exchanges, not the length of the trace sample.
    require(engine["cleanup"] == {"recovery_attempts": 0, "incomplete_launches": 0}
            and counters["active"] == counters["reaped"] == counters["failures"] == counters["limited"] == 0
            and counters["completed"] >= 7*n + 2 and engine["by_ingress"] == {role: counters["completed"]},
            "unfinished or missing exchanges")
    events = [e for e in engine["executions"] if e["event"] in {"ready", "stopping", "stopped", "failed"}]
    require([e["event"] for e in events] == ["ready", "stopping", "stopped"]
            and len({e["execution"] for e in events}) == 1
            and drain.diagnostics.ID.fullmatch(events[0]["execution"]), "managed lifecycle")
    prefix = b"app-engine edge resources "
    resources = [json.loads(line.removeprefix(prefix)) for line in data.splitlines() if line.startswith(prefix)]
    signals = drain.released(root, owner, [*ports, int(child_port)], edge)
    signals.update(runtime_active=0, exchanges=counters["completed"], recovery_attempts=0)
    if edge:
        require(len(resources) == 1 and report["completed"] >= 7*n + 2, "missing edge exchanges")
        resource, = resources
        for name in ("connections", "exchanges"):
            require(resource[name] == report["pressure"][name] and resource[name]["active"] == 0
                    and resource[name]["peak"] > 0 and resource[name]["refused"] == 0, "edge pressure")
        require(resource["response_buffers_allocated"] == resource["response_buffers_idle"] > 0,
                "retained response buffers")
        pairs = drain.diagnostics.edge_pairs(report)
        protocol = drain.ALPN[drain.PROFILES[profile]]
        require(any(p["protocol"] == p["frontend"]["alpn"] == protocol and p["outcome"] == "ok"
                    for p in pairs.values()), "protocol control missing")
        signals.update(edge_active=0, busy_buffers=0, edge_exchanges=report["completed"], alpn=protocol)
    else:
        require(not resources and report is None, "unexpected edge")
    return signals


def run_profile(profile, options, evidence, *, delivery=None):
    edge = profile.startswith("edge-")
    hidden = []
    with tempfile.TemporaryDirectory(prefix="app-engine-cancel-") as folder:
        root = Path(folder).resolve()
        port, = drain.diagnostics.deploy.free_ports(1)
        env, ca = environment(root, port, options.edge if edge else None)
        env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_PROCESS_ISOLATION="legacy",
                   APP_ENGINE_ASGI_ADAPTER=str(int(profile == "asgi")))
        if delivery is not None:
            delivery.configure(profile, env)
        managed.seed_fixture(root)
        launcher = root / "apps" / managed.APP / "start.sh"
        script = launcher.read_text()
        require(script.endswith(" server.py\n"), "managed command")
        launcher.write_text(script.rstrip() + " 2>../../managed.log\n")
        log = root / "fixture.log"
        engine = None
        with log.open("xb") as output:
            try:
                with drain.defer_interrupts():
                    engine = subprocess.Popen([sys.executable, "-B", "-m", "app_engine"], cwd=drain.ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                              start_new_session=True)
                    groups = [engine.pid]
                ports = drain.ready(engine, log, port, edge)
                evidence["stage"] = "approval"
                before, start = asyncio.run(exercise(root, engine, profile, port, ca, options, groups, hidden, evidence))
                evidence["stage"] = "shutdown"
                require(engine.poll() is None, "unexpected exit")
                shutdown = time.monotonic_ns()
                engine.terminate()
                evidence["shutdown_ns"] = drain.await_exits(engine, groups, shutdown, edge)
                evidence["stage"] = "audit"
                evidence["resources"] = audit(root, engine.pid, groups[1], ports, profile, hidden, min(BLOCK, options.n))
                if delivery is not None:
                    evidence["delivery"] = delivery.inspect(log)
            except BaseException:
                if engine is not None:
                    cleanup = evidence.setdefault("failure_cleanup", {})
                    with drain.defer_interrupts():
                        drain.emergency_stop(engine, root, groups, cleanup)
                raise
    end = time.monotonic_ns()
    evidence["cleanup_ns"] = end - start
    evidence["all_work_ns"] = end - before
    clean_output(json.dumps(evidence).encode(), hidden)
    evidence["stage"] = "complete"


def host():
    return [platform.system(), platform.machine()]


def checked_inputs(options):
    inputs = drain.inputs(options)
    inputs["client"] = drain.diagnostics.go_build(options.client, "app-engine-http3-edge/cmd/cancel-client")
    require(inputs["client"]["revision"] == inputs["source"], "mismatched client")
    return inputs


def observed_failure(blocks):
    """Keep a witnessed miss even if a subsequent block could not start."""
    over_limit = 0
    for block in blocks:
        data = block.get("client", {})
        if (block["stage"] in {"lease", "shutdown", "audit"} or block.get("all_work_ns", 0) > drain.CLEANUP
                or data.get("reason") in CODES - {"", "setup", "input"} or data.get("reconnect_ns", 0) > FRESH):
            return True
        for row in data.get("observations", []):
            if not row["sibling_later"]:
                return True
            over_limit += row["upper_ns"] > UPPER
    # Even if every remaining observation met the budget, eleven late
    # observations already put the 190th of 200 above the limit.
    return over_limit > N - 190


def measure(options):
    report = {"schema": "app-engine.cancel.v1", "status": "BLOCKED", "scope": "loopback-synthetic-legacy",
              "go_default": False, "release": "BLOCKED", "primary_impairment": "NOT TESTED",
              "samples": options.n, "clock": "Go monotonic cancellation to verified receipt upper bound (ns)",
              "platform": host(), "python": platform.python_version(),
              "openssl": ssl.OPENSSL_VERSION, "uvicorn": uvicorn.__version__,
              "profiles": {k: {"status": "NOT TESTED", "http": v} for k, v in drain.PROFILES.items()}}
    current = block = None
    try:
        require(report["platform"] == ["Darwin", "arm64"] and options.n in (2, N), "unsupported run")
        report["inputs"] = checked_inputs(options)
        for name, current in report["profiles"].items():
            current.update(status="BLOCKED", blocks=[])
            for ordinal in range(1, 1 + options.n // min(options.n, BLOCK)):
                block = {"ordinal": ordinal, "stage": "setup"}
                current["blocks"].append(block)
                run_profile(name, options, block)
            current.update(timing(current["blocks"], options.n))
        require(checked_inputs(options) == report["inputs"], "input drift")
        statuses = {entry["status"] for entry in report["profiles"].values()}
        report["status"] = "FAIL" if "FAIL" in statuses else "PASS" if options.n == N else "SMOKE"
    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError) as exc:
        report["error"] = type(exc).__name__
        if current and block and observed_failure(current["blocks"]):
            current["status"] = "FAIL"
        if any(p["status"] == "FAIL" for p in report["profiles"].values()):
            report["status"] = "FAIL"
        logging.error("Q-R02 measurement stopped (%s)", report["error"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--edge", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    options = parser.parse_args()
    options.n = 2 if options.smoke else N
    for key in ("client", "edge", "curl"):
        setattr(options, key, getattr(options, key).absolute())
    os.umask(0o077)
    if os.name == "posix":
        signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    os.environ.pop("SSLKEYLOGFILE", None)
    sys.path.insert(0, str(drain.ROOT))
    result = measure(options)
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(result["status"] in ("FAIL", "BLOCKED"))


if __name__ == "__main__":
    sys.exit(main())
