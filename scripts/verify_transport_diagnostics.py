"""Check opt-in correlation through the real standalone listeners using throwaway state."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import platform
import re
import ssl
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import httpx

import benchmark_managed_transport as managed
from http3_mcp_lab import clean_output, environment, serving
from http3_mcp_wire import BROWSER, LOCAL, MACHINE, Wire, CheckFailed, exchange_rpc, require
from http3_private_fixture import build, deploy, service
from verify_http3_private_policy import go_build

ROOT = Path(__file__).resolve().parents[1]
ENGINE_PREFIX = b"app-engine diagnostics "
EDGE_PREFIX = b"app-engine edge diagnostics "
MARK = "nonpublic-diagnostic-fixture"
ID = re.compile("[0-9a-f]{32}")
READ, WRITE = "apps_read_state", "apps_write_state"
PING = {"jsonrpc": "2.0", "method": "ping", "id": 1}
VERSION = managed.PROTOCOL_VERSION


def invoke(wire, token, name, arguments, nonce):
    request = {"jsonrpc": "2.0", "id": nonce, "method": "tools/call",
               "params": {"name": name, "arguments": arguments}}
    response = exchange_rpc(wire, token, request, VERSION)
    require(not response["result"]["isError"], "unexpected scoped tool denial")
    return response["result"]["structuredContent"]


def prepare_and_retry(wires, key, hidden, root):
    args = {"app_id": managed.APP, "prepare_write": True}
    prepared = invoke(wires[0], key, READ, args, 23)
    hidden.append(prepared["execution_id"])
    write = {"app_id": managed.APP, "execution_id": prepared["execution_id"], "revision": prepared["revision"],
             "state": {"name": MARK}}
    path = root / "state/saves/owner" / (managed.APP + ".json")
    require(not path.exists(), "unexpected existing effect")
    one = invoke(wires[1], key, WRITE, write, 24)
    before = path.stat()
    repeat = invoke(wires[2], key, WRITE, write, 25)
    after = path.stat()
    require(one == repeat and one["outcome"] == "committed" and one["saved"] is True
            and before.st_ino == after.st_ino and before.st_mtime_ns == after.st_mtime_ns
            and json.loads(path.read_text()) == write["state"], "effect replay changed owner state")


async def managed_work(suite, hidden):
    session, _ = await suite.open_session()
    pid = None
    try:
        hidden.extend([session["session_id"], session["launch_id"]])
        pid = await suite.child_pid(session)
        upload = await suite.upload(session)
        events = await suite.stream(session, 10, 12)
        cancellation = await suite.cancellation(session, 4, pid)
    finally:
        cleanup = await suite.release_sessions([session], pid)
    return {"verified_upload_bytes": upload["bytes"], "events": events["event_count"],
            "cancel_observed_ms": cancellation["upstream_cancel_ms"],
            "same_child": cancellation["same_child_after_abort"], "launch": cleanup["launch_state"]}


async def managed_fixture(root, port, ca, curl, hidden):
    base = ("https" if ca else "http") + f"://{LOCAL}:{port}"
    trust = ssl.create_default_context(cafile=ca) if ca else True
    async with httpx.AsyncClient(base_url=base, verify=trust, trust_env=False, timeout=12) as client:
        suite = managed.ManagedBenchmark(client, port, argparse.Namespace(upload_bytes=1048576))
        await suite.setup_approval()
        hidden.extend(suite.admin_headers.values())
        key = await client.post(managed.KEYS, headers=suite.admin_headers, json={
            "name": "signals", "apps": [managed.APP], "tools": [READ, WRITE],
        })
        grant = suite.checked(key, 200, "temporary write grant").json()
        hidden.extend([grant["key"], grant["id"]])
        result = await managed_work(suite, hidden)
        versions = ("1.1", "2", "3") if ca else ("1.1",) * 3
        wires = [Wire(curl, base + "/api/mcp", protocol, ca) for protocol in versions]
        prepare_and_retry(wires, grant["key"], hidden, root)
        revoked = await client.delete(f"{managed.KEYS}/{grant['id']}", headers=suite.admin_headers)
        require(revoked.status_code == 204, "cannot revoke fixture grant")
        exchange_rpc(wires[-1], grant["key"], PING, VERSION, expected=401)
        health = await client.get("/api/engine?hidden=" + MARK, headers={"X-Request-ID": MARK})
        require(health.status_code == 200, "engine probe failed")
        return {**result, "unchanged_repeat": True, "post_revocation": 401}


def parse(path, *, edge):
    lines = path.read_bytes().splitlines()
    captures = [json.loads(line.removeprefix(ENGINE_PREFIX)) for line in lines if line.startswith(ENGINE_PREFIX)]
    require([r["phase"] for r in captures] == ["runtime_ready", "draining", "stopped"]
            and all(row["schema"] == "app-engine.diagnostics.v1" for row in captures), "runtime lifecycle")
    engine = captures[-1]
    require(engine["reports"]["active"] == 0 and engine["reports"]["failures"] == 0,
            "runtime error or unfinished exchange")
    require(len(engine["traces"]) <= 32 and len(engine["executions"]) <= 32, "unbounded diagnostic samples")
    trace_ids = [row["request_id"] for row in engine["traces"]]
    require(all(ID.fullmatch(rid) for rid in trace_ids) and len(set(trace_ids)) == len(trace_ids),
            "invalid request IDs")
    captured = [json.loads(line.removeprefix(EDGE_PREFIX)) for line in lines if line.startswith(EDGE_PREFIX)]
    require(len(captured) == int(edge), "edge diagnostic collection")
    if edge:
        edge_pairs(captured[0])
    return engine, (captured[0] if edge else None)


def lifecycle(engine, role):
    require(set(engine["by_ingress"]) == {role}, "wrong diagnostic ingress")
    require(engine["reports"]["completed"] == sum(engine["by_outcome"].values()), "exchange count mismatch")
    launches = [row for row in engine["executions"] if row["event"] in ("ready", "stopped")]
    require([item["event"] for item in launches] == ["ready", "stopped"]
            and launches[0]["execution"] == launches[1]["execution"] and launches[0]["execution"]
            and launches[0]["request_id"], "unpaired execution lifecycle")
    writes = [row for row in engine["executions"] if row["event"].startswith("write_")]
    require([w["event"] for w in writes] == ["write_prepared", "write_committed", "write_reused"]
            and len({w["execution"] for w in writes}) == 1 and writes[0]["execution"], "write correlation")
    by_id = {row["request_id"]: row for row in engine["traces"]}
    require(len({w["request_id"] for w in writes}) == 3
            and all(by_id[w["request_id"]]["route"] == "/api/mcp" for w in writes), "missing write request")
    return writes, by_id


def edge_pairs(edge):
    require(isinstance(edge, dict) and edge.get("schema") == "app-engine.edge.diagnostics.v1"
            and 1 <= len(edge["traces"]) <= 32, "edge schema or sample limit")
    require(all(edge["pressure"][name]["active"] == 0 for name in ("connections", "exchanges")),
            "edge did not drain")
    pairs, connections, streams = {}, {}, set()
    for row in edge["traces"]:
        require(set(row) == {"connection_id", "stream_ordinal", "request_id", "protocol",
                             "frontend", "backhaul", "duration_us", "outcome"}, "unexpected edge fields")
        for name in ("frontend", "backhaul"):
            require(isinstance(row[name], dict) and set(row[name]) == {"version", "alpn", "cipher", "group", "resumed"}
                    and row[name]["version"] == "TLS1.3" and row[name]["group"] == "X25519MLKEM768"
                    and row[name]["alpn"] in (("none", "http/1.1") if name == "backhaul"
                                              else ("none", "http/1.1", "h2", "h3"))
                    and row[name]["cipher"] in ("TLS_AES_128_GCM_SHA256", "TLS_AES_256_GCM_SHA384",
                                               "TLS_CHACHA20_POLY1305_SHA256") and row[name]["resumed"] is False,
                    "unverified strict parameters")
        conn, ordinal, trace = row["connection_id"], row["stream_ordinal"], row["request_id"]
        require(type(conn) is type(ordinal) is int and conn > 0 and ordinal > 0 and (conn, ordinal) not in streams,
                "repeated or invalid edge stream")
        require(row["protocol"] in ("http/1.1", "h2", "h3")
                and connections.setdefault(conn, row["protocol"]) == row["protocol"], "connection changed protocol")
        require(isinstance(trace, str) and ID.fullmatch(trace) and trace not in pairs, "missing or repeated edge ID")
        require(row["outcome"] in ("ok", "cancelled", "rejected", "error", "busy")
                and type(row["duration_us"]) is int and row["duration_us"] >= 0, "invalid edge outcome")
        streams.add((conn, ordinal))
        pairs[trace] = row
    return pairs


def join(engine, edge, role):
    writes, by_id = lifecycle(engine, role)
    result = []
    pairs = edge_pairs(edge) if role == "edge" else {}
    for operation, expected in zip(writes, ("http/1.1", "h2", "h3"), strict=True):
        identity = operation["request_id"]
        row = by_id[identity]
        require(row["status"] == 200 and row["outcome"] == "terminal_send_returned", "bad ASGI result")
        record = {"event": operation["event"], "execution": operation["execution"], "engine": row}
        if role == "edge":
            pair = pairs[identity]
            require(pair["protocol"] == expected and pair["outcome"] == "ok"
                    and pair["connection_id"] > 0 and pair["stream_ordinal"] > 0, "edge stream correlation")
            require(pair["frontend"]["alpn"] == expected, "unexpected application protocol")
            record["edge"] = pair
        result.append(record)
    return result


def owned_ledger(root, owner):
    processes = root / "state/runtime/processes"
    require(not root.is_symlink() and processes.resolve() == root.resolve() / "state/runtime/processes",
            "fixture directory mismatch")
    ledgers = list(processes.glob("*.json"))
    if not ledgers:
        return None
    # Use only this fixture's own ledger, including an exact owner and child
    # start-time check in recover(). Never signal a PID from a response.
    path = ledgers[0]
    require(type(owner) is int and owner > 1 and len(ledgers) == 1 and ID.fullmatch(path.stem)
            and not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1
            and path.stat().st_size <= 4096, "fixture ledger mismatch")
    content = path.read_bytes()
    require(json.loads(content)["engine"]["pid"] == owner, "fixture owner mismatch")
    return path, content


async def recover_fixture(root, owner):
    """A hard engine exit can strand a legacy child in a distinct process group."""
    owned = owned_ledger(root, owner)
    if owned is None:
        return
    processes = owned[0].parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    host = LocalHostAdapter(apps_roots=(root / "apps",), state_root=root / "state")
    runtime = DefaultAppEngineRuntime(host=host, subject=host.subject, runtime_root=processes.parent)
    try:
        reaped = await runtime.lifecycle.recover()
        require(len(reaped) == runtime.lifecycle.recovery_attempts and not list(processes.glob("*.json")),
                "managed child exit unconfirmed")
    finally:
        await runtime.close(0)
    raise CheckFailed("abnormal engine exit required managed process recovery")


@contextmanager
def launch(env, root, hidden):
    owner = None
    try:
        with serving(env, root, ROOT, hidden) as owner:
            yield
    finally:
        try:
            asyncio.run(recover_fixture(root, owner))
        finally:
            owned = owned_ledger(root, owner)
            if owned:
                path, content = owned
                hold = Path(tempfile.mkdtemp(prefix="app-engine-incomplete-"))
                # Preserve only the checked receipt. Never relocate a directory.
                with (hold / path.name).open("xb") as sink:
                    sink.write(content)


def local(root, role, options):
    root.mkdir(mode=0o700)
    port, = deploy.free_ports(1)
    edge = options.edge if role == "edge" else None
    env, ca = environment(root, port, edge)
    env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_PROCESS_ISOLATION="legacy",
               APP_ENGINE_ASGI_ADAPTER="1" if role == "asgi" else "0")
    hidden = [MARK]
    managed.seed_fixture(root)
    with launch(env, root, hidden):
        workload = asyncio.run(managed_fixture(root, port, ca, options.curl, hidden))
    engine, report = parse(root / "fixture.log", edge=bool(edge))
    sample = join(engine, report, role)
    data = {"workload": workload, "correlated": sample, "phases": ["runtime_ready", "draining", "stopped"],
            "runtime": {k: v for k, v in engine.items() if k not in ("traces", "executions")},
            "edge": {k: v for k, v in report.items() if k != "traces"} if report else None}
    clean_output(json.dumps(data).encode(), hidden)
    return data


def check_roles(by_role, edge):
    pairs = edge_pairs(edge)
    browser_trace = pairs[by_role["edge", 401]]
    require(by_role["gateway", 200] not in pairs and browser_trace["protocol"] == "h3"
            and browser_trace["frontend"]["alpn"] == "h3" and browser_trace["outcome"] == "rejected",
            "wrong attribution of public MCP")


def dedicated(root, options):
    lab = build(root, deploy.free_ports(4), options.edge, strict=True, udp=True)
    lab.env["APP_ENGINE_TRANSPORT_DIAGNOSTICS"] = "1"
    hidden = [lab.token, lab.env["APP_ENGINE_ADMIN_SECRET"], lab.env["APP_ENGINE_MCP_PROXY_SECRET"]]
    machine = Wire(options.curl, f"https://{MACHINE}:{lab.ports[1]}/api/mcp", "1.1",
                   str(lab.bundle / "atrium/ca.crt"), str(lab.bundle / "atrium/atrium-client"))
    browser = Wire(options.curl, f"https://{BROWSER}:{lab.ports[0]}/api/mcp", "3", str(lab.ca))
    with serving(lab.env, root, ROOT, hidden), service(lab, gateway=lab):
        exchange_rpc(browser, lab.token, PING, VERSION, expected=401)
        require(exchange_rpc(machine, lab.token, PING, VERSION)["result"] == {}, "dedicated MCP ping")
    engine, edge = parse(root / "fixture.log", edge=True)
    by_role = {(row["ingress"], row["status"]): row["request_id"] for row in engine["traces"]}
    check_roles(by_role, edge)
    return {"dedicated": 200, "browser": 401, "ingress": engine["by_ingress"], "role_separation": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", required=True, type=Path)
    parser.add_argument("--curl", required=True)
    options = parser.parse_args()
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    revision = deploy.command("git", "-C", ROOT, "rev-parse", "HEAD")
    meta = go_build(options.edge, "app-engine-http3-edge")
    require(meta["revision"] == revision and not deploy.command("git", "-C", ROOT, "status", "--porcelain"),
            "an unchanged checkout and matching Go build are required")
    profiles = {}
    with tempfile.TemporaryDirectory(prefix="signals-") as work:
        for role in ("direct", "asgi", "edge"):
            print("Checking", role, file=sys.stderr, flush=True)
            profiles[role] = local(Path(work) / role, role, options)
        print("Checking dedicated MCP", file=sys.stderr, flush=True)
        profiles["gateway"] = dedicated(Path(work) / "gateway", options)
    require(revision == deploy.command("git", "-C", ROOT, "rev-parse", "HEAD")
            and not deploy.command("git", "-C", ROOT, "status", "--porcelain"),
            "diagnostic sources changed during the run")
    print(json.dumps({"source": revision, "edge": meta, "platform": platform.platform(),
                      "python": platform.python_version(), "ssl": ssl.OPENSSL_VERSION,
                      "curl": deploy.command(options.curl, "-q", "--version").split()[1],
                      "profiles": profiles, "go_enabled_by_default": False, "status": "PASS",
                      "scope": "loopback diagnostic correlation and cleanup only"}, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logging.error("Observation check failed %s", str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__)
        sys.exit(1)
