#!/usr/bin/env python3
"""Check the P04 fixed reader, its unchanged control and every retained attempt."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path

import http3_periodic_proof as proof
import summarize_http3_mcp_queues as gateway
from http3_dispatch_analysis import require
from http3_periodic_proof import p

ROOT = Path(__file__).resolve().parents[1]
REVISION = "c083d3a9188dcbe2259b74eac29bfee816ea240a"
GATES = "88305bdd44bf1203f89db013ebbea48ad2b1645f54d59d647cca3f9c92c9cf6e"
BUILD = "f3ddb387a4c00208f8be487ad0b18a246d08004bf8e145a0031fe9d750293f2c"
ISOLATION = "8fa9e027f77b7abcfe40a303a46936fe954df205cc57c2a2ba3317ac45c6c3b2"
FROZEN = "7c1cb57636f5b3fc9901d162b97c2e33010de872ad1fa193e0f8d752a3b6d53d"
ARCHIVE = "40e26041720b9c3b9af64563929f9ebd58a2ccfd2db46ecf216403f01252f76b"
SOURCES = (
    "docs/transport/acceptance-gates.v1.json",
    "scripts/summarize_http3_dispatch.py",
    "scripts/summarize_http3_joint_memory.py",
    "scripts/http3_joint_accounting.py",
    "scripts/http3_queue_accounting.py",
    "scripts/http3_periodic_analysis.py",
    "scripts/http3_queue_survey_analysis.py",
    "scripts/summarize_http3_periodic.py",
    "scripts/summarize_http3_queue_survey.py",
    "scripts/summarize_http3_queue_changes.py",
    "scripts/summarize_http3_private_tcp.py",
    "scripts/summarize_http3_mcp_load.py",
    "scripts/http3_mcp_queue_analysis.py",
    "scripts/http3_periodic_cadence.py",
    "scripts/http3-buffer-lab/isolated/live_queues.py",
    "scripts/http3-buffer-lab/joint_probe.py",
    "scripts/http3-buffer-lab/isolated/queue_survey.py",
    "scripts/http3-buffer-lab/queue_changes.py",
    "scripts/http3-buffer-lab/isolated/queue_kernel.py",
    "scripts/http3_dispatch_analysis.py",
    "scripts/http3_periodic_receipt.py",
    "scripts/http3_dispatch_scheduling.py",
    "scripts/http3_private_backhaul.py",
    "scripts/http3_socket_memory.py",
    "scripts/summarize_http3_mcp_queues.py",
)
SHORT = ("a1/optimized-smoke", "b1/fixed-smoke", "c/fixed-smoke", "c/fixed-smoke-2", "d/fixed-smoke")
LONG = ("a1/optimized", "b1/fixed", "b2/fixed", "a2/optimized", "c/fixed", "d/fixed")
ORDER = SHORT + LONG
PAIRS = (("a1/optimized", "b1/fixed"), ("a2/optimized", "b2/fixed"))


def profile(name):
    family, full = p.profile_for(Path(name).name)
    return family == "fixed", full


def failures(row):
    missed = list(row["failed_checks"])
    for key in ("mcp", "gateway_queue", "proof"):
        if key in row:
            missed.extend(key+"."+k for k, ok in row[key]["checks"].items() if not ok)
    if "periodic" in row:
        missed.extend("periodic."+k for k in row["periodic"]["failed_checks"])
    return sorted(missed)


def verdicts(trials, matched):
    require(tuple(trials) == ORDER, "missing or reordered attempt")
    same = bool(matched) and all(matched.values())
    failed = {k: failures(v) for k, v in trials.items()}
    full = [trials[k] for k in LONG]
    fixed = [trials[k] for k in LONG if profile(k)[0]]
    old = all(t["checks"]["joint_measurement"] for t in full)
    original = all(t["proof"]["checks"]["original"] for t in fixed)
    independent = all(all(t["proof"]["checks"].values()) and not t["periodic"]["failed_checks"]
                      for t in fixed)
    common = all(not (set(t["failed_checks"]) - {"joint_measurement"})
                 and all(ok for k, ok in t["checks"].items() if k != "joint_measurement")
                 for t in full)
    for name in LONG:
        if name[0] in "cd":
            common &= all(all(trials[name][k]["checks"].values()) for k in ("mcp", "gateway_queue"))
    return {
        "failed_checks_by_guest": failed,
        "all_preflight_attempts": p.verdict(same and all(not failed[k] for k in SHORT)),
        "original_periodic": p.verdict(same and old),
        "fixed_original_criteria": p.verdict(same and original),
        "fixed_independent": p.verdict(same and original and independent),
        "sustained_common": p.verdict(same and common),
        "fixed_with_workload": p.verdict(same and original and independent and common),
        "release": "BLOCKED", "go_enabled_by_default": False,
    }


def sha_table(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()


def locked_inputs():
    return sha_table({name: p.joint.digest(ROOT/name) for name in SOURCES})


def reference(root):
    path = root.parent/p.study.PRIOR
    require(p.joint.digest(path) == p.study.SHA256, "changed dedicated guest reference")
    return p.read(path)["trials"]["on-1"]


def check_order(root):
    arms = gateway.folders(root)
    actual = {arm+"/"+leaf for arm in arms for leaf in gateway.folders(root/arm)}
    require(arms == {Path(k).parent.name for k in ORDER} and actual == set(ORDER), "missing or extra attempt")


def mcp_checks(path, run):
    provider = gateway.mcp.provider_windows(run, p.buffers.load_prefixed(path, "engine-provider"))
    with gzip.open(path/p.survey.FILE) as stream:
        sockets = gateway.mcp.socket_windows(run, map(json.loads, stream))
    arm = {"c": "ordinary", "d": "padded"}[path.parent.name]
    accepts = len(run["mcp_discovery"]["rows"]) + 7
    cfg = run["mcp_queue_profile"]
    checks = {
        "gateway_profile": gateway.audit.profile_ok(cfg, arm, pilot=False),
        "gateway_accepts": run["tcp_nodelay"]["engine"]["mcp_server"] == [accepts, accepts],
    }
    return {"mcp": gateway.mcp.evidence(run, provider, sockets),
            "gateway_queue": {"profile": cfg, "shapes": gateway.shapes(run), "checks": checks}}


def trial(path, prior):
    fixed, full = profile(path.name)
    mcp = path.parent.name in ("c", "d")
    files = list(path.iterdir())
    require(all(f.is_file() and not f.is_symlink() for f in files)
            and len(files) == 44+int(fixed), "unexpected trial files")
    require(p.joint.digest(path/"queue-build.json") == BUILD
            and p.joint.digest(path/"isolation.json") == ISOLATION, "unexpected measurement binaries or isolation")
    run = p.read(path/"run.json")
    require("source_run_sha256" in run and p.receipt.verified(run, prior["certificate"]),
            "unverified redacted receipt")
    require(("mcp_queue_profile" in run) is mcp, "unexpected MCP queue configuration")
    result = p.replay(path, revision=REVISION, with_mcp=mcp)
    result["control_cadence"] = proof.control(path, run)
    require(result["raw_file_sha256"].keys() == {f.name for f in files}, "unverified evidence file")
    if full:
        old = result["joint"]["sustained"]["measurement"]
        require(proof.original(old) is result["checks"]["joint_measurement"]
                and result["legacy_diagnosis"]["witnesses"] == sum(old["private_backlog_per_bin"]),
                "legacy eligibility differs from original")
    if fixed:
        result["proof"] = proof.compare_fixed(path, run, result["periodic"])
    if mcp:
        result.update(mcp_checks(path, run))
    return result


def comparison(control, instrumented):
    old, both = control["cost"]["overall"], instrumented["cost"]["overall"]
    return {
        "latency": p.study.prior.contrast(control, instrumented),
        "resources": p.study.resources(control, instrumented),
        "cost_delta": {k: round(both[k] - old[k], 6) for k in ("guest_cpu_cores", "server_cpu_cores")},
    }


def replay(root):
    check_order(root)
    require(locked_inputs() == FROZEN and p.joint.digest(ROOT/SOURCES[0]) == GATES,
            "changed scoring code or acceptance criteria")
    prior = reference(root)
    trials = {name: trial(root/name, prior) for name in ORDER}
    require(sha_table({k: v["raw_file_sha256"] for k, v in trials.items()}) == ARCHIVE,
            "export differs from the recorded archive")
    identity = dict(prior, certificate=p.receipt.identity(prior["certificate"]))
    matched = p.comparable(trials, identity, is_full=lambda name: name in LONG)
    pairs = {a+" vs "+b: comparison(trials[a], trials[b]) for a, b in PAIRS} if all(matched.values()) else {}
    return {
        "measured_revision": REVISION, "acceptance_sha256": GATES, "reference_sha256": p.study.SHA256,
        "archive_sha256": ARCHIVE, "scoring_inputs_sha256": FROZEN,
        "order": ORDER, "trials": trials, "matched": matched,
        "managed_cost_with_both_readers": pairs, **verdicts(trials, matched),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    result = replay(parser.parse_args().root)
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    # Never turn failures from either reader or an earlier attempt into a green run.
    return int(not all(result["matched"].values()) or any(result["failed_checks_by_guest"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
