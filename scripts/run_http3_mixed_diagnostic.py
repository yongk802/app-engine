"""Two paired, diagnostic-only replays at 0.5% per direction on private loopback."""
from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import os
from pathlib import Path
import platform
import signal
import ssl
import sys
import tarfile
import tempfile
import time

import http3_mixed_containers as containers
import http3_mixed_diagnostic as client
from http3_mixed_diagnostic import require
from http3_mixed_guest import MAX_LINE, sanitize
from http3_mixed_shape import DIRECTIONS, OFF
from http3_static_server import CANDIDATE, FILES, REFERENCE
from run_linux_provider import interrupted, unique
from run_linux_switch import add, load_proof, sha
import stage_http3_artifacts as stage
import transport_benchmark_tls as tls

SCHEMA = "app-engine.paired-mixed-diagnostic.v1"
MODULES = ("http3_mixed_guest", "http3_mixed_server", "http3_mixed_diagnostic", "benchmark_transport",
           "benchmark_managed_transport", "benchmark_http3_mixed", "http3_proxy_client",
           "transport_benchmark_tls", "transport_benchmark_app")
SEEDS = (20261222, 20261224)
CONTROL = ["nginx_h2", "caddy_h3"]
DIAGNOSTIC = [*CONTROL, "go_h3"]


def schedule(mode):
    require(mode in ("probe", "control", "mixed"))
    if mode == "control":
        return [(SEEDS[0], CONTROL + CONTROL[::-1]), (SEEDS[1], CONTROL[::-1] + CONTROL)]
    return [(SEEDS[0], DIAGNOSTIC), (SEEDS[1], DIAGNOSTIC[::-1])][:(1 if mode == "probe" else 2)]


def profile(seed):
    return {"mtu": 1500, "delay_ms_per_direction": 25, "loss_percent_per_direction": .5, "offloads": OFF,
            "seeds": dict(zip(DIRECTIONS, (seed, seed + 1)))}


def public_shape(row):
    allowed = {"event", "stage", "status", "protocol", "port", "restored", "seed", "profile",
               "counters", "observed_loss_percent", "error"}
    require(row.keys() <= allowed)
    return {k: v for k, v in row.items() if k != "port"}


def verify_shape(row, arm, port, seed, final):
    require(row.get("protocol") == ("tcp" if arm == "nginx_h2" else "udp") and row.get("port") == port
            and row.get("seed") == seed and row.get("profile") == profile(seed))
    counters = row.get("counters", {})
    require(counters.keys() == set(DIRECTIONS))
    for item in counters.values():
        require(set(item) == {"bytes", "packets", "drops"} and all(
            type(v) is int and v >= 0 for v in item.values()))
    if not final:
        require(row["event"] == "ready" and not any(sum(item.values()) for item in counters.values()))
        return True
    require(row["event"] == "end" and row.get("status") == "PASS" and row["stage"] == "finished"
            and row["restored"] is True and all(v["packets"] and v["bytes"] for v in counters.values()))
    actual = {k: 100 * r["drops"] / (r["packets"] + r["drops"]) for k, r in counters.items()}
    require(actual == row.get("observed_loss_percent"))
    return max(actual.values()) < 1


def certificate(work):
    folder = work / "id"
    folder.mkdir(mode=0o700)
    tls_context, hashes = tls._make_certificate(folder)
    authority, = tls_context.get_ca_certs(binary_form=True)
    require(sha(authority) == hashes["ca_certificate_sha256"])
    (folder / "ca.pem").write_text(ssl.DER_cert_to_PEM_cert(authority))
    return hashes


