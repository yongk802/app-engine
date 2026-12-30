"""Q-R01, prepared saves on the disposable public MCP role, never a remote target."""
from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import json
import logging
import os
import platform
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import verify_transport_drain as drain
from http3_mcp_lab import clean_output, listening
from http3_mcp_wire import LOCAL, MACHINE, CheckFailed, require
from http3_private_fixture import build, configure_gateway, deploy
from http3_private_observer import CIPHERS, HYBRID, MAX_ROWS
from verify_http3_private_policy import COMPILER, go_build
from verify_standard_mcp import READ, WRITE, tool

ROOT = Path(__file__).resolve().parents[1]
VERSION = "2025-11-25"
VALUE = {"note": "synthetic-ack-marker", "order": 1}
RAW = json.dumps(VALUE).encode()
ABSENT = hashlib.sha256(b"absent").hexdigest()
SAVED = hashlib.sha256(RAW).hexdigest()
UNKNOWN = "Write outcome unknown. Check the saved state before deciding on a new write."
CANCELLED = "Write execution was cancelled before publication."
STEPS = ("prepared", "controls", "sent", "publication", "drop_start", "dropped", "recovered", "late_cancel",
         "second_prepared", "overlap", "terminal", "readback", "shutdown", "removed")
# No private dispatch for missing/wrong machine identities. Unauthenticated bearer reaches the engine.
EXPECTED = ["in", 200, "in", 401] + ["in", 200] * 8 + ["in", "in", 200, 200, "in", 200]
READY = re.compile(rb"App Engine Go lab ready at https://127\.0\.0\.1:(\d+) "
                   rb"\(backhaul https://127\.0\.0\.1:(\d+), MCP backhaul https://127\.0\.0\.1:(\d+)\)")


def exact(actual, expected):
    require(json.dumps(actual, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True),
            "different MCP result")


