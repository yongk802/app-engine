"""Exercise the installed wheel outside the build tree. Never import the raw service."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

import benchmark_transport as baseline
import stage_http3_artifacts as stage
import verify_transport_drain as drain
from http3_mcp_lab import environment
from http3_mcp_wire import LOCAL, PROTOCOLS
from stage_http3_artifacts import require
from http3_private_observer import CIPHERS, HYBRID


# Only these identifiers can leave the fixture. Process logs, exception text
# and tracebacks may include temporary paths or credentials.
SHUTDOWN_CHECKS = {
    "drain deadline exceeded": "drain_deadline",
    "process exit deadline exceeded": "exit_deadline",
    "abnormal engine exit": "exit_status",
    "sensitive or excessive diagnostic output": "log_policy",
    "missing orderly Uvicorn shutdown": "uvicorn_shutdown",
    "runtime lifecycle": "engine_lifecycle",
    "runtime error or unfinished exchange": "engine_reports",
    "unbounded diagnostic samples": "engine_samples",
    "invalid request IDs": "engine_ids",
    "edge diagnostic collection": "edge_reports",
    "edge schema or sample limit": "edge_samples",
    "edge did not drain": "edge_drain",
    "unexpected edge fields": "edge_fields",
    "unverified strict parameters": "edge_tls",
    "repeated or invalid edge stream": "edge_stream",
    "connection changed protocol": "edge_protocol",
    "missing or repeated edge ID": "edge_ids",
    "invalid edge outcome": "edge_outcome",
}


def pinned_json(path, wanted):
    require(not path.is_symlink() and path.is_file())
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024)
    require(len(raw) < 1024 * 1024 and hashlib.sha256(raw).hexdigest() == wanted)
    return json.loads(raw)


def validate(root, proof, wanted, curl):
    data = pinned_json(proof, wanted)
    require(data["status"] == "PASS" and data["schema"] == "app-engine.artifacts.v1"
            and data["go_default"] is False and data["release"] == "BLOCKED")
    manifest = root / "manifest.json"
    require(not root.is_symlink())
    pins = pinned_json(manifest, data["manifest_sha256"])
    require(pins["schema"] == "app-engine.switch-inputs.v1"
            and data["source"] == pins["source"] == stage.identity())
    stage.inventory(root / "source", pins["files"])
    edge = root / "darwin-arm64"
    require(not edge.is_symlink() and stage.sha(edge) == data["edges"]["darwin-arm64"]["sha256"]
            == pins["edge_sha256"] and stage.sha(curl) == pins["curl_sha256"] == data["curl_sha256"])
    require(stage.env_digest(root / "env") == data["install"]["env_sha256"])
    require(stage.libraries(curl) == data["libraries"]["curl"])
    return {"source": data["source"], "edge_sha256": pins["edge_sha256"], "curl_sha256": pins["curl_sha256"],
            "artifact_report_sha256": wanted, "manifest_sha256": data["manifest_sha256"]}


def unpack(raw, protocol, port, secure):
    body, newline, trailer = raw.rpartition(b"\n")
    advertisement = f'h3=":{port}"; ma=60' if secure else ""
    require(newline and body and (secure or protocol == "1.1")
            and trailer == f"200\t{protocol}\t0\t{advertisement}".encode())
    return body


def ec_handshake(trace, protocol):
    # The fixture uses P-256 and a locally generated EC issuer. The separate
    # public role verifier expects RSA-PSS and must keep that expectation.
    samples = re.findall(rb"^\* SSL connection using TLSv1.3 / (\w+) / (\w+) / id-ecPublicKey\r?$",
                         trace, re.MULTILINE)
    require(len(samples) == 1)
    cipher, group = (item.decode("ascii") for item in samples[0])
    require(group == HYBRID and cipher in CIPHERS)
    observed = {"tls": "TLSv1.3", "group": group, "cipher": cipher, "key": "id-ecPublicKey"}
    if protocol != "3":
        alpn = {"1.1": "http/1.1", "2": "h2"}[protocol]
        require(re.findall(rb"^\* ALPN: server accepted (\S+)\r?$", trace, re.MULTILINE) == [alpn.encode()])
        observed["alpn"] = alpn
    return observed


def probe(curl, root, port, ca, protocol):
    report = {}
    fixture = f"/apps/{baseline.APP_ID}/payload.json"
    origin = f"{'https' if ca else 'http'}://{LOCAL}:{port}"
    for path in ("/api/engine", "/", fixture):
        args = [curl, "-q", "--noproxy", "*", "--silent", "--max-time", "5", "--max-filesize", "2097152",
                PROTOCOLS[protocol], "--write-out", "\n%{response_code}\t%{http_version}\t%{ssl_verify_result}\t%header{alt-svc}"]
        if ca:
            args += ["--tlsv1.3", "--tls-max", "1.3", "--curves", HYBRID, "--cacert", ca]
            if path == "/api/engine":
                args.append("--verbose")
        if path == fixture:
            args.extend(["--header", f"Host: {baseline.APP_ID}.localhost:{port}"])
        operation = subprocess.run([*args, origin + path], cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                                   timeout=7, check=True, env={"PATH": "/usr/bin:/bin", "HOME": str(root)})
        body = unpack(operation.stdout, protocol, port, bool(ca))
        if path == "/api/engine":
            info = json.loads(body)
            require(info.get("name") == "app-engine" and info.get("version") == "0.3.6")
            report["identity"] = True
            if ca:
                report["handshake"] = ec_handshake(operation.stderr, protocol)
        elif path == "/":
            require(b"<title>app-engine</title>" in body)
            report["launcher"] = True
        else:
            require(body == (root / "apps" / baseline.APP_ID / "payload.json").read_bytes())
            report.update(payload_bytes=len(body), payload_sha256=hashlib.sha256(body).hexdigest())
    return report


def retired(ports):
    tcp, udp = drain.probe_listeners(ports)
    require(tcp == ["refused"] * len(ports) and udp == "rebound")


def cleanup(owner, ports, known, result):
    result.update(ports_known=known, ports_released=False, group_gone=False, owner_reaped=False)
    try:
        drain.reap_owner(owner)
    except (OSError, subprocess.TimeoutExpired, TimeoutError):
        logging.error("Could not confirm wheel owner exit")
    finally:
        try:
            result["group_gone"] = drain.join_groups(owner, [owner.pid])
            result["owner_reaped"] = owner.poll() is not None
        finally:
            try:
                retired(ports)
                result["ports_released"] = True
            except (OSError, ValueError):
                logging.error("Could not confirm release of the known wheel listeners")


def exercise(options, mode, result):
    exercise_edge(options, mode, result, options.root / "darwin-arm64")


def exercise_edge(options, mode, result, edge):
    """Run the same installed-client fixture with the caller's verified platform edge."""
    secure = mode.endswith("strict")
    binary = options.root / "env/bin"
    argv = ([binary / "app-engine"] if mode.startswith("console") else
            [binary / "python", "-I", "-B", "-m", "app_engine"])
    with tempfile.TemporaryDirectory(prefix="wheel-test-") as temp:
        root = Path(temp).resolve()
        require(not root.is_relative_to(stage.ROOT) and not root.is_relative_to(options.root / "source"))
        port, = drain.diagnostics.deploy.free_ports(1)
        env, ca = environment(root, port, edge if secure else None)
        baseline.seed_fixture(root, 1_048_576)
        env["APP_ENGINE_TRANSPORT_DIAGNOSTICS"] = "1"
        log = root / "engine.log"
        with log.open("xb") as stream:
            owner = None
            ports, ready = [port], False
            try:
                with drain.defer_interrupts():
                    owner = subprocess.Popen(argv, stdin=subprocess.DEVNULL, cwd=root, env=env, stdout=stream,
                                             stderr=subprocess.STDOUT, start_new_session=True)
                ports = drain.ready(owner, log, port, secure)
                ready = True
                result["stage"] = "clients"
                if not secure:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                        udp.bind((LOCAL, port))
                        result["default_udp_unused"] = True
                result["responses"] = {}
                for protocol in (("1.1", "2", "3") if secure else ("1.1",)):
                    result["responses"][protocol] = probe(options.curl, root, port, ca, protocol)
                result["stage"] = "shutdown"
                require(owner.poll() is None)
                start = time.monotonic_ns()
                owner.terminate()
                result["exit_ns"] = drain.await_exits(owner, [owner.pid], start, secure)
                drain.uvicorn_exit(drain.bounded_log(log, []), owner.pid)
                engine, report = drain.diagnostics.parse(log, edge=secure)
                require(engine["reports"]["completed"] >= (9 if secure else 3))
                if secure:
                    pairs = drain.diagnostics.edge_pairs(report)
                    require(len(pairs) == 9 and all(row["outcome"] == "ok" for row in pairs.values()))
                    for proto in ("http/1.1", "h2", "h3"):
                        require(sum(row["protocol"] == row["frontend"]["alpn"] == proto for row in pairs.values()) == 3)
                    result["edge_observed"] = {"http/1.1": 3, "h2": 3, "h3": 3}
                result["runtime_active"] = engine["reports"]["active"]
                retired(ports)
                result.update(tcp_refused=len(ports), udp_rebound=True)
            except BaseException:
                if owner is not None:
                    with drain.defer_interrupts():
                        cleanup(owner, ports, ready, result)
                raise
    result["cleanup_ns"] = time.monotonic_ns() - start
    require(result["cleanup_ns"] <= drain.CLEANUP)
    result["stage"] = "complete"