def validate(arm, row, full):
    proto = client.ARMS[arm]
    version = "HTTP/" + proto[-1]
    probe = {"status": 200, "tls": "TLSv1.3", "alpn": proto, "verified": True, "http_version": version}
    require(row["status"] == "PASS" and row["probe"] == probe)
    if not full:
        return
    require(row["stage"] == "finished" and row["arm"] == arm and row["go_default"] is False
            and row["release"] == "BLOCKED" and row["requested_loss_percent_per_direction"] == .5)
    connections = row["primary_connections"]
    for phase in ("before", "after"):
        require(connections[phase] == [1] * 4 and connections["cancelled_" + phase] == [0] * 4)
    primary = row["primary"]
    require(primary["valid"] and primary["successful_short_requests"] == 512 and len(primary["epochs"]) == 8)
    latencies = []
    for i, epoch in enumerate(primary["epochs"]):
        client.validate_epoch(epoch, i, version)
        latencies.extend(r["latency_ms"] for r in epoch["short_requests"])
    require(primary["short_latency_ms"] == latencies and row["p99_ms"] is None
            and row["p95_ms"] == sorted(latencies)[math.ceil(.95 * 512) - 1])
    cpu = row["cpu"]
    require(set(cpu["resolution_ns"]) == {"engine", "edge", "app"}
            and all(0 < n <= 1000 for n in cpu["resolution_ns"].values()))
    verified = dict(cpu)
    client._totals(verified)
    require(verified == cpu and row["cleanup"]["verified"] and row["cleanup"]["child_exited"]
            and row["cleanup"]["closed_sessions"] == 4 and row["cleanup"]["active_launches"] == 0)


def _inputs(options, root):
    proof = load_proof(options.proof, options.sha256)
    require(proof["source"] == CANDIDATE and proof["tools"]["go"] == "go1.27.5")
    edge = options.root / "linux-arm64"
    require(not edge.is_symlink() and edge.is_file() and edge.stat().st_size == proof["edges"]["linux-arm64"]["bytes"])
    stage.build_info(stage.run("go", "version", "-m", edge), CANDIDATE, "linux", "arm64")
    binary = edge.read_bytes()
    require(sha(binary) == proof["edges"]["linux-arm64"]["sha256"])
    sources, pins = {}, {}
    for revision in (REFERENCE, CANDIDATE):
        stage.run("git", "merge-base", "--is-ancestor", revision, "HEAD")
        path = root / revision
        stage.archive(path, revision, FILES)
        table = stage.collect(path, FILES)
        require(table["requirements.txt"] == proof["pins"]["requirements.txt"])
        sources[revision] = {k: (path / k).read_bytes() for k in table}
        pins[revision] = sha(json.dumps(table, sort_keys=True).encode())
    modules = {name + ".py": (stage.ROOT / "scripts" / (name + ".py")).read_bytes() for name in MODULES}
    references = {"proof_sha256": options.sha256, "linux_edge_sha256": sha(binary), "go": "go1.27.5",
                  "archive_digests": pins, "candidate": CANDIDATE, "incumbent": REFERENCE,
                  "image": containers.IMAGE, "sources": {k: sha(v) for k, v in modules.items()},
                  "shaper": stage.sha(containers.SHAPER)}
    return (sources, modules, binary), references


def payload(arm, work, staged, *, candidate=CANDIDATE):
    sources, modules, binary = staged
    block = io.BytesIO()
    with tarfile.open(fileobj=block, mode="w") as bundle:
        for entry in ("ca.pem", "server.pem", "server.key"):
            add(bundle, "id/" + entry, (work / "id" / entry).read_bytes())
        for name, raw in modules.items():
            add(bundle, "scripts/" + name, raw)
        for name, raw in sources[candidate if arm == "go_h3" else REFERENCE].items():
            add(bundle, "source/" + name, raw)
        if arm == "go_h3":
            add(bundle, "edge", binary, True)
    return block.getvalue()


