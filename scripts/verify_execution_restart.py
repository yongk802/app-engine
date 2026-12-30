"""Private Q-R03 managed child, Go edge and execution restart trial on macOS ARM64."""

import argparse
import asyncio
import hashlib
import inspect
import json
import logging
import os
import platform
import secrets
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from time import monotonic_ns as now

import httpx

import verify_transport_drain as drain
from http3_mcp_wire import CheckFailed, require
from verify_http3_lab import wait_until_closed
from verify_transport_drain import SECOND, diagnostics, managed

RECONNECT = 2 * SECOND
UNKNOWN = "Write outcome unknown. Check the saved state before deciding on a new write."
READ = {"app_id": managed.APP}
PHASES = ("preflight", "setup", "faults", "child_failure", "child_reconnect", "edge_failure", "edge_reconnect",
          "commit", "execution_reconnect", "retry", "revoke", "failure_exit", "restart_exit", "final_exit",
          "cleanup", "postflight", "complete")


def timeline(start, retired, ready, recovered):
    require(all(type(t) is int for t in (start, retired, ready, recovered))
            and 0 <= start <= retired <= start + drain.CLEANUP
            and start <= ready <= recovered <= ready + RECONNECT, "recovery timing")
    return {"retired_ns": retired - start, "ready_ns": ready - start,
            "reconnect_ns": recovered - ready, "recovered_ns": recovered - start}


def remember(progress, phase, **times):
    progress.setdefault("timings", {}).setdefault(phase, {}).update(times)


def partial(progress):
    """Project measurements only. No phase receives success credit after a failed trial."""
    result = {}
    for phase in ("managed_child", "go_edge", "execution", "final"):
        values = progress.get("timings", {}).get(phase, {})
        names = ("retired_ns", "ready_ns", "reconnect_ns", "recovered_ns", "drain_ns", "cleanup_ns")
        times = {name: values[name] for name in names
                 if type(values.get(name)) is int and 0 <= values[name] <= 2**63 - 1}
        if times:
            result[phase] = times
    receipt = progress.get("emergency_stop", {})
    flags = ("owner_reaped", "groups_gone", "recovery_attempted", "ledger_preserved")
    observed = {name: receipt[name] for name in flags if type(receipt.get(name)) is bool}
    if observed:
        result["emergency_stop"] = observed
    return result


def effects(root, expected):
    require((root / "effects").read_bytes() == expected, "lost or repeated fixture operation")


def snapshot(path, expected):
    stat = path.stat()
    require(not path.is_symlink() and stat.st_nlink == 1 and 0 < stat.st_size <= 1024, "save bounds")
    content = path.read_bytes()
    require(json.loads(content) == expected, "saved value changed")
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, content


def retry_once(wire, key, write, path, stamp, revision):
    request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
               "params": {"name": diagnostics.WRITE, "arguments": write}}
    result = diagnostics.exchange_rpc(wire, key, request, diagnostics.VERSION)["result"]
    require(result == {"isError": True, "content": [{"type": "text", "text": UNKNOWN}]},
            "missing explicit unknown outcome")
    saved = diagnostics.invoke(wire, key, diagnostics.READ, READ, 8)
    require(saved == {"state": write["state"], "revision": revision}
            and snapshot(path, write["state"]) == stamp, "retry changed state")


# Only the pre-approval disposable copy receives this endpoint. The runner
# supplies a private one-use value after confirming each launch's ownership.
HOOK = '''
from pathlib import Path

@app.post("/interrupt/{kind}")
async def interrupt(kind: str, request: Request):
    root = Path(__file__).resolve().parents[2]
    if kind not in ("C", "E") or await request.body() != (root / kind).read_bytes():
        raise HTTPException(403)
    with (root / "effects").open("ab") as sink:
        sink.write(kind.encode("ascii"))
    if kind == "C":
        os._exit(73)
    await asyncio.sleep(1)
    return {"complete": True}

'''


def watch_edge(root):
    # Invoked only inside the private launcher. Preserve the engine's bootstrap
    # stdin and readiness stdout. Only this parent polls, signals and reaps Go.
    edge = subprocess.Popen([str(root / "edge")], cwd=root)
    try:
        deadline = time.monotonic() + 55
        while edge.poll() is None:
            if (root / "effects").read_bytes() == b"CE":
                edge.kill()
                if edge.wait(timeout=2) == -signal.SIGKILL:
                    (root / "exit").write_bytes(b"reaped")
                    return 73
                return 74
            if time.monotonic() >= deadline:
                return 75
            time.sleep(0.01)
        return 76
    finally:
        if edge.poll() is None:
            edge.kill()
            edge.wait(timeout=2)