def content(result):
    require(isinstance(result, dict) and isinstance(result.get("structuredContent"), dict),
            "missing tool acknowledgement")
    value = result["structuredContent"]
    exact(result, {"isError": False, "structuredContent": value,
                   "content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]})
    return value


def refused(result, reason):
    exact(result, {"isError": True, "content": [{"type": "text", "text": reason}]})


def check_commit(result, handle):
    exact(content(result), {"execution_id": handle, "execution_version": 1, "saved": True,
                            "revision": SAVED, "outcome": "committed"})


def resolve_race(write, cancel, handle):
    if content(cancel)["outcome"] == "committed":
        check_commit(cancel, handle)
        check_commit(write, handle)
        return "committed"
    exact(content(cancel), {"execution_id": handle, "execution_version": 1, "saved": False, "outcome": "cancelled"})
    refused(write, CANCELLED)
    return "cancelled"


def check_time(times):
    require(set(times) == set(STEPS) and all(type(t) is int and t > 0 for t in times.values())
            and all(times[a] < times[b] for a, b in zip(STEPS, STEPS[1:]))
            and times["recovered"] - times["drop_start"] <= 2 * drain.SECOND
            and times["removed"] - times["shutdown"] <= drain.CLEANUP, "incomplete or late schedule")


def check_ledger(rows, outcome):
    first, second = rows[0]["execution"], rows[8]["execution"]
    expected = [("prepared", first), ("unknown", None), ("unknown", None), ("unknown", None),
                ("committed", first), ("reused", first), ("unknown", None), ("reused", first),
                ("prepared", second), (outcome, second), ("reused", second)]
    require(first != second and all(drain.diagnostics.ID.fullmatch(tag) for tag in (first, second))
            and len({row["request_id"] for row in rows}) == len(rows)
            and [(row["event"], row["execution"]) for row in rows] ==
            [("write_" + event, tag) for event, tag in expected], "ambiguous ledger")


@contextmanager
def count_replacements(root):
    """Observe successful returns from the actual store's os.replace on its serving thread."""
    from app_engine.app_saves import AppSaveStore

    publish = AppSaveStore._publish.__code__
    previous = sys.getprofile()
    with (root / "effects").open("xb", buffering=0) as journal:
        def observe(frame, event, value):
            if event == "c_return" and value is os.replace and frame.f_code is publish:
                # Three markers already disqualify every case. Never record filenames or data.
                if journal.tell() < 3:
                    require(journal.write(b"+") == 1, "counter unavailable")

        sys.setprofile(observe)
        try:
            yield
            require(sys.getprofile() is observe, "counter lost")
        finally:
            sys.setprofile(previous)


def child():
    from scripts.http3_private_observer import run

    with count_replacements(Path(os.environ["APP_ENGINE_STATE_DIR"]).parent):
        run()


def check_effects(root, count):
    owner = root / "state/saves/owner"
    with (root / "effects").open("rb") as journal:
        markers = journal.read(4)
    require(markers == b"+" * count and
            (set(owner.iterdir()) if owner.exists() else set()) == ({owner / "notes.json"} if count else set()),
            "unexpected publication count or target")
    if count:
        with (owner / "notes.json").open("rb") as stream:
            require(stream.read(len(RAW) + 1) == RAW, "unexpected persisted bytes")


def observations(root, *, final=False):
    source = root / "state/tls-events.jsonl"
    if not source.exists():
        return []
    with source.open("rb") as stream:
        raw = stream.read(MAX_ROWS * 512 + 1)
    require(len(raw) <= MAX_ROWS * 512 and (not final or raw.endswith(b"\n")), "incomplete private observation")
    events = []
    for line in raw.split(b"\n")[:-1]:
        row = json.loads(line)
        if row == {"entered": "gateway"}:
            events.append("in")
        else:
            require(row["role"] == "gateway" and row["mtls"] is True and row["resumed"] is False
                    and row["tls"] == "TLSv1.3" and row["group"] == HYBRID and row["cipher"] in CIPHERS,
                    "unexpected private peer")
            events.append(row["status"])
    return events


def await_events(root, size):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        events = observations(root)
        require(events == EXPECTED[:len(events)] and len(events) <= size, "unexpected dispatch order")
        if len(events) == size:
            return
        time.sleep(0.005)
    raise CheckFailed("missing private observation")


@contextmanager
def sent(lab, key, body, *, role="machine", hold=False):
    directory = lab.bundle / "atrium"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=directory / "ca.crt")
    ctx.set_groups("X25519")
    ctx.set_alpn_protocols(["http/1.1"])
    if role != "missing":
        identity = directory / "atrium-client" if role == "machine" else lab.bundle / "engine/app-engine-client"
        ctx.load_cert_chain(identity.with_suffix(".crt"), identity.with_suffix(".key"))
    conn = http.client.HTTPConnection(LOCAL, lab.ports[1], timeout=4)
    try:
        conn.connect()
        conn.auto_open = False
        tls = conn.sock = ctx.wrap_socket(conn.sock, server_hostname=MACHINE)
        require(tls.version() == "TLSv1.3" and tls.group().upper() == "X25519" and tls.cipher()[0] in CIPHERS
                and tls.selected_alpn_protocol() in (None, "http/1.1") and not tls.session_reused
                and (role == "missing" or tls.client_sigalg() == "rsa_pss_rsae_sha256"), "outer TLS failure")
        headers = {"Host": MACHINE, "Content-Type": "application/json", "MCP-Protocol-Version": VERSION,
                   "Accept": "application/json, text/event-stream", "Content-Length": str(len(body)),
                   "Connection": "close"}
        if key:
            headers["Authorization"] = "Bearer " + key
        conn.request("POST", "/api/mcp", body[:-1] if hold else body, headers)
        yield conn
    finally:
        conn.close()


def unique(items):
    require(len(items) == len(dict(items)), "duplicate reply field")
    return dict(items)


def receive(conn, number, status=200):
    with conn.getresponse() as response:
        raw = response.read(4097)
        require(response.version == 11 and response.status == status and len(raw) <= 4096
                and response.isclosed() and (response.chunked or response.length == 0),
                "incorrect or incomplete HTTP reply")
        if status != 200:
            return
        require(response.headers.get_content_type() == "application/json", "unexpected media type")
        reply = json.loads(raw, object_pairs_hook=unique)
        exact(reply, {"jsonrpc": "2.0", "id": number, "result": reply["result"]})
        return reply["result"]


def payload(number, name, args):
    return json.dumps(tool(number, name, **args), separators=(",", ":")).encode()


def prepare(lab, key, number, previous, hidden):
    body = payload(number, READ, {"app_id": "notes", "execution_version": 1, "prepare_write": True})
    with sent(lab, key, body) as conn:
        result = content(receive(conn, number))
    handle = result["execution_id"]
    require(drain.diagnostics.ID.fullmatch(handle), "invalid preparation")
    hidden.append(handle)
    exact(result, {"state": VALUE if previous == SAVED else {}, "revision": previous, "execution_version": 1,
                   "execution_id": handle, "expires_in_seconds": 300})
    return {"app_id": "notes", "revision": previous, "execution_id": handle, "execution_version": 1, "state": VALUE}


def requests(lab, owner, peer, hidden, report, mark):
    root = lab.root
    args = prepare(lab, owner, 1, ABSENT, hidden)
    write = payload(2, WRITE, args)
    cancel = payload(3, WRITE, dict(args, cancel_execution=True))
    check_effects(root, 0)
    mark("prepared")
    for role, token, code in (("missing", owner, 400), ("wrong", owner, 403), ("machine", None, 401)):
        with sent(lab, token, write, role=role) as conn:
            receive(conn, 2, code)
    for key, number, body in ((peer, 2, write), (peer, 3, cancel),
                              (owner, 4, payload(4, WRITE, dict(args, app_id="other")))):
        with sent(lab, key, body) as conn:
            refused(receive(conn, number), UNKNOWN)
    await_events(root, 10)
    check_effects(root, 0)
    mark("controls")

    report["stage"] = "write"
    with sent(lab, owner, write) as original:
        mark("sent")
        first = original.sock.getsockname()
        await_events(root, 12)
        check_effects(root, 1)
        mark("publication")
        # No status, headers or body from this connection ever reach the MCP caller.
        mark("drop_start")
    mark("dropped")
    with sent(lab, owner, write) as fresh:
        require(fresh.sock.getsockname() != first, "fresh connection not proven")
        check_commit(receive(fresh, 2), args["execution_id"])
    check_effects(root, 1)
    mark("recovered")
    report.update(lost_ack="committed", retries=1, retry_effects=0)
    with sent(lab, peer, write) as conn:
        refused(receive(conn, 2), UNKNOWN)
    with sent(lab, owner, cancel) as conn:
        check_commit(receive(conn, 3), args["execution_id"])
    check_effects(root, 1)
    mark("late_cancel")
    report["late_cancel"] = "committed"

    second = prepare(lab, owner, 5, SAVED, hidden)
    require(second["execution_id"] != args["execution_id"], "reused preparation")
    write = payload(6, WRITE, second)
    cancel = payload(7, WRITE, dict(second, cancel_execution=True))
    mark("second_prepared")
    report["stage"] = "race"
    with sent(lab, owner, write, hold=True) as a, sent(lab, owner, cancel, hold=True) as b:
        await_events(root, 22)
        check_effects(root, 1)
        mark("overlap")
        a.send(write[-1:])
        b.send(cancel[-1:])
        outcome = resolve_race(receive(a, 6), receive(b, 7), second["execution_id"])
    total = 1 + int(outcome == "committed")
    check_effects(root, total)
    mark("terminal")
    report.update(race=outcome, race_effects=total - 1)
    with sent(lab, owner, payload(8, READ, {"app_id": "notes"})) as conn:
        exact(content(receive(conn, 8)), {"revision": SAVED, "state": VALUE})
    await_events(root, len(EXPECTED))
    check_effects(root, total)
    mark("readback")
    report["effects"] = total
    return len(write), len(cancel)


@contextmanager
def process(argv, env, log, hidden):
    with log.open("xb") as output:
        proc = None
        try:
            with drain.defer_interrupts():
                proc = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            yield proc
            require(proc.poll() is None, "premature process exit")
        finally:
            if proc is not None:
                with drain.defer_interrupts():
                    try:
                        drain.reap_owner(proc)
                    finally:
                        require(drain.join_groups(proc, [proc.pid]), "unreclaimed process group")
                    drain.bounded_log(log, hidden)
        require(proc.returncode == 0, "unclean process exit")


def ready(lab, engine, gateway):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and engine.poll() is None and gateway.poll() is None:
        match = READY.search(drain.bounded_log(lab.root / "engine.log", []))
        if match and listening(lab.ports[1]):
            public, private, backhaul = map(int, match.groups())
            require(public == lab.ports[0] and backhaul == lab.ports[3], "listener mismatch")
            return public, private, lab.ports[1], backhaul
        time.sleep(0.04)
    raise CheckFailed("startup failed")


def stopped(lab, ports, report, hidden, race_sizes):
    require(len(set(ports)) == 4, "distinct listeners required")
    for port in ports:
        with socket.socket() as sock:
            sock.settimeout(0.2)
            require(sock.connect_ex((LOCAL, port)) == errno.ECONNREFUSED, "TCP not released")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((LOCAL, ports[0]))
    check_effects(lab.root, report["effects"])
    require(observations(lab.root, final=True) == EXPECTED, "extra late dispatch")
    data = drain.bounded_log(lab.root / "engine.log", hidden).splitlines()
    prefix = drain.diagnostics.ENGINE_PREFIX
    phases = [json.loads(line.removeprefix(prefix)) for line in data if line.startswith(prefix)]
    require([r["phase"] for r in phases] == ["runtime_ready", "draining", "stopped"], "lifecycle mismatch")
    check_traces(phases[-1], report["race"], race_sizes)
    check_edge(data)


def check_edge(lines):
    """The edge's private startup probe creates no front-end exchanges or traces."""
    def one(prefix):
        records = [line.removeprefix(prefix) for line in lines if line.startswith(prefix)]
        require(len(records) == 1, "missing or duplicate edge shutdown report")
        return json.loads(records[0], object_pairs_hook=unique)

    resources = one(b"app-engine edge resources ")
    edge = one(drain.diagnostics.EDGE_PREFIX)
    pressure = {"upload_waits": 0, "credit_invalid": 0}
    for name in ("connections", "exchanges"):
        limit = resources[name]["limit"]
        require(type(limit) is int and limit > 0, "invalid edge limit")
        pressure[name] = {"limit": limit, "active": 0, "peak": 0, "refused": 0}
        exact(resources[name], pressure[name])
    exact(edge, {"schema": "app-engine.edge.diagnostics.v1", "completed": 0, "traces": [], "pressure": pressure,
                 "protocols": {"http/1.1": 0, "h2": 0, "h3": 0, "unknown": 0},
                 "outcomes": {"ok": 0, "rejected": 0, "busy": 0, "cancelled": 0, "error": 0}})
    allocated = resources["response_buffers_allocated"]
    require(type(allocated) is int and allocated >= 0, "invalid edge allocation")
    exact(resources["response_buffers_idle"], allocated)


def check_traces(engine, outcome, race_sizes):
    readiness, *traces = engine["traces"]
    count = len(EXPECTED) // 2
    exact(engine["cleanup"], {"recovery_attempts": 0, "incomplete_launches": 0})
    exact(engine["reports"]["reaped"], 0)
    # The supervised Go edge sends one read-only request before announcing readiness.
    require((readiness["ingress"], readiness["route"], readiness["status"]) == ("edge", "/api/engine", 200)
            and engine["by_ingress"] == {"gateway": count, "edge": 1}
            and engine["reports"]["completed"] == count + 1 and engine["reports"]["peak"] >= 2
            and engine["reports"]["active"] == engine["reports"]["failures"] == 0
            and [t["status"] for t in traces] == [s for s in EXPECTED if type(s) is int]
            and all(t["route"] == "/api/mcp" and t["ingress"] == "gateway" for t in traces),
            "incomplete gateway cleanup")
    # The final read emits no write event. Either concurrent response can finish first.
    ids = [r["request_id"] for r in traces[:-1] if r["status"] == 200]
    writes = [r["request_id"] for r in engine["executions"]]
    require(len({t["request_id"] for t in engine["traces"]}) == count + 1 and writes[:-2] == ids[:-2]
            and set(writes[-2:]) == set(ids[-2:]), "unmatched execution")
    check_ledger(engine["executions"], outcome)
    # Ledger order is decision then reuse. Match each event to the transmitted body,
    # even if completion order differs. Only the cancellation has the extra field.
    require(0 < race_sizes[0] < race_sizes[1], "ambiguous race request sizes")
    observed = {t["request_id"]: t.get("request_bytes") for t in traces[-3:-1]}
    exact([observed[request] for request in writes[-2:]], race_sizes if outcome == "committed" else race_sizes[::-1])


def check_tls():
    require(ssl.HAS_TLSv1_3 and all(callable(getattr(kind, name, None))
                                   for kind in (ssl.SSLObject, ssl.SSLSocket)
                                   for name in ("client_sigalg", "server_sigalg", "group")), "missing TLS API")
    for role in (ssl.PROTOCOL_TLS_CLIENT, ssl.PROTOCOL_TLS_SERVER):
        context = ssl.SSLContext(role)
        require(callable(getattr(context, "set_groups", None)), "missing TLS group selection")
        for group in ("X25519", HYBRID):
            context.set_groups(group)


def inputs(edge):
    require(sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 15)
            and sys.platform in {"darwin", "linux"} and os.getuid() != 0, "unsupported host")
    check_tls()
    revision = deploy.command("git", "-C", ROOT, "rev-parse", "HEAD")
    meta = go_build(edge, "app-engine-http3-edge")
    require(meta["revision"] == revision and not deploy.command("git", "-C", ROOT, "status", "--porcelain"),
            "source mismatch")
    nginx = subprocess.run(["nginx", "-V"], capture_output=True, check=True, timeout=5).stderr
    require(b"--with-http_ssl_module" in nginx and b"OpenSSL" in nginx
            and deploy.command("openssl", "version").startswith("OpenSSL "), "missing OpenSSL provider")
    version = re.search(rb"nginx/([0-9.]{1,24})\b", nginx)
    arch = platform.machine()
    require(arch in {"arm64", "aarch64", "x86_64"} and version, "unsupported environment")
    return {"source": revision, "edge_sha256": meta["sha256"], "os": sys.platform, "arch": arch,
            "python": ".".join(map(str, sys.version_info[:3])), "openssl": list(ssl.OPENSSL_VERSION_INFO),
            "nginx": version[1].decode(), "go": COMPILER, "quic_go": "0.67.0"}