def exchange(docker, work, arm, seed, full, raw, row, *, study=False):
    jobs = row["teardown"] = {}
    mode = "mixed" if full else "probe"
    app_args = containers.application(arm, "reads-" + mode if study else mode, raw)
    with containers.start(docker, work, "app", app_args, jobs) as app:
        app.write(raw)
        row["stage"] = "app_ready"
        ready = app.frames.read(4096, "ready")
        if ready["event"] == "end":
            row["guest_stage"] = ready["stage"]
            app.finish(ready["status"])
            raise ValueError("app unavailable")
        require(ready["arm"] == arm and ready["client"] == {"pycurl": "7.45.7", **client.LIBRARIES})
        row["stage"] = "app_owner"
        cid = app.check("none", "65534:65534")
        args = containers.shaper(ready, cid, seed, study=study)
        port = ready["port"]
        row["stage"] = "shape_ready"
        with containers.start(docker, work, "shape", args, jobs) as shape:
            start = shape.frames.read(4096, "ready")
            row["before"] = public_shape(start)
            if start["event"] == "end":
                shape.finish(start["status"])
                raise ValueError("shape unavailable")
            row["stage"] = "shape_owner"
            shape.check("container:" + cid, "0:0")
            verify_shape(start, arm, port, seed, False)
            row["stage"] = "measuring"
            app.write(b"go\n")
            response = app.frames.read(MAX_LINE, "result")
            if response["event"] == "result":
                row["workload"] = sanitize(response["workload"])
            else:
                row["guest_stage"] = response.get("stage")
            shape.write(b"finish\n")
            row["stage"] = "shape_stop"
            end = shape.frames.read(4096, "end")
            row["after"] = public_shape(end)
            shape.finish(end["status"])
        row["stage"] = "app_stop"
        if response["event"] == "result":
            app.write(b"stop\n")
            response = app.frames.read(4096, "end")
        row["guest_stage"] = response["stage"]
        row["released"] = response["released"]
        if study and "resources" in response:
            row["resources"] = sanitize(response["resources"])
        app.finish(response["status"])
    row["stage"] = "verification"
    row["observed_below_one_percent"] = verify_shape(end, arm, port, seed, True)
    require(row["released"] and response["status"] == "PASS")
    validate(arm, row["workload"], full)
    if full:
        require(row["observed_below_one_percent"])
    row.update(status="PASS", stage="finished")