def seed(root, binary, digest):
    managed.seed_fixture(root)
    directory = root / "apps" / managed.APP
    server = directory / "server.py"
    source, guard, main = server.read_text().partition('if __name__ == "__main__":')
    require(guard, "unexpected fixture")
    server.write_text(source + HOOK + guard + main)
    start = directory / "start.sh"
    require(start.read_text().endswith(" server.py\n"), "unexpected launcher")
    start.write_text(start.read_text().rstrip() + " 2>>../../managed.log\n")
    (root / "effects").touch(exist_ok=False)
    edge = root / "edge"
    shutil.copyfile(binary, edge)
    require(hashlib.sha256(edge.read_bytes()).hexdigest() == digest, "edge changed")
    edge.chmod(0o700)
    script = root / "watch.py"
    script.write_text("import signal, subprocess, time\nfrom pathlib import Path\n"
                      + inspect.getsource(watch_edge) + "\nraise SystemExit(watch_edge(Path(__file__).parent))\n")
    shim = root / "supervise"
    shim.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", "-B", str(script)]) + "\n")
    shim.chmod(0o700)


def preflight(options):
    require(sys.platform == "darwin" and platform.machine() == "arm64" and os.geteuid() != 0,
            "unprivileged reference lane required")
    return drain.inputs(options)


