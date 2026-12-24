"""Exercise the actual Go profile and rollback inside an isolated Linux container."""

from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import os
import platform
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import benchmark_managed_transport as managed
import httpx
from benchmark_transport import engine_environment, stop_engine, wait_for_engine
from transport_benchmark_tls import (
    NGINX_ENV,
    _make_certificate,
    _nginx_config,
    _stop_nginx,
    _wait_for_tls,
)

LOOPBACK = "127.0.0.1"
UNPRIVILEGED = 65534
READY = re.compile(r"App Engine Go lab ready at https://127\.0\.0\.1:(\d+) "
                   r"\(backhaul https://127\.0\.0\.1:(\d+)\)")
SAVE_PATH = f"/api/app-state/{managed.APP}"
SAVE_DATA = {"fixture": "persist-app-state-across-transport-rollback"}
WORKLOAD = argparse.Namespace(repetitions=1, sessions=4, upload_bytes=1_048_576,
                              event_count=12, event_interval_ms=25, slow_read_ms=40)


def command(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=10)


def guard() -> None:
    links = json.loads(command("ip", "-j", "link", "show"))
    managed.require([link["ifname"] for link in links] == ["lo"], "verification requires network-none isolation")
    managed.require(not json.loads(command("ip", "-j", "route", "show", "default")), "unexpected default route")


@contextmanager
def engine(root: Path, source: Path, name: str, **settings: str):
    env = {**engine_environment(root), "APP_ENGINE_PROCESS_ISOLATION": "legacy", **settings}
    log_path = root / f"{name}.log"
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "app_engine"], cwd=source, env=env,
            user=UNPRIVILEGED, group=UNPRIVILEGED, extra_groups=[],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    try:
        yield process, log_path
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)


@contextmanager
def conventional_tls(root: Path, port: int, backend: int, tls: ssl.SSLContext):
    nginx = shutil.which("nginx")
    managed.require(nginx is not None, "nginx is required for the conventional HTTPS rollback")
    default_config = _nginx_config(port, backend)
    (root / "nginx.conf").write_text(default_config.replace(
        "        location / {", '        http2 on;\n        add_header Alt-Svc clear always;\n\n        location / {',
    ))
    log_path = root / "nginx.stderr.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [nginx, "-p", f"{root}/", "-c", "nginx.conf", "-e", "stderr"], cwd=root, env=NGINX_ENV,
            user=UNPRIVILEGED, group=UNPRIVILEGED, extra_groups=[], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        )
    try:
        _wait_for_tls(process, log_path, port, tls)
        yield
    finally:
        managed.require(_stop_nginx(process), "conventional TLS proxy failed to shut down")


def wait_for_lab(process: subprocess.Popen, log: Path) -> tuple[int, int]:
    deadline = time.monotonic() + 12
    while process.poll() is None and time.monotonic() < deadline:
        if match := READY.search(log.read_text(errors="replace")):
            return int(match[1]), int(match[2])
        time.sleep(0.025)
    raise RuntimeError(f"Go lab failed to become ready (exit {process.poll()})")


def probe(ca: Path, port: int, protocol: str, cache: Path | None = None) -> dict:
    opts = ["--alt-svc", str(cache)] if cache else []
    completed = subprocess.run(
        ["curl", "--disable", "--noproxy", "*", "--cacert", str(ca), "--tlsv1.3", "--tls-max", "1.3",
         protocol, *opts, "--max-time", "3", "--silent", "--output", "/dev/null",
         "--write-out", "%{http_version}\t%{response_code}\t%{ssl_verify_result}\t%header{alt-svc}",
         f"https://{LOOPBACK}:{port}/api/engine"],
        text=True, capture_output=True, timeout=5, check=False,
    )
    version, status, tls_verify, advertisement = completed.stdout.split("\t")
    return {"exit": completed.returncode, "version": version, "status": int(status),
            "tls_verify_result": int(tls_verify), "alt_svc": advertisement}


def verified(sample: dict, version: str) -> bool:
    return (sample["exit"], sample["status"], sample["version"], sample["tls_verify_result"]) == (0, 200, version, 0)


