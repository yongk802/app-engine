#!/usr/bin/env python3
"""Verify actual private TLS hops, same-authority fallback and credential replacement on loopback."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

import uvicorn

from http3_private_fixture import Blocked, build, deploy, listing, require, scan, service
from http3_private_observer import CIPHERS, HOST, HYBRID

COMPILER = "1.27.5"
QUIC = ["dep", "github.com/quic-go/quic-go", "v0.67.0", "h1:Hkbp3hI0oyGE3yAo/+HlqLNnxhoxwdW397waplyrXCQ="]


def frontend(diagnostic, version, expected):
    # Use curl only for the synthetic browser GET, with no cookies, body or authorization.
    # Check negotiated values, not the requested group. Never export the trace.
    observed = re.findall(rb"^\* SSL connection using TLSv1.3 / (\w+) / (\w+) / RSASSA-PSS\r?$",
                          diagnostic, re.MULTILINE)
    require(len(observed) == 1, "missing or ambiguous browser TLS observation")
    cipher, group = (value.decode("ascii") for value in observed[0])
    if group == "x25519":
        group = "X25519"
    require(group == expected and cipher in CIPHERS, "unexpected browser TLS group or cipher")
    result = {"tls": "TLSv1.3", "group": group, "cipher": cipher, "authentication": "RSASSA-PSS"}
    if version != "3":
        alpn = {"1.1": "http/1.1", "2": "h2"}[version]
        require(re.findall(rb"^\* ALPN: server accepted (\S+)\r?$", diagnostic, re.MULTILINE) == [alpn.encode()],
                "browser TLS selected the wrong TCP protocol")
        result["alpn"] = alpn
    return result


def browser(lab, curl, option, *, group=HYBRID, cache=None, ca=None, expect="2"):
    """curl sees only the disposable public lab root, never the machine credentials."""
    before = lab.events
    port = lab.ports[0]
    cache_args = ["--alt-svc", str(cache)] if cache else []
    args = [curl, "-q", "--noproxy", "*", "--cacert", str(ca or lab.ca), "--curves", group,
            "--resolve", f"{deploy.HOST}:{port}:{HOST}", "--tlsv1.3", "--tls-max", "1.3",
            *([option] if option else []), *cache_args, "--max-time", "2", "--silent", "--verbose",
            "--output", os.devnull,
            "--write-out", "%{response_code} %{http_version} %{ssl_verify_result}",
            f"https://{deploy.HOST}:{port}/api/engine?tls-policy"]
    result = subprocess.run(args, capture_output=True, timeout=4,
                            env={"PATH": os.environ["PATH"], "HOME": str(lab.root)})
    status, version, verify = result.stdout.decode("ascii").split()
    after = lab.events
    scan(result.stderr, lab)
    if expect in {"handshake", "trust", "timeout"}:
        # With racing UDP/TCP, the TLS alert can precede a final UDP timeout.
        codes = {"handshake": (35, 28) if option == "--http3" or cache else (35,), "trust": (60,), "timeout": (28,)}
        require(result.returncode in codes[expect] and status == "000" and after == before,
                "unexpected negative browser result or private dispatch")
        if expect == "handshake":
            require(b"(IN), TLS alert, handshake failure" in result.stderr, "expected a TLS handshake refusal")
        return {"exit": result.returncode, "status": 0, "dispatches": 0, "observed": expect}
    require((result.returncode, status, version, verify) == (0, "200", expect, "0"),
            f"{option} expected HTTP/{expect}, got {float(version):g} "
            f"(curl {result.returncode}, status {int(status)}, verify {int(verify)})")
    return {"http": version, "status": 200, "verified": True, "private": dispatched(before, after, "edge", 200),
            "front": frontend(result.stderr, version, group)}


def dispatched(before, after, role, status):
    require(len(after) == len(before) + 1 and after[:-1] == before
            and after[-1]["role"] == role and after[-1]["status"] == status,
            "missing request-correlated private observation")
    return after[-1]


def check_h3(record, group, *, reject):
    """Require peer settings, not just our client configuration or a successful UDP send."""
    quic = record["quic"]
    sent, received = quic["initial_packet_bytes"], quic["retry_packet_bytes"]
    require(type(sent) is int and type(received) is int and 1200 <= sent <= 65536 and 0 < received <= 3 * sent,
            "unexpected Initial/Retry observation")
    expected = {"initial_packet_bytes": sent, "retry_packet_bytes": received, "retries": 1,
                "remote_settings": int(not reject), "retry_confirmed": not reject,
                "idle_ms": 0 if reject else 30000, "request_streams": 0 if reject else 16,
                "receive_bytes": 0 if reject else 384 << 10, "request_stream_receive_bytes": 0 if reject else 128 << 10}
    if reject:
        result = {"tls_alert": "handshake_failure", "quic": expected}
    else:
        require(record["cipher"] in CIPHERS, "unexpected H3 cipher")
        result = {"tls": "TLSv1.3", "alpn": "h3", "group": group, "http": 3, "status": 200,
                  "certificate_key": "RSA", "cipher": record["cipher"], "early_data": False,
                  "resumed": False, "quic": expected}
    # Also distinguish JSON booleans from integers.
    require(json.dumps(record, sort_keys=True) == json.dumps(result, sort_keys=True), "unexpected H3 observation")
    return result


def h3(lab, client, group, *, reject=False):
    before = lab.events
    probe = subprocess.run([client, str(lab.ports[0]), group], input=lab.ca.read_bytes(),
                           env={"GOMAXPROCS": "1"}, capture_output=True, timeout=6)
    scan(probe.stdout + probe.stderr, lab)
    require(probe.returncode == 0, "H3 policy probe failed")
    result = check_h3(json.loads(probe.stdout), group, reject=reject)
    after = lab.events
    if reject:
        require(before == after, "classical H3 offer reached private listener")
        return {"front": result, "dispatches": 0}
    return {"front": result, "private": dispatched(before, after, "edge", 200)}


def gateway(lab, *, retired=None):
    result = {}
    if retired is not None:
        before = lab.events
        with service(lab, gateway=retired):
            outer = listing(lab, expected=502)
        require(lab.events == before, "retired gateway reached application dispatch")
        result["retired_gateway"] = {"machine": outer, "status": 502, "dispatches": 0}
    with service(lab, gateway=lab, retired=retired):
        denied = [("invalid_bearer", 401, None)]
        if retired is not None:
            before = lab.events
            outer = listing(lab, expected=400, machine=retired)
            require(lab.events == before, "retired machine reached application dispatch")
            result["retired_machine"] = {"machine": outer, "status": 400, "dispatches": 0}
            denied.append(("retired_bearer", 401, retired.token))
        for label, status, token in (*denied, ("listing", 200, None)):
            before = lab.events
            outer = listing(lab, expected=status, token=token)
            after = lab.events
            result[label] = {"machine": outer, "private": dispatched(before, after, "gateway", status)}
    return result


def attempted_udp(sink, mode):
    # Read only datagram counts. Empty the socket before the next independent curl process.
    packets = 0
    sink.setblocking(False)
    while packets < 128:
        try:
            _, peer = sink.recvfrom(1)
        except BlockingIOError:
            break
        require(peer[0] == HOST, "unexpected UDP source")
        packets += 1
    require(packets < 128, "excessive UDP attempts")
    if mode != "cached_http2_control":
        require(packets == 0 if mode == "no_cache" else packets > 0,
                f"unexpected UDP attempt count ({mode}, {packets} datagrams)")
    return packets


def fallback(lab, curl, cache, sink):
    """UDP disabled, isolated nonresponding UDP socket at exactly the previous origin."""
    results = {}
    for mode, option, expected, group in (
        ("no_cache", None, "2", HYBRID),
        # Record the historical forced-H2 command separately. It does not
        # satisfy either of the two required positive fallback observations.
        ("cached_http2_control", "--http2", "2", HYBRID),
        ("fresh", "--http3", "2", HYBRID),
        ("cached", None, "2", HYBRID),
        ("classical", "--http3", "handshake", "X25519"),
        ("cached_classical", None, "handshake", "X25519"),
        ("h3_only", "--http3-only", "timeout", HYBRID),
    ):
        # Give each client its own copy of the advertisement obtained before replacement.
        client_cache = shutil.copyfile(cache, cache.with_suffix("." + mode)) if mode.startswith("cached") else None
        record = browser(lab, curl, option, group=group, cache=client_cache, expect=expected)
        results[mode] = dict(record, udp_attempts=attempted_udp(sink, mode))
    return results


def exercise(root, edge, curl, client):
    ports = deploy.free_ports(4)
    result = {}
    compatible = build(root / "compatible", ports, edge, strict=False, udp=True)
    with service(compatible):
        result["compatibility"] = {
            "socket_pair_controls": compatible.controls,
            "x25519_h3": h3(compatible, client, "X25519"),
            "x25519_front": browser(compatible, curl, "--http2", group="X25519"), **gateway(compatible),
        }
    current = build(root / "current", ports, edge, strict=True, udp=True)
    renewed = build(root / "renewed", ports, edge, strict=True, udp=False)
    cache = root / "alternatives"
    with service(current):
        result["hybrid_required"] = {
            "socket_pair_controls": current.controls,
            "go_h3": h3(current, client, HYBRID),
            "x25519_h3": h3(current, client, "X25519", reject=True),
            "h2": browser(current, curl, "--http2", cache=cache),
            "h3": browser(current, curl, "--http3-only", expect="3"),
            "x25519_front": browser(current, curl, "--http2", group="X25519", expect="handshake"),
            **gateway(current),
        }
        # Only use the alternative issued by this lab, at the exact same authority.
        entries = [line.split()[:6] for line in cache.read_text().splitlines() if line and not line.startswith("#")]
        require(entries == [["h2", deploy.HOST, str(ports[0]), "h3", deploy.HOST, str(ports[0])]],
                "unexpected cached alternative")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sink:
        sink.bind((HOST, ports[0]))
        with service(renewed, retired=current):
            result["renewed_strict"] = {
                "socket_pair_controls": renewed.controls,
                "retired_browser_root": browser(renewed, curl, "--http2", ca=current.ca, expect="trust"),
                "h1": browser(renewed, curl, "--http1.1", expect="1.1"),
                "fallback": fallback(renewed, curl, cache, sink),
                **gateway(renewed, retired=current),
            }
    for lab in (compatible, current, renewed):
        scan(json.dumps(result).encode(), lab)
    return result


def go_build(binary, target):
    lines = deploy.command("go", "version", "-m", binary).splitlines()
    rows = [line.split() for line in lines[1:]]
    require([row for row in rows if row[:2] == QUIC[:2]] == [QUIC] and not any(row[:1] == ["=>"] for row in rows),
            "expected one pinned Go provider without replacements")
    settings = {}
    for fields in rows:
        if len(fields) >= 2 and fields[0] == "build":
            key, _, value = fields[1].partition("=")
            if key in {"vcs", "vcs.revision", "vcs.modified", "CGO_ENABLED"}:
                require(len(fields) == 2 and key not in settings, "ambiguous Go build metadata")
                settings[key] = value
    revision = settings.get("vcs.revision", "")
    require(lines[0].endswith(" go" + COMPILER) and rows[0] == ["path", target]
            and re.fullmatch("[a-f0-9]{40}", revision)
            and settings == {"vcs": "git", "vcs.revision": revision, "vcs.modified": "false", "CGO_ENABLED": "0"},
            "expected clean pinned Go build")
    return {"revision": revision, "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}


def sealed_archive():
    return (sys.platform == "linux" and os.getuid() == os.geteuid() == 65534
            and deploy.ROOT == Path.cwd() == Path("/tmp/ae") and not os.path.lexists(deploy.ROOT / ".git")
            and Path("/.dockerenv").is_file() and os.statvfs("/").f_flag & os.ST_RDONLY
            and os.environ.get("GOROOT") == "/tmp/usr/local/go"
            and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"})


def runner_revision(expected):
    if expected is not None:
        # Only the sealed runner has no Git checkout. Its host compares the
        # archive commit with HEAD, then checks source and binary digests.
        require(sealed_archive(), "revision override outside sealed archive")
        revision = expected
    else:
        git = ("git", "-C", deploy.ROOT)
        require(Path(deploy.command(*git, "rev-parse", "--show-toplevel")).resolve() == deploy.ROOT
                and not deploy.command(*git, "status", "--porcelain"), "expected a clean standalone worktree")
        revision = deploy.command(*git, "rev-parse", "HEAD")
    require(re.fullmatch("[0-9a-f]{40}", revision), "invalid runner revision")
    return revision


def versions(edge, curl, h3_client, expected_revision=None):
    revision = runner_revision(expected_revision)
    server = go_build(edge, "app-engine-http3-edge")
    probe = go_build(h3_client, "app-engine-http3-edge/cmd/policy-client")
    require(server["revision"] == probe["revision"] == revision, "edge and policy client must match runner revision")
    client = deploy.command(curl, "-q", "--version")
    require("HTTP3" in client and "HTTP2" in client and "OpenSSL/" in client, "need an OpenSSL H3 curl")
    nginx = subprocess.run(["nginx", "-V"], check=True, capture_output=True, text=True, timeout=5).stderr
    return {"go": COMPILER, "quic_go": "0.67.0", "edge": server, "h3_probe": probe,
            "python": platform.python_version(), "python_tls": ssl.OPENSSL_VERSION, "uvicorn": uvicorn.__version__,
            "host": [platform.system(), platform.machine()], "curl": client.split()[1],
            "curl_tls": re.search(r"OpenSSL/([\d.]+)", client)[1], "nginx": re.search(r"nginx/([\d.]+)", nginx)[1],
            "nginx_tls": re.findall(r"OpenSSL ([\d.]+)", nginx)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge", required=True, type=Path)
    parser.add_argument("--h3-client", required=True, type=Path)
    parser.add_argument("--expected-revision", help="reserved for the host-verified Linux archive")
    parser.add_argument("--curl", default=shutil.which("curl"))
    args = parser.parse_args()
    require(hasattr(ssl.SSLObject, "group") and hasattr(ssl.SSLObject, "client_sigalg"), "need Python 3.15 TLS API")
    require(args.curl and sys.platform in {"linux", "darwin"}, "expected a supported loopback fixture")
    edge = args.edge.resolve(strict=True)
    h3_client = args.h3_client.resolve(strict=True)
    os.umask(0o077)
    os.environ.pop("SSLKEYLOGFILE", None)
    report = {"schema": "http3-private-policy.v1", "versions": versions(edge, args.curl, h3_client, args.expected_revision),
              "release": "BLOCKED", "go_default": False, "scope": "loopback-synthetic"}
    files = ("scripts/verify_http3_private_policy.py", "scripts/http3_private_fixture.py",
             "scripts/http3_private_observer.py", "scripts/verify_http3_deployment_tls.py",
             "scripts/setup-mtls.sh", "scripts/http3-edge/nginx-mcp-backhaul.conf.example",
             "scripts/http3-edge/cmd/policy-client/main.go",
             "app_engine/http3_lab.py", "app_engine/http3_lab_asgi.py", "engine.py")
    report["source_sha256"] = {name: hashlib.sha256((deploy.ROOT / name).read_bytes()).hexdigest() for name in files}
    with tempfile.TemporaryDirectory(prefix="app-engine-private-tls-") as scratch:
        report["results"] = exercise(Path(scratch).resolve(), edge, args.curl, h3_client)
    require(runner_revision(args.expected_revision) == report["versions"]["edge"]["revision"],
            "runner changed during measurement")
    for name, path in (("edge", edge), ("h3_probe", h3_client)):
        require(hashlib.sha256(path.read_bytes()).hexdigest() == report["versions"][name]["sha256"],
                "binary changed during measurement")
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Blocked as exc:
        raise SystemExit(f"Private TLS verification blocked: {exc}") from None
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, IndexError) as exc:
        raise SystemExit(f"Private TLS verification blocked ({type(exc).__name__})") from None
