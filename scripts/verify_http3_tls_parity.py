"""Record ordinary TLS handshakes against standalone App Engine on isolated loopback."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import socket
import ssl
import statistics
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from benchmark_managed_transport import require, seed_fixture
from benchmark_transport import stop_engine, wait_for_engine
from transport_benchmark_tls import _make_certificate
from verify_http3_lab import (
    LOOPBACK,
    UNPRIVILEGED,
    backhaul_requires_client,
    command,
    conventional_tls,
    engine,
    guard,
    probe,
    verified,
    wait_for_lab,
)

HYBRID = "X25519MLKEM768"
CLASSICAL = "X25519"
GROUP_NAMES = {29: CLASSICAL, 4588: HYBRID}
SAMPLES = 16
OPENSSL_FIELDS = (
    "Protocol version:", "Ciphersuite:", "Verification:", "Negotiated TLS1.3 group:",
    "Peer signature type:", "Signature type:", "Hash used:", "ALPN protocol:", "Peer Temp Key:",
)


def server_hello_group(trace: str) -> int | None:
    selected = None
    in_server_hello = False
    for line in trace.splitlines():
        if line.startswith(("Received", "Sent")):
            in_server_hello = False
        elif re.fullmatch(r"\s*ServerHello, Length=\d+", line):
            in_server_hello = True
        elif in_server_hello and (match := re.fullmatch(r"\s*NamedGroup: [\w-]+ \((\d+)\)", line)):
            selected = int(match[1])
            in_server_hello = False
    return selected


def probe_tls(
    port: int, ca: Path, alpn: str, *, group: str | None = None, version: str = "-tls1_3",
    show_group: bool = False,
) -> dict:
    protocol_option = "-quic" if alpn == "h3" else version
    argv = [
        "openssl", "s_client", "-brief", "-verify_return_error", "-verify_ip", LOOPBACK,
        "-CAfile", str(ca), "-connect", f"{LOOPBACK}:{port}", "-alpn", alpn, protocol_option, "-no_ticket",
    ]
    if group:
        argv.extend(("-groups", group))
    trace_quic = show_group and alpn == "h3"
    if trace_quic:
        argv.append("-trace")
    result = subprocess.run(
        argv, input="", text=True, errors="replace", stderr=subprocess.PIPE,
        stdout=subprocess.PIPE if trace_quic else subprocess.DEVNULL, timeout=6, check=False,
    )
    # Keep only the CLI's public outcome and negotiated parameter fields.
    fields = dict(line.split(":", 1) for line in result.stderr.splitlines() if line.startswith(OPENSSL_FIELDS))
    negotiated_group = fields.get("Negotiated TLS1.3 group", "").strip()
    if not negotiated_group and fields.get("Protocol version", "").strip() in {"TLSv1.3", "QUICv1", "QUICv2"}:
        negotiated_group = fields.get("Peer Temp Key", "").partition(",")[0].strip()
    server_group_id = server_hello_group(result.stdout) if trace_quic else None
    return {
        "server_hello_named_group_id": server_group_id,
        "negotiated_group": GROUP_NAMES.get(server_group_id, negotiated_group or None),
        "exit_code": result.returncode,
        "client_alpn_offer": alpn,
        "protocol_option": protocol_option,
        "client_group_offer": group or "provider_default",
        "verified": result.returncode == 0 and fields.get("Verification", "").strip() == "OK",
        "parameters": {name: value.strip() for name, value in fields.items()},
    }


def checked_group(sample: dict, group: str) -> None:
    require(sample["verified"] and sample["negotiated_group"] == group,
            f"OpenSSL did not verify the required {group} observation")


def measure_backhaul(ca: Path, edge: int, backend: int) -> dict:
    fields = (
        "tls.handshake.extensions.supported_version",
        "tls.handshake.ciphersuite",
        "tls.handshake.extensions_key_share_group",
    )
    argv = [
        "tshark", "-n", "-i", "lo", "-l", "-a", "duration:3", "-f", f"tcp port {backend}",
        "-d", f"tcp.port=={backend},tls",
        "-Y", f"tcp.srcport == {backend} && tls.handshake.type == 2 && tls.handshake.extensions_key_share_group",
        "-T", "fields",
    ]
    for field in fields:
        argv.extend(("-e", field))
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as observer:
        try:
            # A fresh TLS connection from the real Go child is opened by the
            # first HTTP request after the supervisor's separate readiness probe.
            time.sleep(.35)
            response = probe(ca, edge, "--http3-only")
            output, _ = observer.communicate(timeout=5)
        finally:
            if observer.poll() is None:
                observer.terminate()
                observer.wait(timeout=3)
    require(verified(response, "3"),
            f"the backhaul request did not return verified H3 (curl {response['exit']}, HTTP {response['status']})")
    require(observer.returncode == 0, "the loopback TLS metadata observer failed")
    rows = {tuple(int(value, 0) for value in line.split("\t")) for line in output.splitlines() if line.strip()}
    require(len(rows) == 1, "the real backhaul did not yield one unambiguous ServerHello")
    version, cipher, group = rows.pop()
    require(version == 0x0304, "the backhaul did not negotiate TLS 1.3")
    return {
        "cipher_suite_id": cipher, "named_group_id": group, "supported_version_id": version,
        "named_group": GROUP_NAMES.get(group),
        "verified_h3_http_200": True,
    }


def process_sample(pid: int) -> tuple[int, int]:
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    rss_line = next(line for line in Path(f"/proc/{pid}/status").read_text().splitlines() if line.startswith("VmRSS:"))
    return int(stat[11]) + int(stat[12]), int(rss_line.split()[1])


def handshake_cost(ca: Path, port: int, pid: int, alpn: str, groups: tuple[str, ...]) -> dict:
    import resource  # POSIX measurement only, keep shared protocol fixtures importable.

    ticks_per_second = os.sysconf("SC_CLK_TCK")
    samples = {group: [] for group in groups}
    for repeat in range(SAMPLES):
        order = groups if repeat % 2 == 0 else groups[::-1]
        for group in order:
            server_start, rss_before = process_sample(pid)
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.monotonic()
            result = probe_tls(port, ca, alpn, group=group)
            elapsed = time.monotonic() - start
            end_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            server_end, rss_after = process_sample(pid)
            # A fresh client offers only this group, with no PSK or resumption.
            # Keep the traced preflight out of this timing measurement.
            observed = result["negotiated_group"]
            require(result["verified"] and (observed == group or (alpn == "h3" and observed is None)),
                    f"the timed {group} handshake did not verify")
            samples[group].append({
                "client_elapsed_ms": round(elapsed * 1000, 3),
                "client_cpu_ms": round(1000 * ((end_usage.ru_utime - usage.ru_utime)
                                                + (end_usage.ru_stime - usage.ru_stime)), 3),
                "edge_cpu_ticks": server_end - server_start,
                "max_observed_edge_rss_kib": max(rss_before, rss_after),
            })
    return {group: {
        "median_client_elapsed_ms": statistics.median(row["client_elapsed_ms"] for row in rows),
        "median_client_cpu_ms": statistics.median(row["client_cpu_ms"] for row in rows),
        "total_edge_cpu_ms": 1000 * sum(row["edge_cpu_ticks"] for row in rows) / ticks_per_second,
        "max_sampled_edge_rss_kib": max(row["max_observed_edge_rss_kib"] for row in rows),
        "edge_cpu_ticks_per_second": ticks_per_second,
        "samples": rows,
    } for group, rows in samples.items()}


def certificate_fixture(root: Path) -> tuple[ssl.SSLContext, Path, Path]:
    context, _ = _make_certificate(root)
    ca = root / "ca.pem"
    ca.write_text(ssl.DER_cert_to_PEM_cert(context.get_ca_certs(binary_form=True)[0]))
    wrong = root / "unrelated"
    wrong.mkdir()
    alternate, _ = _make_certificate(wrong)
    other_ca = wrong / "ca.pem"
    other_ca.write_text(ssl.DER_cert_to_PEM_cert(alternate.get_ca_certs(binary_form=True)[0]))
    return context, ca, other_ca


def inspect_tls(root: Path, source: Path, edge: Path, report: dict, tls_profile: str) -> None:
    seed_fixture(root, shell=("/bin/busybox", "sh"))
    context, ca, other_ca = certificate_fixture(root)
    for path in (root, *root.rglob("*")):
        os.chown(path, UNPRIVILEGED, UNPRIVILEGED)

    with engine(root, source, "default") as (process, log):
        backend, _ = wait_for_engine(process, log)
        report["conventional_default_loopback_http"] = True
        with socket.socket() as reservation:
            reservation.bind((LOOPBACK, 0))
            front = reservation.getsockname()[1]
        with conventional_tls(root, front, backend, context):
            control = report["conventional_nginx_tls13_control"] = {
                name: probe_tls(front, ca, "http/1.1", group=group)
                for name, group in (("default", None), ("hybrid_only", HYBRID), ("classical_only", CLASSICAL))
            }
            checked_group(control["hybrid_only"], HYBRID)
            checked_group(control["classical_only"], CLASSICAL)
            require(control["default"]["verified"], "default conventional client failed")
            control["tls12"] = probe_tls(front, ca, "http/1.1", version="-tls1_2")
            require(not control["tls12"]["verified"], "TLS 1.2 reached the TLS 1.3-only control")
        require(stop_engine(process, log), "conventional launcher did not shut down")

    profile = {"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_HTTP3_EDGE_BINARY": str(edge),
               "APP_ENGINE_HTTP3_CERT_FILE": str(root / "server.pem"),
               "APP_ENGINE_HTTP3_KEY_FILE": str(root / "server.key"), "APP_ENGINE_NATIVE_HTTP3": "1",
               "APP_ENGINE_HTTP3_TLS_PROFILE": tls_profile}
    strict = tls_profile == "hybrid-required"
    with engine(root, source, "native", **profile) as (process, log):
        front, backend = wait_for_lab(process, log)
        backhaul = report["actual_go_to_uvicorn_backhaul"] = measure_backhaul(ca, front, backend)
        if strict:
            require(backhaul["named_group"] == HYBRID, "real Go backhaul did not select the required hybrid group")
        missing = report["backhaul_without_client_certificate"] = backhaul_requires_client(backend)
        require(missing["exit"] != 0 and missing["server_certificate_received"] and not missing["received_http"],
                "backhaul did not reject an unenrolled client")
        report["front_http"] = {lane: probe(ca, front, selector) for lane, selector in
                                (("h3", "--http3-only"), ("h2", "--http2"), ("h1", "--http1.1"))}
        for lane, version in (("h3", "3"), ("h2", "2"), ("h1", "1.1")):
            require(verified(report["front_http"][lane], version), f"independent curl failed on {lane}")
        for alpn in ("h3", "h2", "http/1.1"):
            mode = report.setdefault("go_frontend", {})[alpn] = {
                label: probe_tls(front, ca, alpn, group=group, show_group=True)
                for label, group in (("default", None), ("hybrid_only", HYBRID), ("classical_only", CLASSICAL))
            }
            require(mode["default"]["verified"], "default Go client failed")
            checked_group(mode["hybrid_only"], HYBRID)
            if strict:
                checked_group(mode["default"], HYBRID)
                refused = mode["classical_only"]
                require(refused["exit_code"] != 0 and not refused["verified"] and refused["negotiated_group"] is None,
                        f"{alpn} did not refuse the X25519-only offer")
            else:
                checked_group(mode["classical_only"], CLASSICAL)
            mode["unrelated_trust_anchor"] = probe_tls(front, other_ca, alpn)
            require(not mode["unrelated_trust_anchor"]["verified"], "client accepted the wrong trust anchor")
        report["go_frontend_tls12"] = probe_tls(front, ca, "http/1.1", version="-tls1_2")
        require(not report["go_frontend_tls12"]["verified"], "TLS 1.2 reached the Go lab")
        children = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text().split()
        require(len(children) == 1, "expected only the supervised Go child")
        groups = (HYBRID,) if strict else (HYBRID, CLASSICAL)
        report["handshake_cost"] = {alpn: handshake_cost(ca, front, int(children[0]), alpn, groups)
                                    for alpn in ("h3", "h2")}
        require(stop_engine(process, log), "Go launcher did not shut down")

    # The default route and the existing public MCP perimeter cannot be silently
    # replaced by opting the same configuration into the browser-only lab.
    with engine(root, source, "conflicting-ingress", **profile, APP_ENGINE_TRUST_PROXY="1") as (process, log):
        process.wait(timeout=8)
        require(process.returncode != 0 and "without public or proxy ingress" in log.read_text(),
                "the lab accepted a conflicting ingress configuration")
    report["lab_rejected_conflicting_ingress"] = True
    report["strict_frontend_offer_policy"] = "verified" if strict else "not_selected"
    report["classical_only_client_accepted"] = {
        alpn: result["classical_only"]["verified"] for alpn, result in report["go_frontend"].items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--edge", required=True, type=Path)
    parser.add_argument("--tls-profile", choices=("compatibility", "hybrid-required"), default="compatibility")
    args = parser.parse_args()
    guard()
    report = {
        "schema_version": 1, "tls_profile": args.tls_profile, "recorded_at": datetime.now(timezone.utc).isoformat(),
        "architecture": platform.machine(), "linux_kernel": platform.release(), "python": platform.python_version(),
        "openssl_cli": command("openssl", "version").strip(), "python_ssl": ssl.OPENSSL_VERSION,
        "curl": command("curl", "--version").splitlines()[0], "tshark": command("tshark", "-v").splitlines()[0],
    }
    try:
        with tempfile.TemporaryDirectory(prefix="app-engine-tls-parity-") as tmp:
            inspect_tls(Path(tmp), args.source, args.edge, report, args.tls_profile)
    finally:
        print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