def early_http1_response(port: int, tls: ssl.SSLContext | None = None, *, expect: bool) -> int:
    connection = (http.client.HTTPSConnection(LOOPBACK, port, timeout=2, context=tls) if tls else
                  http.client.HTTPConnection(LOOPBACK, port, timeout=2))
    try:
        # A sender that has only begun its body can still receive the method rejection.
        connection.putrequest("POST", "/api/engine")
        connection.putheader("Content-Length", "4096")
        if expect:
            connection.putheader("Expect", "100-continue")
        connection.endheaders(None if expect else b"disposable upload prefix")
        return connection.getresponse().status
    finally:
        connection.close()


def early_http1_responses(port: int, tls: ssl.SSLContext | None = None) -> dict:
    return {
        "expect_continue": early_http1_response(port, tls, expect=True),
        "partially_sent": early_http1_response(port, tls, expect=False),
    }


def backhaul_requires_client(port: int) -> dict:
    result = subprocess.run(
        ["openssl", "s_client", "-connect", f"{LOOPBACK}:{port}", "-tls1_3", "-quiet", "-ign_eof", "-state"],
        input="",
        capture_output=True, text=True, timeout=5, check=False,
    )
    return {
        "exit": result.returncode,
        "server_certificate_received": "read server certificate" in result.stderr.lower(),
        "received_http": bool(re.search(r"^HTTP/1\.[01] ", result.stdout, flags=re.MULTILINE)),
    }


@contextmanager
def block_udp(port: int):
    command("tc", "qdisc", "add", "dev", "lo", "clsact")
    try:
        command("tc", "filter", "add", "dev", "lo", "egress", "protocol", "ip", "pref", "10",
                "flower", "ip_proto", "udp", "dst_port", str(port), "action", "drop")
        yield
    finally:
        command("tc", "qdisc", "del", "dev", "lo", "clsact")


@contextmanager
def impair_udp(port: int):
    command("tc", "qdisc", "add", "dev", "lo", "root", "handle", "1:", "prio", "bands", "3",
            "priomap", *("2",) * 16)
    try:
        for index, field, seed in [(1, "dst_port", "20261222"), (2, "src_port", "20261223")]:
            command("tc", "qdisc", "add", "dev", "lo", "parent", f"1:{index}", "handle", f"{index}0:",
                    "netem", "delay", "25ms", "loss", "random", "0.5%", "seed", seed)
            command("tc", "filter", "add", "dev", "lo", "parent", "1:", "protocol", "ip", "pref", str(index),
                    "flower", "ip_proto", "udp", field, str(port), "classid", f"1:{index}")
        yield
    finally:
        command("tc", "qdisc", "del", "dev", "lo", "root")


async def verify_stream_reset(ca: Path, port: int, session: dict, pid: int) -> dict:
    from http3_proxy_client import CurlTransport

    transport = CurlTransport("h3", ca, 1)
    async with httpx.AsyncClient(base_url=f"https://{LOOPBACK}:{port}", transport=transport, timeout=10,
                                 trust_env=False) as client:
        suite = managed.ManagedBenchmark(client, port, WORKLOAD, version="HTTP/3")
        ready = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            sibling = group.create_task(suite.stream(session, 24, 40, ready=ready))
            await asyncio.wait_for(ready.wait(), timeout=4)
            cancelled = await suite.cancellation(session, 99, pid)
            managed.require(not sibling.done(), "sibling stream ended before the reset was observed")
        managed.require(transport.new_connections == 1, "stream reset and sibling did not share one QUIC connection")
        return {"cancellation": cancelled, "sibling_events": sibling.result()["event_count"], "connections": 1}


async def app_state_headers(suite: managed.ManagedBenchmark) -> dict:
    listing = suite.checked(await suite.client.get("/api/apps"), 200, "discover the app-state capability")
    app = next(item for item in listing.json() if item["id"] == managed.APP)
    token = parse_qs(urlsplit(app["url"]).fragment)["atrium_state_token"][0]
    return {**suite.app_headers, "X-App-State-Token": token}