class Trial:
    def __init__(self, root, options, digest):
        self.root = root
        self.hidden = []
        self.recovery = []
        self.session = None
        self.port, = diagnostics.deploy.free_ports(1)
        seed(root, options.edge, digest)
        self.env, ca = drain.environment(root, self.port, root / "edge")
        self.env.update(APP_ENGINE_HTTP3_ADVERTISE="0", APP_ENGINE_TRANSPORT_DIAGNOSTICS="1",
                        APP_ENGINE_PROCESS_ISOLATION="legacy", APP_ENGINE_ASGI_ADAPTER="0")
        self.origin = f"https://{drain.LOCAL}:{self.port}"
        self.trust = ssl.create_default_context(cafile=ca)
        self.wire = diagnostics.Wire(options.curl, self.origin + "/api/mcp", "3", ca)
        self.path = root / "state/saves/owner" / (managed.APP + ".json")

    async def open(self, suite):
        session, _ = await suite.open_session()
        self.hidden.extend([session["session_id"], session["launch_id"]])
        child = await suite.child_pid(session)
        owner, child = drain.owned_groups(self.root, self.groups[0], child, True)
        require(owner == self.groups[0] and child not in self.groups, "duplicate managed child")
        self.groups.append(child)
        if self.session:
            require(session["session_id"] != self.session["session_id"]
                    and (session["launch_id"] == self.session["launch_id"]) == (len(self.groups) == 3),
                    "unexpected session or launch reuse")
        self.session = session

    async def status(self, suite):
        url = f"{managed.API}/launches/{self.session['launch_id']}"
        response = await suite.client.get(url, headers=suite.admin_headers)
        return suite.checked(response, 200, "launch status").json()

    async def interrupt(self, suite, kind):
        token = secrets.token_hex(32)
        self.hidden.append(token)
        (self.root / kind).write_text(token)
        url = managed.session_path(self.session, "interrupt/" + kind)
        self.trigger = now()
        return await suite.client.post(url, headers=suite.app_headers, content=token.encode())

    async def faults(self, suite):
        response = await suite.client.post(managed.KEYS, headers=suite.admin_headers, json={
            "name": "restart", "apps": [managed.APP], "tools": [diagnostics.READ, diagnostics.WRITE]})
        self.grant = suite.checked(response, 200, "temporary grant").json()
        self.hidden.extend([self.grant["key"], self.grant["id"]])
        self.saved = diagnostics.invoke(self.wire, self.grant["key"], diagnostics.READ, READ, 1)
        require(self.saved == {"state": {}, "revision": hashlib.sha256(b"absent").hexdigest()},
                "nonempty initial state")
        initial = await self.status(suite)
        require(initial["state"] == "ready" and initial["started_at"], "missing initial generation")
        self.progress["phase"] = "child_failure"
        response = await self.interrupt(suite, "C")
        failure = suite.checked(response, 502, "child lost").json()["detail"]
        require(failure["code"] == "upstream_unavailable" and "outcome is unknown" in failure["message"],
                "missing unknown child outcome")
        effects(self.root, b"C")
        self.progress["phase"] = "child_reconnect"
        while True:
            status = await self.status(suite)
            if status["state"] == "ready" and status["started_at"] and status["started_at"] != initial["started_at"]:
                ready = now()
                break
            await asyncio.sleep(min(0.05, drain.remaining(self.trigger, drain.CLEANUP)))
        stale = await suite.client.get(managed.session_path(self.session, "health"), headers=suite.app_headers)
        require(suite.checked(stale, 409, "retired child").json()["detail"]["code"] == "stale_app_session",
                "missing stale refusal")
        await self.open(suite)
        recovered = now()
        require(drain.gone(self.groups[1]), "retired child group remains")
        old, new = self.app_ports()
        require(old != new, "ambiguous child listener")
        wait_until_closed(old)
        self.child = self.trigger, now(), ready, recovered
        remember(self.progress, "managed_child", **timeline(*self.child))
        effects(self.root, b"C")
        self.progress["phase"] = "edge_failure"
        try:
            await self.interrupt(suite, "E")
        except (httpx.ReadError, httpx.RemoteProtocolError):
            effects(self.root, b"CE")
            return
        raise CheckFailed("expected response loss during Go exit")

    def commit(self):
        key = self.grant["key"]
        prepared = diagnostics.invoke(self.wire, key, diagnostics.READ,
                                      {**READ, "execution_version": 1, "prepare_write": True}, 3)
        require(not self.path.exists() and prepared["execution_version"] == 1
                and diagnostics.ID.fullmatch(prepared["execution_id"])
                and prepared["revision"] == self.saved["revision"], "unexpected preparation")
        self.hidden.append(prepared["execution_id"])
        self.write = {**READ, "execution_version": 1, "execution_id": prepared["execution_id"],
                      "revision": prepared["revision"], "state": {"name": "synthetic-restart"}}
        reply = diagnostics.invoke(self.wire, key, diagnostics.WRITE, self.write, 4)
        require(reply["saved"] is True and reply["outcome"] == "committed" and reply["execution_version"] == 1
                and reply["execution_id"] == prepared["execution_id"]
                and reply["revision"] != prepared["revision"], "unexpected commit")
        self.stamp = snapshot(self.path, self.write["state"])
        revision = hashlib.sha256(self.stamp[3]).hexdigest()
        require(reply["revision"] == revision, "commit revision differs from saved bytes")
        self.saved = {"state": self.write["state"], "revision": revision}

    async def interact(self, generation, ready):
        if generation:
            saved = diagnostics.invoke(self.wire, self.grant["key"], diagnostics.READ, READ, 4 + generation)
            require(saved == self.saved, "authorized reconnect changed save")
            times = self.trigger, self.retired, ready, now()
            remember(self.progress, "go_edge" if generation == 1 else "execution", **timeline(*times))
            self.recovery.append(times)
            effects(self.root, b"CE")
        # Force a fresh client connection even across a managed-only restart.
        async with httpx.AsyncClient(base_url=self.origin, verify=self.trust, trust_env=False, timeout=6,
                                     limits=httpx.Limits(max_keepalive_connections=0)) as client:
            suite = managed.ManagedBenchmark(client, self.port, argparse.Namespace())
            if generation:
                stale = await client.get(managed.session_path(self.session, "health"), headers=suite.app_headers)
                require(suite.checked(stale, 404, "lost lease").json()["detail"] == "app session not found",
                        "old lease not retired")
            await suite.setup_approval()
            self.hidden.extend(suite.admin_headers.values())
            await self.open(suite)
            if generation == 0:
                await self.faults(suite)
            elif generation == 1:
                self.progress["phase"] = "commit"
                self.commit()
            else:
                self.progress["phase"] = "retry"
                retry_once(self.wire, self.grant["key"], self.write, self.path, self.stamp, self.saved["revision"])
                self.progress["phase"] = "revoke"
                response = await client.delete(f"{managed.KEYS}/{self.grant['id']}", headers=suite.admin_headers)
                suite.checked(response, 204, "revoke")
                diagnostics.exchange_rpc(self.wire, self.grant["key"], diagnostics.PING, diagnostics.VERSION,
                                         expected=401)

    def app_ports(self):
        content = drain.bounded_log(self.root / "managed.log", self.hidden)
        ports = list(map(int, drain.BIND.findall(content)))
        require(all(1024 <= port <= 65535 for port in ports), "invalid app listener")
        return ports

    def released(self, ports):
        apps = self.app_ports()
        require(apps and len(apps) == len(self.groups) - 1, "missing child listener")
        for app in apps:
            drain.released(self.root, self.groups[0], [*ports, app], True)

    def inspect_exit(self, generation, log):
        data = drain.bounded_log(log, self.hidden)
        app = drain.bounded_log(self.root / "managed.log", self.hidden)
        drain.uvicorn_exit(data, self.groups[0])
        offset = app.index(f"Started server process [{self.groups[-1]}]".encode())
        drain.uvicorn_exit(app[offset:], self.groups[-1])
        if generation == 0:
            require((self.root / "exit").read_bytes() == b"reaped"
                    and b"Go lab edge exited before shutdown (status 73)" in data
                    and f"Finished server process [{self.groups[1]}]".encode() not in app, "fault not witnessed")
            # The 502 is deliberate and Go cannot emit a shutdown sample after SIGKILL.
            rows = [json.loads(line.removeprefix(diagnostics.ENGINE_PREFIX)) for line in data.splitlines()
                    if line.startswith(diagnostics.ENGINE_PREFIX)]
            require([row["phase"] for row in rows] == ["runtime_ready", "draining", "stopped"]
                    and rows[-1]["reports"]["failures"] == 1 and rows[-1]["by_status"]["5xx"] == 1,
                    "unexpected runtime failure count")
            engine = rows[-1]
        else:
            engine, edge = diagnostics.parse(log, edge=True)
            require(any(row["protocol"] == "h3" for row in edge["traces"]), "missing H3 diagnostics")
        require(engine["cleanup"] == {"recovery_attempts": 0, "incomplete_launches": 0}
                and engine["reports"]["active"] == engine["reports"]["reaped"] == 0
                and set(engine["by_ingress"]) == {"edge"}, "incomplete execution shutdown")
        events = engine["executions"]
        launches = [e for e in events if e["event"] in ("ready", "stopping", "stopped", "failed")]
        expected = ["ready", "stopping"] * (len(self.groups) - 1) + ["stopped"]
        require([e["event"] for e in launches] == expected
                and len({e["execution"] for e in launches}) == 1 and launches[0]["execution"], "launch lifecycle")
        writes = [e["event"] for e in events if e["event"].startswith("write_")]
        require(writes == ([], ["write_prepared", "write_committed"], ["write_unknown"])[generation],
                "unexpected write count")

    def generation(self, index, progress):
        self.progress = progress
        log = self.root / f"runtime-{index}.log"
        edge = self.root / ("edge" if index else "supervise")
        env = {**self.env, "APP_ENGINE_HTTP3_EDGE_BINARY": str(edge)}
        engine = ports = None
        with log.open("xb") as output:
            try:
                with drain.defer_interrupts():
                    engine = subprocess.Popen([sys.executable, "-B", "-m", "app_engine"], cwd=drain.ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                              start_new_session=True)
                    self.groups = [engine.pid]
                ports = drain.ready(engine, log, self.port, True)
                ready = now()
                asyncio.run(asyncio.wait_for(self.interact(index, ready), timeout=30))
                require(now() - ready <= 30 * SECOND, "interaction deadline")
                progress["phase"] = ("failure_exit", "restart_exit", "final_exit")[index]
                retiring = ("go_edge", "execution", "final")[index]
                if index:
                    require(engine.poll() is None, "early engine exit")
                    self.trigger = now()
                    engine.terminate()
                    self.drain_ns = drain.await_exits(engine, self.groups, self.trigger, True)
                    remember(progress, retiring, drain_ns=self.drain_ns)
                else:
                    while engine.poll() is None or not all(map(drain.gone, self.groups)):
                        time.sleep(min(0.01, drain.remaining(self.trigger, drain.CLEANUP)))
                    require(engine.returncode == 1, "unexpected supervisor status")
                self.released(ports)
                self.retired = now()
                drain.remaining(self.trigger, drain.CLEANUP)
                remember(progress, retiring, retired_ns=self.retired - self.trigger)
                self.inspect_exit(index, log)
                (self.root / "managed.log").rename(self.root / f"managed-{index}.log")
            except BaseException:
                if engine is not None:
                    with drain.defer_interrupts():
                        progress["cleanup"] = "unconfirmed"
                        # Keep the same receipt if recovery itself raises.
                        progress["emergency_stop"] = {"recovery_attempted": False}
                        drain.emergency_stop(engine, self.root, self.groups, progress["emergency_stop"])
                        if ports and (self.root / "managed.log").exists():
                            self.released(ports)
                            progress["cleanup"] = "processes_released"
                raise


