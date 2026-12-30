"""Q-S03. Revoke a scoped writer through the live H3 owner and check the dedicated mTLS role."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode

import verify_execution_ack as ack
from http3_mcp_lab import clean_output, declared_tool
from http3_mcp_wire import BROWSER, LOCAL, config_line, require
from http3_private_fixture import build, configure_gateway, deploy
from verify_standard_mcp import TOOL, request, tool

KEYS = "/api/assistant/scoped-keys"
PLAN = "/api/backend-plans/notes"
OWNER = [303, 200, 200, 200, 200, 200, 200, 200, 204, 200]
GATEWAY = [401, 200, 200, 200, 200, 200, 401, 200]
OWNER_ENDPOINTS = {("POST", "/admin/sign-in"): 303, ("GET", "/"): 200, ("GET", PLAN): 200,
                   ("POST", PLAN + "/approve"): 200, ("POST", KEYS): 200, ("GET", KEYS): 200}


class Owner:
    """The public launcher holds a session cookie and a distinct owner capability."""

    def __init__(self, lab, curl, hidden):
        self.lab, self.curl, self.hidden = lab, curl, hidden
        self.port = lab.ports[0]
        require(1024 <= self.port <= 65535, "unexpected owner port")
        self.origin = f"https://{BROWSER}:{self.port}"
        self.jar = lab.root / "owner.cookies"
        self.admin = None

    def __call__(self, method, path, status, value=None):
        require(OWNER_ENDPOINTS.get((method, path)) == status or
                (method == "DELETE" and status == 204 and re.fullmatch(KEYS + "/[0-9a-f]{16}", path)),
                "unexpected owner operation")
        login = path == "/admin/sign-in"
        recipe = [config_line("url", self.origin + path), config_line("request", method),
                  config_line("resolve", f"{BROWSER}:{self.port}:{LOCAL}"), config_line("cacert", str(self.lab.ca)),
                  config_line("header", "Origin: " + self.origin),
                  config_line("cookie-jar" if login else "cookie", str(self.jar))]
        if not login and path != "/":
            require(bool(self.admin), "missing owner authorization")
            recipe.append(config_line("header", "X-App-Engine-Admin: " + self.admin))
        if value is not None:
            kind = "application/x-www-form-urlencoded" if login else "application/json"
            recipe.extend([config_line("header", "Content-Type: " + kind),
                           config_line("data-raw", urlencode(value) if login else json.dumps(value))])
        result = subprocess.run([
            self.curl, "-q", "--silent", "--ipv4", "--globoff", "--noproxy", "*", "--proto", "=https",
            "--http3-only", "--tlsv1.3", "--tls-max", "1.3", "--curves", ack.HYBRID, "--max-time", "8",
            "--max-filesize", "1048576", "--config", "-", "--write-out",
            "\\n%{response_code} %{http_version} %{ssl_verify_result} %{remote_ip} %{remote_port}",
        ], input="".join(recipe).encode(), capture_output=True, timeout=10,
            env={"HOME": str(self.lab.root), "PATH": os.environ["PATH"], "LC_ALL": "C"})
        body, sep, meta = result.stdout.rpartition(b"\n")
        require(result.returncode == 0 and not result.stderr and sep
                and meta == f"{status} 3 0 {LOCAL} {self.port}".encode(), "owner H3 request failed")
        if login or status == 204:
            require(not body, "unexpected response body")
            return None
        return body.decode() if path == "/" else json.loads(body, object_pairs_hook=ack.unique)

    def approve(self, expected):
        self("POST", "/admin/sign-in", 303, {"secret": self.lab.env["APP_ENGINE_ADMIN_SECRET"]})
        require(not self.jar.is_symlink() and self.jar.is_file() and self.jar.stat().st_size <= 4096, "owner session")
        cookie, = [line.split("\t") for line in self.jar.read_text().splitlines() if line.startswith("#HttpOnly_")]
        require(cookie[:4] == ["#HttpOnly_." + BROWSER, "TRUE", "/", "TRUE"] and cookie[5] == "app_engine_session"
                and re.fullmatch("[a-zA-Z0-9_-]{43}", cookie[6]), "owner session not established")
        self.hidden.append(cookie[6])
        page = self("GET", "/", 200)
        self.admin, = re.findall(r"'X-App-Engine-Admin':'([A-Za-z0-9_-]{43})'", page)
        require("const ENGINE_ROLE='owner'," in page, "missing owner role")
        self.hidden.extend([self.admin, expected["fingerprint"]])
        ack.exact(self("GET", PLAN, 200), expected)
        ack.exact(self("POST", PLAN + "/approve", 200, {"fingerprint": expected["fingerprint"]}), {"approved": True})


def check_calls(calls, count):
    # The independent sink records *every* POST before validating the body.
    require(len(calls) == count and all(path == "/mark" and 0 < size <= 512 for path, size in calls),
            "unexpected tool dispatch")


def inventory(owner, grants):
    listing = owner("GET", KEYS, 200)
    require(set(listing) == {"keys"}, "unexpected inventory")
    expected = [{k: v for k, v in row.items() if k != "key"} for row in grants]
    ack.exact(sorted(listing["keys"], key=lambda r: r["id"]), sorted(expected, key=lambda r: r["id"]))


def issue(owner, hidden, name, invoke):
    spec = {"name": name, "apps": ["notes"], "tools": [TOOL] if invoke else [], "discover_tools": [TOOL]}
    row = owner("POST", KEYS, 200, spec)
    require(re.fullmatch("[0-9a-f]{16}", row["id"]) and re.fullmatch("ae_scoped_[a-zA-Z0-9_-]{43}", row["key"]),
            "malformed fixture credential")
    hidden.extend((row["key"], row["id"]))
    ack.exact(row, dict(spec, id=row["id"], key=row["key"]))
    return row


def grants(owner, rpc, calls, hidden, report):
    report["stage"] = "issue"
    target = issue(owner, hidden, "target", True)
    sibling = issue(owner, hidden, "sibling", True)
    reader = issue(owner, hidden, "discover", False)
    issued = (target, sibling, reader)
    require(all(len({row[k] for row in issued}) == 3 for k in ("id", "key")), "duplicate credential")
    inventory(owner, issued)
    report["stage"] = "controls"
    mark = tool(1, TOOL, action="mark")
    for role, key, status in (("missing", target["key"], 400), ("wrong", target["key"], 403), ("machine", None, 401)):
        rpc(key, mark, status, role)
    listing = rpc(reader["key"], request(2, "tools/list"))
    require([item["name"] for item in listing["tools"]] == [TOOL], "wrong discovery scope")
    for n, action in ((3, "mark"), (4, "synthetic-instruction")):
        ack.refused(rpc(reader["key"], tool(n, TOOL, action=action)), "Tool is outside this key grant")
    check_calls(calls, 0)
    report.update(role_controls=[400, 403, 401], discovery_only_denials=2, control_dispatches=0)

    def invoke(row, number, total):
        result = rpc(row["key"], tool(number, TOOL, action="mark"))
        ack.exact(ack.content(result), {"count": total})
        check_calls(calls, total)

    report["stage"] = "before"
    invoke(target, 5, 1)
    invoke(sibling, 6, 2)
    report.update(target_before=200, sibling_before=200, effects_before=2)
    report["stage"] = "revoke"
    owner("DELETE", KEYS + "/" + target["id"], 204)
    inventory(owner, (sibling, reader))
    check_calls(calls, 2)
    report.update(owner_delete=204, remaining_grants=2)
    report["stage"] = "refusal"
    rpc(target["key"], tool(7, TOOL, action="mark"), 401)
    check_calls(calls, 2)
    report.update(revoked_call=401, revoked_dispatches=0, revoked_effects=0)
    report["stage"] = "sibling"
    invoke(sibling, 8, 3)
    report.update(sibling_after=200, total_dispatches=3, total_effects=3)


def machine(lab, key, message, status=200, role="machine"):
    body = json.dumps(message, separators=(",", ":")).encode()
    with ack.sent(lab, key, body, role=role) as conn:
        return ack.receive(conn, message["id"], status)


def check_terminal(engine, edge, private, calls):
    check_calls(calls, 3)
    ack.exact(private, [value for code in GATEWAY for value in ("in", code)])
    ack.exact(engine["cleanup"], {"recovery_attempts": 0, "incomplete_launches": 0})
    # The Go supervisor sends one private readiness GET before serving clients.
    expected = [("edge", 200), *(("edge", s) for s in OWNER[:8]), *(("gateway", s) for s in GATEWAY[:6]),
                *(("edge", s) for s in OWNER[8:]), *(("gateway", s) for s in GATEWAY[6:])]
    rows = engine["traces"]
    require(engine["by_ingress"] == {"edge": 11, "gateway": 8}
            and engine["reports"]["completed"] == len(expected)
            and all(engine["reports"][key] == 0 for key in ("active", "failures", "reaped", "limited"))
            and [(row["ingress"], row["status"]) for row in rows] == expected
            and rows[0]["route"] == "/api/engine"
            and all(row["route"] == "/api/mcp" for row in rows if row["ingress"] == "gateway")
            and all(row["outcome"] == "terminal_send_returned" for row in rows), "incomplete owner/gateway lifecycle")
    pairs = ack.drain.diagnostics.edge_pairs(edge)
    require(set(pairs) == {row["request_id"] for row in rows[1:] if row["ingress"] == "edge"}
            and edge["completed"] == len(pairs) == len(OWNER)
            and all(row["protocol"] == row["frontend"]["alpn"] == "h3" and row["outcome"] == "ok"
                    for row in pairs.values()), "unpaired launcher exchange")


def inputs(edge, curl):
    info = ack.inputs(edge)
    version = deploy.command(curl, "-q", "--version")
    require(version.startswith("curl 8.23.0 ") and "HTTP3" in version, "unsupported curl")
    with curl.open("rb") as stream:
        return dict(info, curl="8.23.0", curl_sha256=hashlib.file_digest(stream, "sha256").hexdigest())


def exercise(edge, curl, report):
    from app_engine.backend_bindings import binding_fingerprint

    info = inputs(edge, curl)
    report["stage"] = "setup"
    with tempfile.TemporaryDirectory(prefix="mcp-revoke-") as tmp:
        root = Path(tmp).resolve() / "lab"
        lab = build(root, deploy.free_ports(4), edge, strict=True, udp=True)
        lab.env.update(APP_ENGINE_PUBLIC_APPS="notes", APP_ENGINE_TRANSPORT_DIAGNOSTICS="1")
        hidden = [lab.token, lab.env["APP_ENGINE_ADMIN_SECRET"], lab.env["APP_ENGINE_MCP_PROXY_SECRET"]]
        configure_gateway(lab, lab)
        engine = [sys.executable, "-B", "-c", "from scripts.http3_private_observer import run; run()"]
        nginx = ["nginx", "-p", f"{root}/", "-c", str(root / "nginx.conf"), "-e", "stderr"]
        env = {"PATH": os.environ["PATH"], "HOME": str(root)}
        with declared_tool(root) as calls:
            app = root / "apps/notes"
            url = json.loads((app / "app.json").read_bytes())["entry_point"]
            fingerprint, pinned = binding_fingerprint("notes", app, url, tuple(lab.ports))
            match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]+)", pinned)
            require(match and url == pinned, "unexpected tool endpoint")
            report["stage"] = "startup"
            with ack.process(engine, lab.env, root / "engine.log", hidden) as server, \
                    ack.process(nginx, env, root / "nginx.log", hidden) as gateway:
                ports = (*ack.ready(lab, server, gateway), int(match[1]))
                require(len(set(ports)) == 5, "overlapping listeners")
                report["stage"] = "owner"
                owner = Owner(lab, curl, hidden)
                owner.approve({"fingerprint": fingerprint, "url": url, "approved": False})
                grants(owner, lambda *a: machine(lab, *a), calls, hidden, report)
                report["stage"] = "cleanup"
                start = time.monotonic_ns()
        tcp, udp = ack.drain.probe_listeners(ports)
        require(tcp == ["refused"] * 5 and udp == "rebound", "listener survived shutdown")
        runtime, transport = ack.drain.diagnostics.parse(root / "engine.log", edge=True)
        check_terminal(runtime, transport, ack.observations(root, final=True), calls)
    elapsed = time.monotonic_ns() - start
    require(not root.parent.exists() and 0 < elapsed <= ack.drain.CLEANUP, "incomplete cleanup")
    report["stage"] = "verify"
    ack.exact(inputs(edge, curl), info)
    report.update(inputs=info, owner_http="3", mcp_http="1.1", tls="TLSv1.3", outer_group="X25519",
                  private_group=ack.HYBRID, owner_requests=len(OWNER), gateway_requests=len(GATEWAY),
                  released_tcp=5, rebound_udp=1, cleanup_ns=elapsed, stage="complete", status="PASS")
    clean_output(json.dumps(report).encode(), hidden)


FIXED = {"schema": "app-engine.mcp-revocation.v1", "test_id": "Q-S03", "scope": "loopback-public-mcp-new-call",
         "protocol": ack.VERSION, "go_default": False, "release": "BLOCKED"}
STAGES = ("preflight", "setup", "startup", "owner", "issue", "controls", "before", "revoke", "refusal", "sibling",
          "cleanup", "verify", "complete")


def measure(edge, curl):
    report = {**FIXED, "stage": "preflight", "status": "BLOCKED"}
    try:
        exercise(edge, curl, report)
    except (Exception, KeyboardInterrupt, SystemExit):
        phase = report["stage"] if report.get("stage") in STAGES[:-1] else "verify"
        logging.error("Q-S03 stopped at %s", phase)
        return {**FIXED, "stage": phase, "status": "BLOCKED" if phase == "preflight" else "FAIL"}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", required=True, type=Path)
    parser.add_argument("--curl", required=True, type=Path)
    options = parser.parse_args()
    sys.path.insert(0, str(ack.ROOT))
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    signal.signal(signal.SIGTERM, ack.drain.managed.terminate_benchmark)
    report = measure(options.edge.absolute(), options.curl.absolute())
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