async def check_managed(
    ca: Path, port: int, process: subprocess.Popen, report: dict,
) -> tuple[dict, float, int]:
    from http3_proxy_client import CurlTransport

    async with httpx.AsyncClient(base_url=f"https://{LOOPBACK}:{port}", transport=CurlTransport("h3", ca, 4),
                                 timeout=10, trust_env=False) as client:
        suite = managed.ManagedBenchmark(client, port, WORKLOAD, version="HTTP/3")
        await suite.run(report["managed"])
        key = suite.checked(await client.post(
            managed.KEYS, headers=suite.admin_headers,
            json={"name": "disposable-rollback-check", "apps": [managed.APP], "tools": [managed.TOOL]},
        ), 200, "create rollback credential").json()
        headers = await app_state_headers(suite)
        suite.checked(await client.put(SAVE_PATH, headers=headers, json=SAVE_DATA), 200, "save fixture app state")
        session, _ = await suite.open_session()
        pid = await suite.child_pid(session)
        report["shared_connection_stream_reset"] = await verify_stream_reset(ca, port, session, pid)
        with impair_udp(port):
            impairment = report["impairment"] = {"loss_percent_per_direction": 0.5, "added_rtt_ms": 50,
                                                  "seeds": [20261222, 20261223]}
            suite.args = argparse.Namespace(**{**vars(WORKLOAD), "upload_bytes": 4_194_304})
            impairment["upload"] = await suite.upload(session)
            impairment["stream"] = await suite.stream(session, 48, 20, event_bytes=65_536)
            raw = json.loads(command("tc", "-j", "-s", "qdisc", "show", "dev", "lo"))
            rows = {row["handle"]: {"packets": row["packets"], "drops": row["drops"]}
                    for row in raw if row["kind"] == "netem"}
            managed.require(all(rows.get(handle, {}).get("packets", 0) > 0 for handle in ("10:", "20:")),
                            "impairment did not classify packets in both directions")
            impairment["client_to_edge"] = rows["10:"]
            impairment["edge_to_client"] = rows["20:"]

        ready = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            stream = group.create_task(suite.stream(session, 16, 40, ready=ready))
            await asyncio.wait_for(ready.wait(), timeout=4)
            rollback_start = time.monotonic()
            process.terminate()
        report["finite_stream_drain"] = {**stream.result(), "shutdown_to_stream_end_seconds":
                                         time.monotonic() - rollback_start}
        managed.require(report["finite_stream_drain"]["shutdown_to_stream_end_seconds"] < 5,
                        "finite stream missed the drain deadline")
        return key, rollback_start, pid


async def verify_state(port: int, tls: ssl.SSLContext, key: dict) -> None:
    async with httpx.AsyncClient(base_url=f"https://{LOOPBACK}:{port}", verify=tls, timeout=5,
                                 trust_env=False) as client:
        suite = managed.ManagedBenchmark(client, port, WORKLOAD)
        suite.mcp_headers = {"Authorization": f"Bearer {key['key']}", "Accept": "application/json, text/event-stream"}
        response, _ = await suite.rpc("tools/list")
        managed.require({tool["name"] for tool in response.json()["result"]["tools"]} == {managed.TOOL},
                        "rollback did not preserve the exact scoped grant")
        headers = await app_state_headers(suite)
        saved = suite.checked(await client.get(SAVE_PATH, headers=headers), 200, "read saved fixture state")
        managed.require(saved.json() == SAVE_DATA, "rollback lost application state")
        # A standalone launch approval lives only in the old process. The
        # usual preview and approval flow must still work after rollback.
        await suite.setup_approval()
        session, _ = await suite.open_session()
        await suite.release_sessions([session], await suite.child_pid(session))
        suite.checked(await client.delete(f"{managed.KEYS}/{key['id']}", headers=suite.admin_headers),
                      204, "revoke rollback credential")
        await suite.rpc("tools/list", expected_status=401)


def wait_until_closed(port: int) -> None:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((LOOPBACK, port), timeout=0.2):
                time.sleep(0.05)
        except ConnectionRefusedError:
            return
    raise RuntimeError("retired lab endpoint still accepts TCP connections")