def exercise(edge, report):
    from app_engine.scoped_keys import ScopedKeys

    report["inputs"] = inputs(edge)
    report["stage"] = "setup"
    times = report["timeline_ns"]

    def mark(step):
        times[step] = time.monotonic_ns() - start

    with tempfile.TemporaryDirectory(prefix="ack-proof-") as work:
        lab = build(Path(work).resolve() / "lab", deploy.free_ports(4), edge, strict=True, udp=True)
        root = lab.root
        lab.env.update(APP_ENGINE_PUBLIC_APPS="notes,other", APP_ENGINE_TRANSPORT_DIAGNOSTICS="1")
        for name in ("notes", "other"):
            path = root / "apps" / name
            path.mkdir(parents=True)
            (path / "app.json").write_text(json.dumps({"id": name, "label": name, "icon": "N"}))
            (path / "index.html").write_text("<!doctype html>")
        store = ScopedKeys(root / "state")
        owner, peer = [store.create(name, ["notes", "other"], [READ, WRITE])["key"] for name in ("one", "two")]
        require(owner != peer, "credential collision")
        hidden = [owner, peer, lab.token, lab.env["APP_ENGINE_ADMIN_SECRET"],
                  lab.env["APP_ENGINE_MCP_PROXY_SECRET"], VALUE["note"]]
        configure_gateway(lab, lab)
        # Only this disposable gateway streams uploads so two pending bodies are observable upstream.
        config = root / "nginx.conf"
        text = config.read_text()
        require(text.count("proxy_pass ") == 1, "unexpected gateway template")
        config.write_text(text.replace("proxy_pass ", "proxy_request_buffering off; proxy_pass "))
        engine = [sys.executable, "-B", "-c", "import sys; sys.path.insert(0,'scripts'); "
                  "from verify_execution_ack import child; child()"]
        nginx = ["nginx", "-p", f"{root}/", "-c", str(config), "-e", "stderr"]
        env = {"PATH": os.environ["PATH"], "HOME": str(root)}
        report["stage"] = "startup"
        with process(engine, lab.env, root / "engine.log", hidden) as server, \
                process(nginx, env, root / "nginx.log", hidden) as gateway:
            ports = ready(lab, server, gateway)
            report["stage"] = "controls"
            start = time.monotonic_ns()
            race_sizes = requests(lab, owner, peer, hidden, report, mark)
            report["stage"] = "shutdown"
            mark("shutdown")
        stopped(lab, ports, report, hidden, race_sizes)
    require(not root.parent.exists(), "disposable state retained")
    mark("removed")
    check_time(times)
    report["stage"] = "verify"
    require(report["inputs"] == inputs(edge), "input changed")
    clean_output(json.dumps(report).encode(), hidden)
    report.update(completion(times))