def encoded(data):
    return (json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n").encode()


def write(path, data, *, compressed=False):
    raw = encoded(data)
    require(0 < len(raw) < 3 << 20)
    if compressed:
        raw = gzip.compress(raw, compresslevel=6, mtime=0)
    with path.open("xb") as output:
        output.write(raw)
    require(stage.sha(path) == sha(raw))
    return sha(raw)


def _prior(options, report):
    if options.mode == "probe":
        return
    mode = "probe" if options.mode == "control" else "control"
    file = options.previous / "summary.json"
    require(file.is_file() and not file.is_symlink() and 0 < file.stat().st_size < 128 << 10
            and stage.sha(file) == options.previous_sha256)
    previous = json.loads(file.read_bytes(), object_pairs_hook=unique)
    require(previous["schema"] == SCHEMA and previous["mode"] == mode and previous["status"] == "PASS"
            and previous["release"] == "BLOCKED" and previous["inputs"] == report["inputs"]
            and previous["runner"] == report["runner"] and previous["daemon"] == report["daemon"])
    entries = previous["arms"]
    expected = [(seed, arm) for seed, names in schedule(mode) for arm in names]
    require([(a["seed"], a["arm"]) for a in entries] == expected)
    for index, entry in enumerate(entries, 1):
        raw = options.previous / f"arm-{index:02d}.json.gz"
        require(raw.is_file() and not raw.is_symlink() and stage.sha(raw) == entry["sha256"])
        with gzip.open(raw, "rb") as stream:
            blob = stream.read(3 << 20)
        require(len(blob) < 3 << 20)
        data = json.loads(blob, object_pairs_hook=unique)
        require(data["arm"] == entry["arm"] and data["seed"] == entry["seed"]
                and data["teardown"] == {"shape": "absent", "app": "absent"}
                and data["released"] and data["status"] == entry["status"] == "PASS")
        for key, final in (("before", False), ("after", True)):
            below = verify_shape(data[key], data["arm"], None, data["seed"], final)
            require(mode == "probe" or below)
        validate(data["arm"], data["workload"], mode == "control")
    report["previous_sha256"] = options.previous_sha256


def attempt(docker, options, work, inputs, report, arm, seed, identity):
    full = options.mode != "probe"
    number = len(report["arms"]) + 1
    row = {"status": "BLOCKED", "stage": "staging", "arm": arm, "seed": seed, "identity": identity}
    started = time.monotonic()
    try:
        folder = work / str(number)
        folder.mkdir(mode=0o700)
        raw = payload(arm, work, inputs)
        row.update(stage="starting", status="FAIL")
        exchange(docker, folder, arm, seed, full, raw, row)
    except Exception as error:  # static-gate: allow-silent-fallback retain only bounded guest stage and error type
        row["error"] = type(error).__name__
    finally:
        row["seconds"] = round(time.monotonic() - started, 3)
        pin = write(options.out / f"arm-{number:02d}.json.gz", row, compressed=True)
        summary = {k: row[k] for k in ("arm", "seed", "seconds", "status", "stage")}
        summary["sha256"] = pin
        if "after" in row:
            summary["loss_percent"] = row["after"].get("observed_loss_percent")
        if "workload" in row and full:
            observation = row["workload"]
            summary["p95_ms"] = observation.get("p95_ms")
            summary["successes"] = observation.get("primary", {}).get("successful_short_requests")
            summary["cpu_ns"] = observation.get("cpu", {}).get("total_ns")
        report["arms"].append(summary)
        print(json.dumps(summary, sort_keys=True), flush=True)
    return row["status"] == "PASS"


def execute(options, report):
    require(sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() != 0
            and not sys.flags.optimize and not os.environ.get("SSLKEYLOGFILE"))
    report["runner"] = stage.identity()
    with tempfile.TemporaryDirectory(dir=options.out) as tmp:
        root = Path(tmp)
        report["stage"] = "inputs"
        staged, report["inputs"] = _inputs(options, root)
        report["stage"] = "image"
        docker, report["daemon"] = containers.daemon(root)
        report["stage"] = "predecessor"
        _prior(options, report)
        report["stage"] = "trials"
        order = schedule(options.mode)
        report["plan_sha256"] = write(options.out / "plan.json", {
            "runner": report["runner"], "mode": options.mode, "order": order, "image": containers.IMAGE,
            "inputs": report["inputs"], "profiles": [profile(seed) for seed, _ in order]})
        for seed, arms in order:
            work = root / str(seed)
            work.mkdir(mode=0o700)
            identity = certificate(work)
            for arm in arms:
                require(stage.identity() == report["runner"])
                if not attempt(docker, options, work, staged, report, arm, seed, identity):
                    report.update(status="FAIL", stage="stopped")
                    return
        require(stage.identity() == report["runner"])
    report.update(status="PASS", stage="finished")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("probe", "control", "mixed"))
    for flag in ("root", "proof", "out", "previous"):
        parser.add_argument("--" + flag, type=Path, required=flag != "previous")
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--previous-sha256")
    options = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    report = {"schema": SCHEMA, "mode": options.mode, "stage": "preflight", "status": "BLOCKED",
              "release": "BLOCKED", "P02": "BLOCKED", "P03": "BLOCKED", "go_default": False,
              "scope": "diagnostic only, 0.5 percent per direction", "arms": []}
    stage.new_folder(options.out, stage.ROOT)
    try:
        execute(options, report)
    except (Exception, KeyboardInterrupt) as error:  # static-gate: allow-silent-fallback sanitized local failure receipt
        report["error"] = type(error).__name__
    pin = write(options.out / "summary.json", report)
    print(json.dumps({"status": report["status"], "stage": report["stage"], "sha256": pin}, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