def exercise(options, digest, progress):
    with tempfile.TemporaryDirectory(prefix="app-engine-restart-") as work:
        root = Path(work).resolve()
        trial = Trial(root, options, digest)
        for index, phase in enumerate(("faults", "edge_reconnect", "execution_reconnect")):
            progress["phase"] = phase
            trial.generation(index, progress)
            if index == 1:
                graceful = trial.drain_ns
        progress["phase"] = "cleanup"
        effects(root, b"CE")
        require(snapshot(trial.path, trial.write["state"]) == trial.stamp, "final state changed")
    cleanup = now() - trial.trigger
    require(not root.exists() and 0 <= cleanup <= drain.CLEANUP, "final cleanup")
    remember(progress, "final", cleanup_ns=cleanup)
    progress["cleanup"] = "verified"
    return trial.child, *trial.recovery, graceful, trial.drain_ns, cleanup


def evidence(child, edge, execution, graceful, final, cleanup):
    require(all(type(t) is int and 0 <= t <= drain.DRAIN for t in (graceful, final))
            and type(cleanup) is int and final <= cleanup <= drain.CLEANUP, "shutdown timing")
    timings = [timeline(*times) for times in (child, edge, execution)]
    require(max(child[1], child[3]) <= edge[0] <= edge[1] <= edge[2] <= edge[3] <= execution[0]
            and execution[0] + graceful <= execution[1] <= execution[2], "interruption order")
    return {"managed_child": {**timings[0], "outcome": "unknown", "http": 502, "stale": 409, "effects": 1},
            "go_edge": {**timings[1], "outcome": "lost", "supervisor_exit": 1, "stale": 404, "effects": 1},
            "execution": {**timings[2], "outcome": "unknown", "committed": 1, "retries": 1, "stale": 404,
                          "unchanged_save": True, "revoke_http": 401, "drain_ns": graceful},
            "final": {"drain_ns": final, "cleanup_ns": cleanup, "live_groups": 0,
                      "ledger_entries": 0, "active_exchanges": 0}}