def completion(times):
    return dict(stage="complete", status="PASS", authority_controls=[400, 403, 401],
                foreign_credential_refusals=3, other_app_refusals=1, private_requests=len(EXPECTED) // 2,
                outer_group="X25519", private_group=HYBRID, tls="TLSv1.3",
                edge_completed=0, edge_active_connections=0, edge_active_exchanges=0, busy_response_buffers=0,
                incomplete_launches=0, recovery_attempts=0,
                reconnect_ns=times["recovered"] - times["drop_start"],
                cleanup_ns=times["removed"] - times["shutdown"], released_tcp=4, rebound_udp=1)


FIXED = {"schema": "app-engine.execution-ack.v1", "test_id": "Q-R01", "release": "BLOCKED",
         "go_default": False, "scope": "loopback-public-mcp-prepared-save", "protocol": VERSION}


def measure(edge):
    report = {**FIXED, "lost_ack": "NOT TESTED", "race": "NOT TESTED", "stage": "preflight",
              "status": "BLOCKED", "timeline_ns": {}}
    try:
        exercise(edge, report)
    except (Exception, SystemExit, KeyboardInterrupt) as error:
        logging.error("Q-R01 public MCP verification did not complete")
        report["reason"] = "interrupted" if isinstance(error, (SystemExit, KeyboardInterrupt)) else "unverified"
        if report["stage"] != "preflight":
            report["status"] = "FAIL"
        if report["stage"] == "write" and report["lost_ack"] == "NOT TESTED":
            report["lost_ack"] = "unknown"
        if report["stage"] == "race" and report["race"] == "NOT TESTED":
            report["race"] = "unknown"
    return report