def verify_failures(root: Path, args: argparse.Namespace, profile: dict, report: dict) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation:
        reservation.bind((LOOPBACK, 0))
        occupied_port = reservation.getsockname()[1]
        with engine(root, args.source, "occupied-udp", **profile, APP_ENGINE_NATIVE_HTTP3="1",
                    APP_ENGINE_PORT=str(occupied_port)) as (process, log):
            process.wait(timeout=12)
            output = log.read_text()
            managed.require(process.returncode != 0 and "UDP listener unavailable" in output
                            and not READY.search(output) and "Application shutdown complete." in output,
                            "UDP bind failure did not fail closed before readiness")
            wait_until_closed(occupied_port)
        report["occupied_udp_failed_closed"] = True

    with engine(root, args.source, "edge-crash", **profile, APP_ENGINE_NATIVE_HTTP3="1") as (process, log):
        port, backend = wait_for_lab(process, log)
        children = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text().split()
        managed.require(len(children) == 1, "expected a single owned Go subprocess")
        os.kill(int(children[0]), signal.SIGKILL)
        process.wait(timeout=8)
        managed.require(process.returncode != 0 and "Application shutdown complete." in log.read_text(),
                        "supervisor did not retire the backend after child failure")
        wait_until_closed(port)
        wait_until_closed(backend)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.bind((LOOPBACK, port))
        report["edge_crash_closed_all_listeners"] = True


