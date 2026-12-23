#!/usr/bin/env python3
"""Compare the direct and adapted ASGI paths on matched standalone HTTP fixtures."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import platform
import random
import shutil
import signal
import ssl
import statistics
import subprocess
import tempfile
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import benchmark_managed_transport as managed
import benchmark_transport as plain
import benchmark_transport_capacity as capacity
import httpx

SEED = 20261222
REQUIRED_BLOCKS = 20
LEVELS = (1, 4, 16)
PROFILES = ("plaintext", "https_tcp")
ARMS = ("direct", "adapted")
LABELS = ("throughput", "p99", "cpu")


def schedule(arms: tuple[str, str] = ARMS) -> list[dict]:
    return [
        {"id": index, "arms": arms if index % 2 else arms[::-1],
         "profiles": PROFILES if index % 4 in (1, 2) else PROFILES[::-1]}
        for index in range(1, 25)
    ]


def host_resources() -> dict:
    status = {"load_average": os.getloadavg()}
    if platform.system() == "Linux":
        with Path("/proc/stat").open() as report:
            _, *cpu = report.readline().split()
        status["cpu_ticks"] = dict(zip(("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"),
                                       map(int, cpu[:8]), strict=True))
    return status


def manifest(args: argparse.Namespace) -> dict:
    root = plain.ROOT
    harness_paths = [root / "scripts" / name for name in (
        "benchmark_asgi_waypoint.py", "benchmark_transport.py", "benchmark_transport_capacity.py",
        "benchmark_managed_transport.py", "transport_benchmark_app.py", "transport_benchmark_tls.py",
    )]
    source_paths = [root / "engine.py", *sorted((root / "app_engine").rglob("*.py"))]
    sources = hashlib.sha256()
    for path in source_paths:
        sources.update(os.fsencode(path.relative_to(root)))
        sources.update(b"\0")
        sources.update(hashlib.sha256(path.read_bytes()).digest())
    host = platform.processor()
    if platform.system() == "Darwin":
        host = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    comparison = "direct-repeatability" if args.control_only else "direct-vs-adapted"
    arms = ("direct", "repeat") if args.control_only else ARMS
    resolution = 1 / os.sysconf("SC_CLK_TCK") if platform.system() == "Linux" else 0.01
    return {
        "kind": "manifest", "schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {**plain.environment(), "processor": host, "engine_source_sha256": sources.hexdigest(),
                        "client_tls_provider": ssl.OPENSSL_VERSION, "counter_resolution_seconds": resolution,
                        "host_at_start": host_resources()},
        "fixture_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in harness_paths},
        "requests_per_cell_and_arm": args.requests, "planned_blocks": args.blocks,
        "required_blocks": REQUIRED_BLOCKS, "comparison": comparison, "schedule": schedule(arms), "concurrency": LEVELS,
        "workloads": list(plain.WORKLOADS), "connection_modes": ["warm", "cold"], "asset_bytes": 2**20,
        "environment_flag": "APP_ENGINE_ASGI_ADAPTER", "flag_values": {arm: str(int(arm == "adapted")) for arm in arms},
        "secured_profile": "TLS 1.3 with verified HTTP/1.1 ALPN on the matched nginx/Uvicorn fixture",
        "http2_profile": "unadvertised and unconfigured by the matched fixture",
        "managed_repetitions": args.managed_repetitions,
        "invalidations": "No automatic invalidation or replacement. Retain every attempted outcome.",
        "bootstrap": {"unit": "paired block", "resamples": 10_000, "seed": SEED, "interval": [0.025, 0.975]},
        "limits": {"throughput_lower": 0.95, "p99_upper": 1.10, "cpu_upper": 1.10,
                   "p95_min_samples": 200, "p99_min_samples": 1000, "p99_9_min_samples": 10_000},
    }


def interval(ratios: list[float]) -> dict:
    rng = random.Random(SEED)
    bootstrapped = sorted(statistics.median(rng.choices(ratios, k=len(ratios))) for _ in range(10_000))
    return {"median": statistics.median(ratios), "confidence_interval": [bootstrapped[249], bootstrapped[9749]]}


def metric_result(ratios: list[float], metric: str, complete_pairs: int) -> dict:
    # Do not claim a result from a subset with incomplete or below-precision observations.
    precision = len(ratios) == complete_pairs and len(ratios) >= REQUIRED_BLOCKS
    if not precision:
        return {"median": statistics.median(ratios) if ratios else None, "confidence_interval": None,
                "samples": len(ratios), "verdict": "BLOCKED"}
    result = interval(ratios)
    low, high = result["confidence_interval"]
    if metric == "throughput":
        verdict = "PASS" if low >= 0.95 else "FAIL" if high < 0.95 else "BLOCKED"
    else:
        verdict = "PASS" if high <= 1.10 else "FAIL" if low > 1.10 else "BLOCKED"
    return {**result, "samples": len(ratios), "verdict": verdict}


def merge_verdicts(verdicts) -> str:
    observed = set(verdicts)
    return "FAIL" if "FAIL" in observed else "PASS" if observed == {"PASS"} else "BLOCKED"


def normalize_trial(trial: dict) -> dict:
    summary = trial["summary"]
    for name, minimum in (("p95", 200), ("p99", 1000), ("p99_9", 10_000)):
        for field, count in (
            ("latency_ms", summary["successes"]), ("first_byte_ms", summary["successes"]),
            ("tcp_connect_ms", summary["successful_tcp_connects"]),
            ("tls_handshake_ms", summary["tls_full_handshakes"]),
        ):
            if count < minimum:
                summary[field][name] = None
    return trial


def collect_profile(root: Path, profile: str, arm: str, kind: str, args: argparse.Namespace) -> dict:
    report = {"host_before": host_resources()}
    try:
        capacity.run_profile(root, profile == "https_tcp", kind, args, report, asgi_adapter=(arm == "adapted"))
    except (httpx.HTTPError, RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        report["error"] = str(error) if isinstance(error, managed.BenchmarkError) else type(error).__name__
    report["host_after"] = host_resources()
    return report


def compact_trial(trial: dict) -> dict:
    # Store every raw observation once, in named columns rather than repeated JSON keys.
    row = normalize_trial(trial)
    samples = row.pop("samples")
    fields = tuple(samples[0]) if samples else ()
    row["sample_fields"] = fields
    row["sample_rows"] = [[sample[field] for field in fields] for sample in samples]
    return row


def compare_pair(direct: dict, adapted: dict, profile: str, all_cells: dict) -> None:
    def index(report):
        return {(row["workload"], row["level"], row["connection_mode"]): row for row in report.get("trials", [])}

    baseline, candidate = index(direct), index(adapted)
    for key in product(plain.WORKLOADS, LEVELS, ("warm", "cold")):
        cell = all_cells.setdefault((profile, *key), {"complete_pairs": 0, "errors": [], **{name: [] for name in LABELS}})
        if direct.get("error") or adapted.get("error"):
            cell["errors"].append("profile_execution_error")
        if direct.get("fixture_preflight") != adapted.get("fixture_preflight"):
            cell["errors"].append("fixture_mismatch")
        if key not in baseline or key not in candidate:
            continue
        first, second = baseline[key], candidate[key]
        cell["complete_pairs"] += 1
        if any(row["summary"]["errors"] or row["warmup_errors"] or not row["connection_mode_verified"]
               for row in (first, second)):
            cell["errors"].append("request_or_connection_verification_failed")
            continue
        a, b = first["summary"], second["summary"]
        cell["throughput"].append(b["successful_requests_per_second"] / a["successful_requests_per_second"])
        if a["successes"] >= 1000 and b["successes"] >= 1000 and a["latency_ms"]["p99"]:
            cell["p99"].append(b["latency_ms"]["p99"] / a["latency_ms"]["p99"])
        cpu_a = sum(first["cpu_seconds"].values())
        cpu_b = sum(second["cpu_seconds"].values())
        # Neither rounded ps seconds nor near-zero denominators qualify.
        system = platform.system()
        resolution = 1 / os.sysconf("SC_CLK_TCK") if system == "Linux" else 0.01
        if system in {"Darwin", "Linux"} and min(cpu_a, cpu_b) > resolution:
            cell["cpu"].append((cpu_b / b["successes"]) / (cpu_a / a["successes"]))


def verdicts(cells: dict, managed_outcomes: list) -> dict:
    summaries = []
    for (profile, workload, level, mode), cell in cells.items():
        metrics = {name: metric_result(cell[name], name, cell["complete_pairs"]) for name in LABELS}
        verdict = "FAIL" if cell["errors"] else merge_verdicts(metric["verdict"] for metric in metrics.values())
        summaries.append({"profile": profile, "workload": workload, "concurrency": level, "connection_mode": mode,
                          "pairs": cell["complete_pairs"], "metrics": metrics, "errors": cell["errors"], "verdict": verdict})
    managed_verdict = merge_verdicts(managed_outcomes)
    return {"kind": "summary", "managed_verdict": managed_verdict, "cells": summaries,
            "verdict": merge_verdicts([managed_verdict, *(cell["verdict"] for cell in summaries)])}


def run(args: argparse.Namespace) -> dict:
    cells = {}
    outcomes = []
    static_args = argparse.Namespace(levels=LEVELS, requests=args.requests, repetitions=1, payload_bytes=2**20)
    managed_args = argparse.Namespace(levels=LEVELS, repetitions=args.managed_repetitions, payload_bytes=2**20)
    with gzip.open(args.output, "xt", compresslevel=4) as output:
        def record(value: dict) -> None:
            output.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")
            output.flush()

        plan = manifest(args)
        record(plan)
        profiles = () if args.control_only else product(PROFILES, ARMS)
        for profile, arm in profiles:
            with tempfile.TemporaryDirectory(prefix="app-engine-asgi-managed-") as directory:
                report = collect_profile(Path(directory) / "fixture", profile, arm, "managed", managed_args)
            outcome = "FAIL" if report.get("error") else "PASS"
            record({"kind": "managed", "profile": profile, "arm": arm, "verdict": outcome, "report": report})
            outcomes.append(outcome)
            print(f"managed {profile} {arm}: {outcome}", flush=True)
        for block in plan["schedule"][:args.blocks]:
            for profile in block["profiles"]:
                records = {}
                for arm in block["arms"]:
                    with tempfile.TemporaryDirectory(prefix="app-engine-asgi-static-") as directory:
                        records[arm] = collect_profile(Path(directory) / "fixture", profile, arm, "static", static_args)
                compare_pair(records["direct"], records["repeat" if args.control_only else "adapted"], profile, cells)
                for report in records.values():
                    report["trials"] = [compact_trial(trial) for trial in report.get("trials", [])]
                record({"kind": "static_pair", "block": block["id"], "profile": profile, "arms": records})
                print(f"block {block['id']:02d} {profile} recorded", flush=True)
        summary = verdicts(cells, outcomes)
        summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        summary["host_at_end"] = host_resources()
        record(summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new gzip JSONL receipt path")
    parser.add_argument("--blocks", type=int, default=REQUIRED_BLOCKS)
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--managed-repetitions", type=int, default=3)
    parser.add_argument("--control-only", action="store_true", help="repeat both static arms in direct mode")
    args = parser.parse_args()
    if os.name != "posix" or not shutil.which("nginx"):
        parser.error("requires a POSIX host and installed nginx for the matched TLS profile")
    if not (1 <= args.blocks <= REQUIRED_BLOCKS and 16 <= args.requests <= 2000
            and 1 <= args.managed_repetitions <= 10):
        parser.error("use 1–20 blocks, 16–2000 requests per cell and 1–10 managed repetitions")
    result = run(args)
    print(f"{result['verdict']} for {len(result['cells'])} conventional cells; managed {result['managed_verdict']}")
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[result["verdict"]]


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, plain.terminate_benchmark)
    raise SystemExit(main())