def measure(options):
    report = {"schema": "app-engine.installed-transport.v1", "go_default": False, "release": "BLOCKED",
              "scope": "private-loopback-wheel", "platform": [platform.system(), platform.machine()],
              "stage": "preflight", "status": "BLOCKED", "modes": {}}
    try:
        require(report["platform"] == ["Darwin", "arm64"] and os.getuid() != 0)
        inputs = report["inputs"] = validate(options.root, options.proof, options.sha256, options.curl)
        for mode in ("console_default", "module_default", "console_strict", "module_strict"):
            report["stage"] = mode
            result = report["modes"][mode] = {"stage": "startup"}
            exercise(options, mode, result)
        report["stage"] = "postflight"
        require(inputs == validate(options.root, options.proof, options.sha256, options.curl))
        report.update(stage="complete", status="PASS")
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        report["error"] = type(error).__name__
        current = report["modes"].get(report["stage"], {})
        if current.get("stage") == "shutdown" and isinstance(error, drain.CheckFailed):
            report["shutdown_check"] = SHUTDOWN_CHECKS.get(str(error), "other")
        report["status"] = "BLOCKED" if report["stage"] in ("preflight", "postflight") else "FAIL"
        logging.error("Installed command test stopped at %s (%s)", report["stage"], report["error"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "proof", "curl"):
        parser.add_argument("--" + key, type=lambda value: Path(value).absolute(), required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    signal.signal(signal.SIGTERM, drain.managed.terminate_benchmark)
    receipt = measure(args)
    print(json.dumps(receipt, sort_keys=True, indent=2))
    sys.exit(int(receipt["status"] != "PASS"))