def verify(root: Path, args: argparse.Namespace, report: dict) -> None:
    managed.seed_fixture(root, shell=("/bin/busybox", "sh"))
    tls, _ = _make_certificate(root)
    ca = root / "ca.pem"
    ca.write_text(ssl.DER_cert_to_PEM_cert(tls.get_ca_certs(binary_form=True)[0]))
    for path in (root, *root.rglob("*")):
        os.chown(path, UNPRIVILEGED, UNPRIVILEGED)
    cache = root / "alt-svc"
    profile = {"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_HTTP3_EDGE_BINARY": str(args.edge),
               "APP_ENGINE_HTTP3_CERT_FILE": str(root / "server.pem"),
               "APP_ENGINE_HTTP3_KEY_FILE": str(root / "server.key")}
    verify_failures(root, args, profile, report)
    with engine(root, args.source, "native", **profile, APP_ENGINE_NATIVE_HTTP3="1",
                APP_ENGINE_HTTP3_ADVERTISE="1") as (process, log):
        port, backend_port = wait_for_lab(process, log)
        missing = report["backhaul_without_client_certificate"] = backhaul_requires_client(backend_port)
        managed.require(missing["exit"] != 0 and missing["server_certificate_received"] and not missing["received_http"],
                        "private TLS did not reject the handshake with a missing client certificate")
        native = report["native"] = {
            "h3": probe(ca, port, "--http3-only"),
            "h2": probe(ca, port, "--http2", cache),
            "h1": probe(ca, port, "--http1.1"),
        }
        for key, version in [("h3", "3"), ("h2", "2"), ("h1", "1.1")]:
            managed.require(verified(native[key], version), f"could not verify {key} with independent curl")
        managed.require(native["h2"]["alt_svc"] == f'h3=":{port}"; ma=60', "unexpected H3 advertisement")
        rejected = native["http1_early_rejection"] = early_http1_responses(port, tls)
        managed.require(all(status == 405 for status in rejected.values()),
                        "Go edge did not deliver the application's early HTTP/1.1 response")
        managed.require("h3" in cache.read_text(), "client did not cache H3 advertisement")
        with block_udp(port):
            fallback = report["udp_blocked"] = {"strict": probe(ca, port, "--http3-only"),
                                               "fresh": probe(ca, port, "--http3"),
                                               "cached": probe(ca, port, "--http2", cache)}
            managed.require(fallback["strict"]["exit"] == 28 and fallback["strict"]["status"] == 0,
                            "H3-only client did not time out with UDP blocked")
            for mode in ("fresh", "cached"):
                managed.require(verified(fallback[mode], "2"), f"no verified same-authority TCP fallback ({mode})")
        restored_at = time.monotonic()
        restored = report["h3_after_unblock"] = probe(ca, port, "--http3-only")
        restored["elapsed_seconds"] = time.monotonic() - restored_at
        managed.require(verified(restored, "3") and restored["elapsed_seconds"] < 2,
                        "fresh H3 request failed to recover within two seconds of UDP restoration")
        key, rollback_start, managed_pid = asyncio.run(check_managed(ca, port, process, report))
        process.wait(timeout=5)
        elapsed = time.monotonic() - rollback_start
        drained = report["native_shutdown"] = {
            "clean_exit": process.returncode == 0 and "Application shutdown complete." in log.read_text(),
            "managed_child_exited": not Path(f"/proc/{managed_pid}").exists(),
            "elapsed_seconds": elapsed,
        }
        managed.require(drained["clean_exit"] and drained["managed_child_exited"] and elapsed < 5,
                        "native launcher and managed application did not shut down cleanly within five seconds")

    # Restore the conventional Uvicorn/TCP topology with the same HTTPS origin and state.
    with engine(root, args.source, "rollback") as (process, log):
        conventional_port, version = wait_for_engine(process, log)
        with conventional_tls(root, port, conventional_port, tls):
            managed.require("h3" in cache.read_text(), "expected a cached alternative before rollback")
            https = probe(ca, port, "--http2", cache)
            managed.require(verified(https, "2") and https["alt_svc"] == "clear",
                            "cached client did not reach conventional HTTPS or see Alt-Svc clear")
            managed.require(not any(" h3 " in line for line in cache.read_text().splitlines()
                                    if line and not line.startswith("#")),
                            "client retained the H3 alternative after clear")
            fresh = probe(ca, port, "--http1.1")
            managed.require(verified(fresh, "1.1"), "fresh TCP client could not reach the restored service")
            asyncio.run(verify_state(port, tls, key))
            control_status = early_http1_responses(conventional_port)
            managed.require(control_status == native["http1_early_rejection"],
                            "Go and direct Uvicorn returned different HTTP/1.1 method rejections")
            report["rollback"] = {"same_https_origin": True, "cached_client": https, "fresh_client": fresh, "version": version,
                                  "cached_alternative_cleared": True, "saved_app_state": True,
                                  "standalone_launch_reapproved": True,
                                  "direct_http1_early_rejection": control_status,
                                  "scoped_key_and_revocation": True,
                                  "elapsed_seconds": time.monotonic() - rollback_start}
            managed.require(report["rollback"]["elapsed_seconds"] <= 120, "conventional rollback exceeded 120 seconds")
        managed.require(stop_engine(process, log), "rollback launcher failed to exit cleanly")

    for udp in ("0", "1"):
        with engine(root, args.source, f"no-advertisement-udp-{udp}", **profile, APP_ENGINE_NATIVE_HTTP3=udp,
                    APP_ENGINE_PORT=str(port)) as (process, log):
            wait_for_lab(process, log)
            mode = report[f"advertisement_off_udp_{udp}"] = {
                "h1": probe(ca, port, "--http1.1"),
                "h2": probe(ca, port, "--http2", cache),
                "strict_h3": probe(ca, port, "--http3-only"),
            }
            managed.require(verified(mode["h1"], "1.1") and verified(mode["h2"], "2"),
                            "non-advertising Go mode lost conventional HTTPS")
            managed.require(not mode["h1"]["alt_svc"] and not mode["h2"]["alt_svc"], "H3 was advertised when disabled")
            if udp == "1":
                managed.require(verified(mode["strict_h3"], "3"), "disabling advertisement disabled H3")
            else:
                managed.require(mode["strict_h3"]["exit"] != 0 and mode["strict_h3"]["status"] == 0,
                                "H3 was accessible with UDP disabled")
            managed.require(stop_engine(process, log), "Go launcher failed to shut down")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--edge", type=Path, required=True)
    args = parser.parse_args()
    guard()
    report = {"date_utc": datetime.now(timezone.utc).isoformat(), "kernel": platform.release(),
              "architecture": platform.machine(), "python": platform.python_version(),
              "curl": command("curl", "--version").splitlines()[0], "managed": {"trials": []}}
    try:
        with tempfile.TemporaryDirectory(prefix="verify-app-engine-http3-") as tmp:
            verify(Path(tmp), args, report)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
