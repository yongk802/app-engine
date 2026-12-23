"""Run standalone transport fixtures across disposable, measured Linux links."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

CLIENT_IP = "192.0.2.1"
SERVER_IP = "192.0.2.2"
ALTERNATE_IP = "192.0.2.5"
ALTERNATE_PEER = "192.0.2.6"
SCRIPT = Path(__file__).resolve()
PROBE = SCRIPT.with_name("transport_network_probe.py")
MARKER = "APP_ENGINE_DISPOSABLE_NETWORK_LAB"


class LabError(RuntimeError):
    """A failed lab precondition or an unsuccessful measurement."""


@dataclass(frozen=True)
class Network:
    client: int
    server: int


@dataclass(frozen=True)
class Profile:
    rtt_ms: float = 0
    jitter_ms: float = 0
    loss_percent: float = 0
    rate_mbit: float = 0
    burst: bool = False
    event: str = "none"

    def netem(self, seed: int) -> list[str]:
        if not (self.rtt_ms or self.jitter_ms or self.loss_percent or self.rate_mbit or self.burst):
            return []
        options = ["limit", "2048"]
        if self.rtt_ms or self.jitter_ms:
            options.extend(["delay", f"{self.rtt_ms / 2:g}ms"])
            if self.jitter_ms:
                options.extend([f"{self.jitter_ms:g}ms", "distribution", "normal"])
        if self.burst:
            options.extend(["loss", "gemodel", "2%", "30%", "70%", "0.1%"])
        elif self.loss_percent:
            options.extend(["loss", "random", f"{self.loss_percent:g}%"])
        if self.rate_mbit:
            options.extend(["rate", f"{self.rate_mbit:g}mbit"])
        return [*options, "seed", str(seed)]


PRESETS = {
    "clean": Profile(),
    "primary": Profile(rtt_ms=50, loss_percent=1),
    "burst": Profile(rtt_ms=50, burst=True),
    "jitter-bandwidth": Profile(rtt_ms=50, jitter_ms=5, rate_mbit=8),
    "disconnect": Profile(event="disconnect"),
    "udp-blocked": Profile(event="udp-blocked"),
    "nat-rebind": Profile(event="nat-rebind"),
    "path-migration": Profile(event="path-migration"),
}


def command(*arguments: str, timeout: float = 10) -> str:
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        raise LabError(f"{' '.join(arguments[:4])} failed ({result.returncode}): {result.stderr.strip()[:250]}")
    return result.stdout


def isolate() -> dict:
    if sys.platform != "linux" or os.getpid() != 1 or os.geteuid() != 0 or os.environ.get(MARKER) != "1":
        raise LabError("worker must run as PID 1 in the dedicated Docker lab")
    interfaces = outer_interfaces()
    routes = sum(
        len(json.loads(command("ip", family, "-j", "route", "show", "default")))
        for family in ("-4", "-6")
    )
    if interfaces != ["lo"] or routes:
        raise LabError("dedicated Docker lab must have only loopback and no default route")
    return {"outer_interfaces": interfaces, "default_routes": routes, "published_ports": 0}


def outer_interfaces() -> list[str]:
    return sorted(link["ifname"] for link in json.loads(command("ip", "-j", "link", "show")))


def in_namespace(holder: int, *arguments: str) -> list[str]:
    return ["nsenter", "-t", str(holder), "-n", *arguments]


def create_link(network: Network, name: str, peer: str, client_address: str, server_address: str) -> dict:
    command("ip", "link", "add", name, "type", "veth", "peer", "name", peer)
    for holder, device, address in ((network.client, name, client_address), (network.server, peer, server_address)):
        command("ip", "link", "set", device, "netns", str(holder))
        command(*in_namespace(holder, "ip", "address", "add", f"{address}/30", "dev", device))
        command(*in_namespace(holder, "ip", "link", "set", device, "up"))
    offloads_disabled = shutil.which("ethtool") is not None
    if offloads_disabled:
        for holder, device in ((network.client, name), (network.server, peer)):
            command(*in_namespace(holder, "ethtool", "-K", device, "tso", "off", "gso", "off", "gro", "off"))
    return {"client_device": name, "server_device": peer, "segmentation_offloads_disabled": offloads_disabled}


@contextmanager
def private_network(alternate: bool, receipt: dict):
    try:
        with ExitStack() as holders:
            network = Network(start_namespace(holders), start_namespace(holders))
            if os.readlink(f"/proc/{network.client}/ns/net") == os.readlink(f"/proc/{network.server}/ns/net"):
                raise LabError("client and server must occupy different namespaces")
            links = [create_link(network, "ae-client0", "ae-server0", CLIENT_IP, SERVER_IP)]
            if alternate:
                links.append(create_link(network, "ae-client1", "ae-server1", ALTERNATE_IP, ALTERNATE_PEER))
                command(*in_namespace(network.client, "ip", "rule", "add", "from", f"{ALTERNATE_IP}/32", "table", "101"))
                command(*in_namespace(network.client, "ip", "route", "add", f"{SERVER_IP}/32", "via", ALTERNATE_PEER,
                                      "dev", "ae-client1", "onlink", "table", "101"))
            receipt["links"] = links
            for holder in (network.client, network.server):
                for family in ("-4", "-6"):
                    if command(*in_namespace(holder, "ip", family, "route", "show", "default")).strip():
                        raise LabError("unexpected default route inside the private test link")
            yield network, links
    finally:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        clean = {entry.name for entry in Path("/proc").iterdir() if entry.name.isdecimal()} == {"1"}
        receipt["cleanup"] = {
            "clients_and_servers_reaped": clean,
            "namespaces_removed": clean and outer_interfaces() == ["lo"],
        }


def start_namespace(holders: ExitStack) -> int:
    outer = os.readlink("/proc/self/ns/net")
    holder = holders.enter_context(supervised(["unshare", "-n", "sleep", "infinity"]))
    deadline = time.monotonic() + 3
    while holder.poll() is None and time.monotonic() < deadline:
        if os.readlink(f"/proc/{holder.pid}/ns/net") != outer:
            command(*in_namespace(holder.pid, "ip", "link", "set", "lo", "up"))
            return holder.pid
        time.sleep(.02)
    raise LabError("could not create a private network namespace with unshare")


def apply_profile(network: Network, profile: Profile, seed: int, links: list[dict]) -> dict:
    configured = {}
    for index, link in enumerate(links):
        for direction, namespace, label, offset in (
            ("client", network.client, "client_device", 0), ("server", network.server, "server_device", 1),
        ):
            device = link[label]
            direction_seed = seed + 2 * index + offset
            options = profile.netem(direction_seed)
            if options:
                command(*in_namespace(namespace, "tc", "qdisc", "add", "dev", device, "root", "netem", *options))
            effective = command(*in_namespace(namespace, "tc", "-d", "qdisc", "show", "dev", device)).strip()
            if options and f"seed {direction_seed}" not in effective:
                raise LabError("kernel did not report the configured netem seed")
            key = direction if not index else f"{direction}_alternate"
            configured[key] = {"seed": direction_seed if options else None, "device": device,
                               "options": options, "effective": effective}
    if profile.event == "udp-blocked":
        command(*in_namespace(network.client, "tc", "qdisc", "add", "dev", "ae-client0", "clsact"))
        for protocol in ("ip", "ipv6"):
            command(*in_namespace(network.client, "tc", "filter", "add", "dev", "ae-client0", "egress", "protocol", protocol,
                                  "flower", "ip_proto", "udp", "action", "drop"))
    return configured


def observed_routes(network: Network, alternate: bool) -> dict:
    routes = {}
    for name, address, device in [("primary", CLIENT_IP, "ae-client0"), ("alternate", ALTERNATE_IP, "ae-client1")]:
        if name == "alternate" and not alternate:
            break
        route, = json.loads(command(*in_namespace(network.client, "ip", "-j", "route", "get", SERVER_IP, "from", address)))
        if route["dev"] != device:
            raise LabError(f"the {name} probe route did not use its private test interface")
        routes[name] = {"from": address, "to": SERVER_IP, "device": device}
    return routes


def counters(network: Network, links: list[dict], udp_blocked: bool) -> dict:
    snapshot = {}
    for index, link in enumerate(links):
        for direction, namespace, label in (
            ("client", network.client, "client_device"), ("server", network.server, "server_device"),
        ):
            key = direction if not index else f"{direction}_alternate"
            snapshot[key] = json.loads(
                command(*in_namespace(namespace, "tc", "-j", "-s", "qdisc", "show", "dev", link[label]))
            )
    if udp_blocked:
        snapshot["udp_filter"] = json.loads(command(
            *in_namespace(network.client, "tc", "-j", "-s", "filter", "show", "dev", "ae-client0", "egress")
        ))
    return snapshot


def probe(namespace: int, *arguments: str, timeout: int = 35) -> dict:
    result = command(*in_namespace(namespace, sys.executable, str(PROBE), *arguments), timeout=timeout)
    return json.loads(result)


@contextmanager
def supervised(argv: list[str], env: dict | None = None):
    process = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True, env=env)
    try:
        yield process
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=4)


def wait_for_echo(client: int, server: subprocess.Popen) -> None:
    deadline = time.monotonic() + 6
    while server.poll() is None and time.monotonic() < deadline:
        result = subprocess.run(
            in_namespace(client, sys.executable, str(PROBE), "ready"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False,
        )
        if result.returncode == 0:
            return
        time.sleep(.05)
    raise LabError("synthetic server did not become reachable on the private link")


def measure_profile(network: Network, profile: Profile, seed: int, packets: int, links: list[dict], result: dict) -> None:
    result["observations"] = observed = {}
    with supervised(in_namespace(network.server, sys.executable, str(PROBE), "server")) as server:
        wait_for_echo(network.client, server)
        observed["clean"] = probe(network.client, "observe", str(min(packets, 150)))
        result["shape_receipts"] = apply_profile(network, profile, seed, links)
        if profile.event == "disconnect":
            command(*in_namespace(network.client, "ip", "link", "set", "ae-client0", "down"))
            try:
                observed["outage"] = probe(network.client, "outage")
            finally:
                command(*in_namespace(network.client, "ip", "link", "set", "ae-client0", "up"))
            wait_for_echo(network.client, server)
        observed["shaped"] = probe(network.client, "observe", str(packets))
        if profile.event in {"nat-rebind", "path-migration"}:
            mode = "alternate" if profile.event == "path-migration" else "same-path"
            observed["peer_change"] = probe(network.client, "peer", mode)

    clean, shaped = observed["clean"], observed["shaped"]
    checks = {"tcp_echo": len(clean["tcp"]["samples_ms"]) == len(shaped["tcp"]["samples_ms"]) == 6}
    if profile.event == "disconnect":
        checks["disconnect_and_recovery"] = not observed["outage"]["tcp_available"] and checks["tcp_echo"]
    if profile.event == "udp-blocked":
        checks["udp_blocked_tcp_available"] = clean["udp"]["received"] > 0 and shaped["udp"]["received"] == 0
    else:
        checks["shaped_udp_observed"] = shaped["udp"]["received"] > 0
        if profile.rtt_ms and shaped["udp"]["received"]:
            difference = statistics.median(row["rtt_ms"] for row in shaped["udp"]["samples"]) - statistics.median(
                row["rtt_ms"] for row in clean["udp"]["samples"]
            )
            observed["rtt_delta_ms"] = difference
            tolerance = max(3, profile.rtt_ms * .25, profile.jitter_ms * 2)
            checks["rtt_measured"] = abs(difference - profile.rtt_ms) <= tolerance
        if profile.loss_percent or profile.burst:
            checks["packet_loss_observed"] = bool(shaped["udp"]["missing_sequences"])
        if profile.jitter_ms:
            samples = [row["rtt_ms"] for row in shaped["udp"]["samples"]]
            checks["jitter_observed"] = len(samples) > 10 and statistics.stdev(samples) >= profile.jitter_ms / 3
        if profile.rate_mbit:
            checks["rate_limit_observed"] = (
                shaped["tcp"]["echo_payload_bytes_per_second"] <= profile.rate_mbit * 1e6 / 8 * 1.25
                and shaped["tcp"]["bulk_round_trip_seconds"] > clean["tcp"]["bulk_round_trip_seconds"]
            )
    if "peer_change" in observed:
        peer = observed["peer_change"]
        first, second = peer["observed_peers"]
        checks["same_client_socket"] = peer["same_client_socket"]
        if profile.event == "nat-rebind":
            checks["peer_tuple_changed"] = first["address"] == second["address"] and first["port"] != second["port"]
        else:
            checks["peer_tuple_changed"] = first["address"] == CLIENT_IP and second["address"] == ALTERNATE_IP
    result["checks"] = checks


def manifest(path: Path) -> dict:
    with path.open("rb") as source:
        raw = source.read(32_769)
    if len(raw) > 32_768:
        raise LabError("workload manifest exceeds 32 KiB")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) - {"schema_version", "server", "client", "startup_delay_ms"}:
        raise LabError("use a versioned workload manifest with server/client argv arrays")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise LabError("workload manifest schema_version must be 1")
    for key in ("server", "client"):
        argv = data.get(key)
        if not isinstance(argv, list) or not argv or len(argv) > 64 or not all(isinstance(arg, str) and arg for arg in argv):
            raise LabError(f"{key} must be a nonempty structured argv array")
    delay = data.get("startup_delay_ms", 500)
    if type(delay) is not int or not 0 <= delay <= 10_000:
        raise LabError("startup_delay_ms must be 0–10000")
    return {**data, "startup_delay_ms": delay, "sha256": hashlib.sha256(raw).hexdigest()}


def run_workload(network: Network, spec: dict, profile: Profile, timeout: int) -> dict:
    env = {
        **os.environ, "AE_LAB_SERVER_IP": SERVER_IP, "AE_LAB_CLIENT_IP": CLIENT_IP,
        "AE_LAB_ALTERNATE_CLIENT_IP": ALTERNATE_IP if profile.event == "path-migration" else "",
        "AE_LAB_EVENT": profile.event,
    }
    def interrupt() -> dict:
        time.sleep(.5)
        command(*in_namespace(network.client, "ip", "link", "set", "ae-client0", "down"))
        start = time.monotonic_ns()
        try:
            time.sleep(.25)
        finally:
            command(*in_namespace(network.client, "ip", "link", "set", "ae-client0", "up"))
        restored = time.monotonic_ns()
        return {"type": "link_down_up", "down_monotonic_ns": start, "up_monotonic_ns": restored,
                "duration_ms": (restored - start) / 1e6}

    server = sup_args(network.server, spec["server"])
    client = sup_args(network.client, spec["client"])
    with supervised(server, env) as backend, ThreadPoolExecutor(max_workers=1) as scheduler:
        time.sleep(spec["startup_delay_ms"] / 1000)
        if backend.poll() is not None:
            raise LabError("workload server exited before the test client")
        start = time.monotonic_ns()
        event = scheduler.submit(interrupt) if profile.event == "disconnect" else None
        limit = 8 * 1024 * 1024
        with tempfile.TemporaryFile() as output:
            completed = subprocess.run(client, env=env, stdout=output, stderr=subprocess.DEVNULL,
                                       timeout=timeout, check=False)
            finished = time.monotonic_ns()
            output.seek(0)
            raw = output.read(limit + 1)
        if len(raw) > limit:
            raise LabError("workload client receipt exceeds 8 MiB")
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            raise LabError("workload client must emit a single synthetic JSON object")
        events = [event.result()] if event is not None else []
    return {"manifest_sha256": spec["sha256"], "elapsed_seconds": (finished - start) / 1e9,
            "client_start_monotonic_ns": start, "client_exit_monotonic_ns": finished,
            "exit_code": completed.returncode, "link_events": events, "client_receipt": receipt}


def sup_args(namespace: int, argv: list[str]) -> list[str]:
    return in_namespace(namespace, sys.executable, str(PROBE), "exec", *argv)


def run_worker() -> int:
    try:
        isolated = isolate()
    except LabError as error:
        print(error, file=sys.stderr)
        return 2
    request = json.load(sys.stdin)
    profile = Profile(**request["parameters"])
    result = {"schema_version": 1, "profile": request["profile"], "parameters": request["parameters"],
              "seed": request["seed"], "image_id": request["image_id"], "isolation": isolated,
              "kernel": os.uname().release, "tc_version": command("tc", "-V").strip(), "status": "BLOCKED"}
    try:
        with private_network(profile.event == "path-migration", result) as (network, links):
            result["routes"] = observed_routes(network, profile.event == "path-migration")
            measure_profile(network, profile, request["seed"], request["probe_packets"], links, result)
            result["probe_counters"] = counters(network, links, profile.event == "udp-blocked")
            if request["workload"]:
                before = counters(network, links, profile.event == "udp-blocked")
                result["workload"] = run_workload(network, request["workload"], profile, request["timeout"])
                result["workload_counters"] = {
                    "before": before, "after": counters(network, links, profile.event == "udp-blocked"),
                }
    except (LabError, OSError, ValueError, subprocess.SubprocessError) as error:
        result["error"] = str(error) if isinstance(error, LabError) else type(error).__name__
    else:
        ok = all(result["checks"].values()) and all(result["cleanup"].values())
        if request["workload"]:
            workload = result["workload"]
            successful = workload["exit_code"] == 0
            if profile.event == "disconnect":
                event, = workload["link_events"]
                workload["client_spanned_interruption"] = (
                    workload["client_start_monotonic_ns"] <= event["down_monotonic_ns"]
                    <= event["up_monotonic_ns"] <= workload["client_exit_monotonic_ns"]
                )
                successful = successful and workload["client_spanned_interruption"]
            ok = ok and successful
        result["status"] = "PASS" if ok else "FAIL"
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 1


def run_container(args: argparse.Namespace, profile: Profile) -> int:
    image_id = command("docker", "image", "inspect", "--format", "{{.Id}}", args.image, timeout=30).strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise LabError("Docker did not resolve the local lab image to one immutable ID")
    request = {"profile": args.profile, "parameters": vars(profile), "seed": args.seed,
               "probe_packets": args.probe_packets, "image_id": image_id, "timeout": args.timeout,
               "workload": manifest(args.workload) if args.workload else None}
    with tempfile.TemporaryDirectory(prefix="app-engine-netlab-") as scratch:
        cid = Path(scratch) / "container-id"
        invocation = [
            "docker", "run", "--rm", "--pull=never", "-i", "--cidfile", str(cid),
            "--network", "none", "--read-only", "--security-opt", "no-new-privileges",
            "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "SYS_ADMIN",
            "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
            "--tmpfs", "/tmp:size=16m",
            "--env", f"{MARKER}=1", "--entrypoint", "python3",
            "--volume", f"{SCRIPT}:/lab/{SCRIPT.name}:ro", "--volume", f"{PROBE}:/lab/{PROBE.name}:ro",
            image_id, f"/lab/{SCRIPT.name}", "--worker",
        ]
        try:
            completed = subprocess.run(invocation, input=json.dumps(request), text=True, check=False,
                                       timeout=args.timeout + 95)
        finally:
            if cid.is_file() and re.fullmatch(r"[0-9a-f]{64}", container := cid.read_text().strip()):
                subprocess.run(["docker", "stop", "--time", "2", container], check=False, timeout=15,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return completed.returncode


def main() -> int:
    if sys.argv[1:] == ["--worker"]:
        return run_worker()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="already-built local Linux lab image")
    parser.add_argument("--profile", choices=PRESETS, default="clean")
    parser.add_argument("--seed", type=int, default=20261222)
    parser.add_argument("--rtt-ms", type=float)
    parser.add_argument("--jitter-ms", type=float, help="one-way delay jitter")
    parser.add_argument("--loss-percent", type=float, help="independent loss per direction")
    parser.add_argument("--rate-mbit", type=float, help="per-direction link rate")
    parser.add_argument("--probe-packets", type=int, default=800)
    parser.add_argument("--workload", type=Path, help="synthetic JSON manifest for image-contained server/client")
    parser.add_argument("--timeout", type=int, default=180, help="workload timeout in seconds")
    args = parser.parse_args()
    if not 0 <= args.seed <= 2**32 - 4 or not 50 <= args.probe_packets <= 5000 or not 5 <= args.timeout <= 3600:
        parser.error("use a 32-bit lab seed with room for four directions, 50–5000 probes and a 5–3600 s timeout")
    overrides = {key: getattr(args, key) for key in ("rtt_ms", "jitter_ms", "loss_percent", "rate_mbit")
                 if getattr(args, key) is not None}
    profile = replace(PRESETS[args.profile], **overrides)
    if not (0 <= profile.rtt_ms <= 200 and 0 <= profile.jitter_ms <= profile.rtt_ms / 2
            and 0 <= profile.loss_percent <= 5 and 0 <= profile.rate_mbit <= 1000):
        parser.error("use RTT 0–200 ms, jitter at most half RTT, loss 0–5%, and rate 0–1000 Mbit/s")
    if profile.burst and profile.loss_percent:
        parser.error("the burst preset supplies its own loss model")
    try:
        return run_container(args, profile)
    except (LabError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error) if isinstance(error, LabError) else type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