def encode(report):
    """Only fixed labels, counts, timings and verified build coordinates can leave the fixture."""
    labels = {
        "stage": ("preflight", "setup", "startup", "controls", "write", "race", "shutdown", "verify", "complete"),
        "status": ("PASS", "FAIL", "BLOCKED"), "reason": ("unverified", "interrupted"),
        "lost_ack": ("NOT TESTED", "unknown", "committed"), "late_cancel": ("committed",),
        "race": ("NOT TESTED", "unknown", "committed", "cancelled"),
        "outer_group": ("X25519",), "private_group": (HYBRID,), "tls": ("TLSv1.3",),
    }
    counts = {"edge_completed", "edge_active_connections", "edge_active_exchanges", "busy_response_buffers",
              "incomplete_launches", "recovery_attempts",
              "effects", "race_effects", "retry_effects", "retries", "foreign_credential_refusals",
              "other_app_refusals", "private_requests", "released_tcp", "rebound_udp", "reconnect_ns", "cleanup_ns"}
    exact({k: report[k] for k in FIXED}, FIXED)
    require(set(report) <= set(FIXED) | set(labels) | counts | {"timeline_ns", "inputs", "authority_controls"}
            and all(report[k] in values for k, values in labels.items() if k in report)
            and set(report["timeline_ns"]) <= set(STEPS)
            and all(type(n) is int and n >= 0 for n in [*report["timeline_ns"].values(),
                                                        *(report[k] for k in counts if k in report)]),
            "invalid receipt")
    if "inputs" in report:
        info = report["inputs"]
        require(set(info) == {"source", "edge_sha256", "os", "arch", "python", "openssl", "nginx", "go", "quic_go"}
                and re.fullmatch("[0-9a-f]{40}", info["source"]) and re.fullmatch("[0-9a-f]{64}", info["edge_sha256"])
                and info["os"] in ("darwin", "linux") and info["arch"] in ("arm64", "aarch64", "x86_64")
                and all(re.fullmatch("[0-9.]{1,24}", info[k]) for k in ("python", "nginx", "go", "quic_go"))
                and len(info["openssl"]) == 5 and all(type(v) is int for v in info["openssl"]), "unsafe metadata")
    if "authority_controls" in report:
        exact(report["authority_controls"], [400, 403, 401])
    if report["status"] == "PASS":
        times = report["timeline_ns"]
        check_time(times)
        require("inputs" in report and report["race"] in ("committed", "cancelled"), "incomplete proof")
        count = int(report["race"] == "committed")
        exact(report, {**FIXED, **completion(times), "timeline_ns": times, "inputs": report["inputs"],
                       "lost_ack": "committed", "late_cancel": "committed", "retries": 1, "retry_effects": 0,
                       "race": report["race"], "race_effects": count, "effects": count + 1})
    data = json.dumps(report, sort_keys=True, indent=2)
    require(len(data) < 4096, "receipt too large")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", required=True, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    signal.signal(signal.SIGTERM, drain.managed.terminate_benchmark)
    report = measure(args.edge.absolute())
    try:
        data = encode(report)
    except Exception:
        logging.error("Q-R01 public MCP receipt rejected")
        print(json.dumps({**FIXED, "status": "FAIL", "reason": "invalid receipt"}))
        return 1
    print(data)
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