def measure(options):
    report = {"schema": "app-engine.execution-restart.v1", "test": "Q-R03", "go_default": False,
              "release": "BLOCKED", "status": "BLOCKED"}
    progress = {"phase": "preflight", "cleanup": "not_started"}
    try:
        inputs = preflight(options)
        progress.update(phase="setup", cleanup="unconfirmed")
        result = exercise(options, inputs["edge"]["sha256"], progress)
        progress["phase"] = "postflight"
        require(progress["cleanup"] == "verified" and preflight(options) == inputs, "inputs or cleanup")
        report.update(status="PASS", evidence=evidence(*result))
        progress["phase"] = "complete"
    except (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError):
        report["status"] = "BLOCKED" if progress["phase"] == "preflight" else "FAIL"
        if observations := partial(progress):
            report["partial"] = observations
        # HTTP and process exceptions can embed private fixture data.
        logging.error("Q-R03 restart trial %s", report["status"])
    phase, cleanup = progress["phase"], progress["cleanup"]
    report.update(phase=phase if phase in PHASES else "unconfirmed",
                  cleanup=cleanup if cleanup in ("verified", "processes_released", "not_started") else "unconfirmed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    options = parser.parse_args()
    options.curl = Path(shutil.which(str(options.curl)) or options.curl).absolute()
    options.edge = options.edge.absolute()
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    sys.path.insert(0, str(drain.ROOT))
    signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    report = measure(options)
    print(json.dumps(report, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
