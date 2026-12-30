"""Q-S09 counted, synthetic loopback observations. No release or deployment credit."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

import http3_private_fixture as private
import verify_execution_ack as ack
import verify_transport_diagnostics as diag
from http3_mcp_wire import CheckFailed, Wire, exchange_rpc, require

ROLES = ("direct", "asgi", "edge", "gateway")
PREFIXES = {"runtime": diag.ENGINE_PREFIX, "edge": diag.EDGE_PREFIX, "resources": b"app-engine edge resources "}
TRACE_FIELDS = {"ingress", "route", "asgi_http", "request_id", "outcome", "status", "raised", "active",
                "duration_us", "response_start_us", "first_body_us", "max_send_us", "request_bytes", "response_bytes"}
FIXED = {"schema": "app-engine.redaction.v1", "test_id": "Q-S09", "release": "BLOCKED",
         "scope": "synthetic-loopback-mcp-only", "go_default": False}


class Unsafe(CheckFailed):
    """Refuse to export any portion of an unsafe capture."""


def check(data, hidden, lab=None):
    try:
        diag.clean_output(data, hidden)
        if lab is not None:
            private.scan(data, lab)
    except (CheckFailed, private.Blocked):
        raise Unsafe("unverified capture") from None


def check_startup_audit(data, hidden, lab):
    """The public fixture starts once and performs no user or approval changes."""
    require(0 < len(data) <= 1024 and data.endswith(b"\n") and data.count(b"\n") == 1,
            "incomplete public audit")
    try:
        record = json.loads(data, object_pairs_hook=ack.unique)
        check(json.dumps(record, allow_nan=False).encode(), hidden, lab)
        stamp = record["at"]
        parsed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z")
        require(parsed.strftime("%Y-%m-%dT%H:%M:%SZ") == stamp, "invalid audit time")
    except (KeyError, TypeError, ValueError):
        raise CheckFailed("invalid public audit") from None
    require(record == {"at": stamp, "event": "engine.start", "layout": "subdomain",
                       "origin": lab.env["APP_ENGINE_PUBLIC_ORIGIN"]}, "unexpected public audit")


def scan(root, role, hidden, lab=None):
    """Count actual files, separately attributing bytes embedded in the combined output."""
    require(role in ROLES and (role == "gateway") == (lab is not None) and hidden and all(hidden),
            "incomplete scan configuration")
    files = {"engine": root / ("engine.log" if lab else "fixture.log")}
    if lab:
        files["nginx"] = root / "nginx.log"
        files["audit"] = root / "state/audit.log"
    found = {p for p in root.rglob("*") if p.suffix in (".log", ".jsonl")}
    require(found == set(files.values()), "unexpected log inventory")
    sizes, embedded = {}, {}
    for name, path in files.items():
        require(path.is_file() and path.resolve() == root.resolve() / path.relative_to(root)
                and path.stat().st_nlink == 1, "unowned log")
        with path.open("rb") as stream:
            data = stream.read(262144)
        check(data, hidden, lab if name in ("nginx", "audit") else None)
        sizes[name] = len(data)
        if name == "audit":
            # The live preflight is POSIX-only. Offline content tests also run on Windows.
            if os.name == "posix":
                require(path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                        "unexpected public audit permissions")
            check_startup_audit(data, hidden, lab)
        if name == "engine":
            for kind, prefix in PREFIXES.items():
                rows = [line for line in data.splitlines(keepends=True) if line.startswith(prefix)]
                expected = 3 if kind == "runtime" else int(role in ("edge", "gateway"))
                require(len(rows) == expected, "missing or duplicate diagnostic")
                for line in rows:
                    record = json.loads(line.removeprefix(prefix), object_pairs_hook=ack.unique)
                    require(line.endswith(b"\n") and isinstance(record, dict), "incomplete diagnostic")
                    # Check decoded string values too. Do not count the same bytes twice.
                    check(json.dumps(record, separators=(",", ":"), allow_nan=False).encode(), hidden)
                embedded[kind] = {"records": len(rows), "bytes": sum(map(len, rows))}
    return {"files": sizes, "embedded": embedded, "canaries": len(set(hidden))}


def schedule(role):
    statuses = [(role, "/api/mcp", status) for status in (200, 200, 200, 401)]
    if role == "edge":
        statuses.extend([("edge", "/api/mcp", 401)] * 2)
    elif role == "gateway":
        statuses.insert(0, ("edge", "/api/mcp", 401))
        statuses.extend([("gateway", "/api/mcp", 200), ("gateway", "/api/mcp", 401)])
    if role in ("edge", "gateway"):
        # The supervisor checks readiness through only the private edge listener.
        statuses.insert(0, ("edge", "/api/engine", 200))
    return statuses


def edge_metadata(role, edge, traces):
    if role in ("direct", "asgi"):
        require(edge is None, "unexpected edge report")
        return []
    pairs = diag.edge_pairs(edge)
    rows = [t for t in traces if t["route"] == "/api/mcp" and t["ingress"] == "edge"]
    expected = ("http/1.1", "h2", "h3") * 2 if role == "edge" else ("h3",)
    require(edge["completed"] == len(pairs) == len(rows) == len(expected), "incomplete edge count")
    result = []
    for row, protocol in zip(rows, expected, strict=True):
        pair = pairs.get(row["request_id"])
        require(pair and pair["protocol"] == pair["frontend"]["alpn"] == protocol
                and pair["outcome"] == ("ok" if row["status"] == 200 else "rejected"), "unmatched edge trace")
        # edge_pairs rejects unknown keys and values on both hops.
        result.append({"status": row["status"], "frontend": pair["frontend"], "backhaul": pair["backhaul"]})
    return result


def correlate(role, engine, edge, hidden):
    traces = engine["traces"]
    ids = [row["request_id"] for row in traces]
    require(role in ROLES and engine["reports"]["completed"] == len(set(ids)) == len(ids) <= 32
            and all(diag.ID.fullmatch(value) for value in ids)
            and engine["by_ingress"] == Counter(row["ingress"] for row in traces)
            and [(t["ingress"], t["route"], t["status"]) for t in traces] == schedule(role)
            and all(set(t) <= TRACE_FIELDS and type(t["status"]) is int
                    and t["outcome"] == "terminal_send_returned" and t["raised"] is False for t in traces),
            "incomplete exchange evidence")
    mcp = [t for t in traces if t["route"] == "/api/mcp"]
    writes = engine["executions"]
    expected = [t["request_id"] for t in mcp if t["ingress"] == role][:3]
    require([w["event"] for w in writes] == ["write_prepared", "write_committed", "write_reused"]
            and all(set(w) == {"event", "request_id", "execution"} for w in writes)
            and [w["request_id"] for w in writes] == expected
            and len({w["execution"] for w in writes}) == 1 and isinstance(writes[0]["execution"], str)
            and diag.ID.fullmatch(writes[0]["execution"]), "unpaired write")
    hidden.extend([*ids, writes[0]["execution"]])
    tls = edge_metadata(role, edge, traces)
    return {"mcp_200": sum(t["status"] == 200 for t in mcp), "mcp_401": sum(t["status"] == 401 for t in mcp),
            "write_events": len(writes), "joined_edge": len(tls), "edge_tls": tls}


def seed(root, hidden):
    from app_engine.scoped_keys import ScopedKeys

    scope = "scope-" + secrets.token_hex(12)
    target = root / "apps" / scope
    target.mkdir(parents=True)
    (target / "app.json").write_text(json.dumps({"id": scope, "label": "Synthetic", "icon": "S"}))
    (target / "index.html").write_text("<!doctype html>")
    grant = ScopedKeys(root / "state").create("synthetic", [scope], [diag.READ, diag.WRITE])
    hidden.extend([scope, grant["key"], grant["id"]])
    return scope, grant["key"]


def requests(root, wires, app, key, hidden, *, browser=None):
    payload = "payload-" + secrets.token_hex(16)
    denied = "invalid-" + secrets.token_hex(16)
    hidden.extend([payload, denied])
    if browser:
        exchange_rpc(browser, key, {**diag.PING, "id": payload}, diag.VERSION, expected=401)
    prepare_wire, write_wire, replay_wire = wires * 3 if len(wires) == 1 else wires
    read = diag.invoke(prepare_wire, key, diag.READ, {"app_id": app, "prepare_write": True}, 1)
    require(isinstance(read["execution_id"], str) and diag.ID.fullmatch(read["execution_id"]),
            "missing execution canary")
    hidden.append(read["execution_id"])
    write = {"app_id": app, "execution_id": read["execution_id"], "revision": read["revision"],
             "state": {"name": payload}}
    first = diag.invoke(write_wire, key, diag.WRITE, write, 2)
    replay = diag.invoke(replay_wire, key, diag.WRITE, write, 3)
    require(first == replay and first["saved"] is True and first["outcome"] == "committed",
            "unverified prepared write")
    for wire in wires:
        exchange_rpc(wire, denied, {"jsonrpc": "2.0", "method": "tools/call", "id": 4,
                                   "params": {"name": diag.WRITE, "arguments": write}}, diag.VERSION, expected=401)
    saved = root / "state/saves/owner" / (app + ".json")
    require(json.loads(saved.read_bytes()) == write["state"], "unexpected saved payload")
    return denied


def machine_tls(lab, key, denied):
    result = []
    for status, token in ((200, key), (401, denied)):
        row = private.listing(lab, expected=status, token=token)
        require(row["machine_accepted"] is True and row["client_cert_presented"] is True
                and row["tls"] == "TLSv1.3" and row["group"] == "X25519" and row["cipher"] in private.CIPHERS
                and row["authentication"] == "rsa_pss_rsae_sha256" and row["alpn"] in (None, "http/1.1"),
                "unverified gateway metadata")
        result.append({"status": status, **{k: row[k] for k in ("tls", "group", "cipher", "authentication", "alpn")}})
    return result


def dedicated(root, options, hidden):
    lab = private.build(root, diag.deploy.free_ports(4), options.edge, strict=True, udp=True)
    scope, key = seed(root, hidden)
    lab.env.update(APP_ENGINE_PUBLIC_APPS=scope, APP_ENGINE_TRANSPORT_DIAGNOSTICS="1")
    hidden.extend([lab.token, lab.env["APP_ENGINE_ADMIN_SECRET"], lab.env["APP_ENGINE_MCP_PROXY_SECRET"]])
    private.configure_gateway(lab, lab)
    machine = Wire(options.curl, f"https://{diag.MACHINE}:{lab.ports[1]}/api/mcp", "1.1",
                   str(lab.bundle / "atrium/ca.crt"), str(lab.bundle / "atrium/atrium-client"))
    browser = Wire(options.curl, f"https://{diag.BROWSER}:{lab.ports[0]}/api/mcp", "3", str(lab.ca))
    nginx = ["nginx", "-p", f"{root}/", "-c", str(root / "nginx.conf"), "-e", "stderr"]
    env = {"PATH": os.environ["PATH"], "HOME": str(root)}
    with ack.process([sys.executable, "-B", "-m", "app_engine"], lab.env, root / "engine.log", hidden) as engine, \
            ack.process(nginx, env, root / "nginx.log", hidden) as gateway:
        ports = ack.ready(lab, engine, gateway)
        denied = requests(root, [machine], scope, key, hidden, browser=browser)
        listing = machine_tls(lab, key, denied)
    return lab, ports, listing


def local(root, role, options, hidden):
    root.mkdir(mode=0o700)
    port, = diag.deploy.free_ports(1)
    edge = role == "edge"
    env, ca = diag.environment(root, port, options.edge if edge else None)
    env.update(APP_ENGINE_TRANSPORT_DIAGNOSTICS="1", APP_ENGINE_ASGI_ADAPTER=str(int(role == "asgi")))
    scope, key = seed(root, hidden)
    url = f"{'https' if edge else 'http'}://{diag.LOCAL}:{port}/api/mcp"
    wires = [Wire(options.curl, url, version, ca) for version in (("1.1", "2", "3") if edge else ("1.1",))]
    path = root / "fixture.log"
    with ExitStack() as stack:
        if edge:
            owner = stack.enter_context(ack.process([sys.executable, "-B", "-m", "app_engine"], env, path, hidden))
            ports = ack.drain.ready(owner, path, port, True)
        else:
            # Uvicorn may restore and re-raise SIGTERM after orderly shutdown.
            pid = stack.enter_context(diag.serving(env, root, diag.ROOT, hidden))
            ports = [port]
        requests(root, wires, scope, key, hidden)
    if not edge:
        ack.drain.uvicorn_exit(ack.drain.bounded_log(path, hidden), pid)
    return None, ports, []


def profile(root, role, options, hidden):
    edge = role in ("edge", "gateway")
    lab, ports, listing = (dedicated(root, options, hidden) if role == "gateway"
                           else local(root, role, options, hidden))
    tcp, udp = ack.drain.probe_listeners(ports, udp=edge)
    require(len(set(ports)) == len(ports) == (4 if lab else 1 + int(edge)) and tcp == ["refused"] * len(ports)
            and (not edge or udp == "rebound"), "unverified listener cleanup")
    result = scan(root, role, hidden, lab)
    engine, report = diag.parse(root / ("engine.log" if lab else "fixture.log"), edge=edge)
    result.update(correlate(role, engine, report, hidden), tcp_released=len(tcp), udp_rebound=int(edge))
    if lab:
        result["machine_listing_tls"] = listing
    return result


def inputs(options):
    info = ack.inputs(options.edge)
    other = ack.drain.inputs(options)
    require(other["source"] == info["source"] and other["edge"]["sha256"] == info["edge_sha256"],
            "unstable inputs")
    return {**info, "curl": other["curl"], "curl_sha256": other["curl_sha256"]}


def exercise(options, hidden, stage):
    info = inputs(options)
    profiles = {}
    with tempfile.TemporaryDirectory(prefix="redaction-") as work:
        for role in ROLES:
            stage["value"] = role
            markers = []
            try:
                profiles[role] = profile(Path(work).resolve() / role, role, options, markers)
            finally:
                hidden.extend(markers)
    stage["value"] = "verify"
    require(not Path(work).exists() and inputs(options) == info, "incomplete cleanup or changed input")
    return {**FIXED, "status": "PASS", "inputs": info, "profiles": profiles, "canary_hits": 0,
            "log_files": sum(len(row["files"]) for row in profiles.values()),
            "log_bytes": sum(sum(row["files"].values()) for row in profiles.values())}


def encode(report, hidden):
    """Count and scan the exact UTF-8 artifact, including final newline and its own count."""
    size = 0
    for _ in range(8):
        data = json.dumps({**report, "export": {"artifacts": 1, "bytes": size}}, separators=(",", ":"),
                          sort_keys=True, allow_nan=False).encode() + b"\n"
        if len(data) == size:
            check(data, hidden)
            return data
        size = len(data)
    raise CheckFailed("unstable artifact size")


def checked(options, hidden, stage):
    """Keep exceptions containing raw response data out of the reporting path."""
    try:
        return encode(exercise(options, hidden, stage), hidden)
    except Unsafe:
        raise
    except (Exception, KeyboardInterrupt, SystemExit):
        raise CheckFailed("incomplete redaction check") from None


def run(options):
    hidden, stage = [], {"value": "preflight"}
    try:
        return checked(options, hidden, stage)
    except CheckFailed as exc:
        # Never include the original exception or any partially built profiles.
        status = "BLOCKED" if stage["value"] == "preflight" and not isinstance(exc, Unsafe) else "FAIL"
        return encode({**FIXED, "status": status, "stage": stage["value"]}, hidden)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", type=Path, required=True)
    parser.add_argument("--curl", type=Path, required=True)
    options = parser.parse_args()
    sys.path.insert(0, str(diag.ROOT))
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    data = run(options)
    sys.stdout.buffer.write(data)
    return int(json.loads(data)["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
