"""Exercise the installed wheel outside the build tree. Never import the raw service."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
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
from verify_http3_private_policy import frontend, HYBRID


def validate(root, proof, wanted, curl):
    require(stage.sha(proof) == wanted)
    data = json.loads(proof.read_bytes())
    require(data["status"] == "PASS" and data["schema"] == "app-engine.artifacts.v1"
            and data["go_default"] is False and data["release"] == "BLOCKED")
    manifest = root / "manifest.json"
    require(not root.is_symlink() and not manifest.is_symlink() and stage.sha(manifest) == data["manifest_sha256"])
    pins = json.loads(manifest.read_bytes())
    require(pins["schema"] == "app-engine.switch-inputs.v1"
            and data["source"] == pins["source"] == stage.identity())
    stage.inventory(root / "source", pins["files"])
    edge = root / "darwin-arm64"
    require(not edge.is_symlink() and stage.sha(edge) == data["edges"]["darwin-arm64"]["sha256"]
            == pins["edge_sha256"] and stage.sha(curl) == pins["curl_sha256"] == data["curl_sha256"])
    require(stage.env_digest(root / "env") == data["install"]["env_sha256"])
    return {"source": data["source"], "edge_sha256": pins["edge_sha256"], "curl_sha256": pins["curl_sha256"],
            "artifact_report_sha256": wanted, "manifest_sha256": data["manifest_sha256"]}


def unpack(raw, protocol, port, secure):
    body, newline, trailer = raw.rpartition(b"\n")
    advertisement = f'h3=":{port}"; ma=60' if secure else ""
    require(newline and body and (secure or protocol == "1.1")
            and trailer == f"200\t{protocol}\t0\t{advertisement}".encode())
    return body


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
                report["handshake"] = frontend(operation.stderr, protocol, HYBRID)
        elif path == "/":
            require(b"<title>app-engine</title>" in body)
            report["launcher"] = True
        else:
            require(body == (root / "apps" / baseline.APP_ID / "payload.json").read_bytes())
            report.update(payload_bytes=len(body), payload_sha256=hashlib.sha256(body).hexdigest())
    return report


def retired(ports):
    for port in ports:
        with socket.socket() as check:
            check.settimeout(0.25)
            require(check.connect_ex((LOCAL, port)) == errno.ECONNREFUSED)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((LOCAL, ports[0]))


def exercise(options, mode, result):
    secure = mode.endswith("strict")
    binary = options.root / "env/bin"
    argv = ([binary / "app-engine"] if mode.startswith("console") else
            [binary / "python", "-I", "-B", "-m", "app_engine"])
    with tempfile.TemporaryDirectory(prefix="wheel-test-") as temp:
        root = Path(temp).resolve()
        require(not root.is_relative_to(stage.ROOT) and not root.is_relative_to(options.root / "source"))
        port, = drain.diagnostics.deploy.free_ports(1)
        env, ca = environment(root, port, options.root / "darwin-arm64" if secure else None)
        baseline.seed_fixture(root, 1_048_576)
        log = root / "engine.log"
        with log.open("xb") as stream:
            owner = None
            try:
                with drain.defer_interrupts():
                    owner = subprocess.Popen(argv, stdin=subprocess.DEVNULL, cwd=root, env=env, stdout=stream,
                                             stderr=subprocess.STDOUT, start_new_session=True)
                ports = drain.ready(owner, log, port, secure)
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
                retired(ports)
                result.update(tcp_refused=len(ports), udp_rebound=True)
            except BaseException:
                if owner is not None:
                    with drain.defer_interrupts():
                        drain.reap_owner(owner)
                        result["group_gone"] = drain.join_groups(owner, [owner.pid])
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
