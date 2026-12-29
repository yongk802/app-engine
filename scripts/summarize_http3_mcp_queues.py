#!/usr/bin/env python3
"""Retain the failed pilot, matched MCP queue trials and both managed periodic gates."""
import argparse
import gzip
import json
from itertools import pairwise
from pathlib import Path

import http3_mcp_queue_analysis as audit
import http3_periodic_cadence as cadence
import summarize_http3_mcp_load as mcp
from http3_dispatch_analysis import require, stats
from summarize_http3_mcp_load import buffers, joint, periodic, read, receipt, study, verdict

PILOT = "3bf327c4221b8ba2d12fae150680652f8e8e6ef4"
REVISION = "c083d3a9188dcbe2259b74eac29bfee816ea240a"
PILOTS = ["pilot/" + arm + "/fixed-smoke" for arm in audit.ARMS[:-1]]
SOURCE = Path(__file__).resolve().parent
BUILD = SOURCE.parent/"benchmarks/results/2026-12-29-http3-mcp-queues-inputs.json"
BUILD_SHA = "fca44b58fab9856c19ec2b57e92994cd17b69f82a5a1982bdee86411c024bbd7"


def verify_build(path, folder):
    require(joint.digest(path) == BUILD_SHA, "changed module build receipt")
    inputs = read(path)
    expected = inputs["source_sha256"]
    require(inputs["module_sha256"] == audit.MODULE_SHA256
            and all(joint.digest(folder/k) == v for k, v in expected.items()), "changed nginx module source")
    return BUILD_SHA


def folders(path):
    children = list(path.iterdir())
    require(all(c.is_dir() and not c.is_symlink() for c in children), "unexpected trial object")
    return {c.name for c in children}


def order(root, *, smoke_only=False):
    require(folders(root) == {"pilot", *audit.ARMS}, "missing study arm")
    require(folders(root/"pilot") == set(audit.ARMS[:-1]), "missing pilot")
    for arm in audit.ARMS[:-1]:
        require(folders(root/"pilot"/arm) == {"fixed-smoke"}, "unexpected pilot series")
    result = PILOTS.copy()
    labels = {k: folders(root/k) for k in audit.ARMS}
    for name in ("fixed-smoke", "fixed"):
        for arm in audit.ARMS:
            available = labels[arm]
            if smoke_only and name == "fixed":
                require(available <= {"fixed", "fixed-2"}
                        and ("fixed-2" not in available or "fixed" in available), "unexpected sustained attempt")
                continue
            require(name in available, "missing trial")
            result.append(arm+"/"+name)
            available.remove(name)
            if name+"-2" in available:
                result.append(arm+"/"+name+"-2")
                available.remove(name+"-2")
    require(smoke_only or not any(labels.values()), "unexpected extra trial")
    return result


def observations(path, role, *, pilot):
    source = buffers.observation_path(path/f"mcp-{role}.jsonl")
    open_file = gzip.open if source.suffix == ".gz" else open
    limit, width = (65536, 1024) if role == "nginx" else (96000, 640)
    records = []
    with open_file(source, "rb") as stream:
        while line := stream.readline(width+1):
            require(len(line) <= width and line.endswith(b"\n") and len(records) <= limit, "trace overflow")
            records.append(json.loads(line))
    return audit.unseal(records, gateway=role == "nginx", pilot=pilot), records[-1]


def shapes(run):
    warm, _ = mcp.periods(run)
    calls = run["mcp_discovery"]["rows"][warm:]
    padded = run["mcp_queue_profile"]["padded"]
    data = {}
    for shape in ("ordinary", "large"):
        rows = [r for r in calls if (audit.request_size(r[0], padded) > 8192) == (shape == "large")]
        if rows:
            good = [r for r in rows if r[4] == "ok"]
            data[shape] = {"scheduled": len(rows), "success": len(good),
                           "duration_ms": stats(r[3]-r[2] for r in good),
                           "versions": [sum(r[1] == i for r in good) for i in range(3)]}
    return data


def queues(path, run, *, pilot, full):
    arm = path.parent.name
    cfg = run["mcp_queue_profile"]
    calls = run["mcp_discovery"]["rows"]
    accept = len(calls)+7
    observed = arm in audit.OBSERVED
    checks = {
        "gateway_profile": audit.profile_ok(cfg, arm, pilot=pilot),
        "gateway_accepts": run["tcp_nodelay"]["engine"]["mcp_server"] == [accept, accept],
    }
    report = {"profile": cfg, "shapes": shapes(run), "checks": checks}
    if not observed:
        return report
    front, front_end = observations(path, "nginx", pilot=pilot)
    private, private_end = observations(path, "engine", pilot=pilot)
    g = audit.gateway_report(run, front)
    e = audit.engine_report(run, private)
    report.update(nginx=g, engine=e, seals={"nginx": front_end, "engine": private_end})
    checks.update(
        nginx_exchanges=g["exchanges_ok"] and g["eligible_calls"] == run["workload"]["measure_s"],
        nginx_handoffs=g["plaintext_transfers"].get("disagree", 0) == 0,
        nginx_stability=g["counter_disagreements"] == 0,
        nginx_limits=g["over_limit"] == 0,
        engine_records=e["transitions_ok"] and private_end[2:] == [0, 0],
        engine_match=e["exact_agreement"],
        engine_call_coverage=e["call_coverage"],
        engine_limits=e["all_events"]["over_limit"] == 0,
    )
    if arm in audit.PADDED and full:
        checks["nginx_overlap"] = (len(g["overlaps"]) == 6 and min(g["overlaps"]) > 0)
    return report


def check_run(path, *, revision, reference):
    pilot = revision == PILOT
    profile, full = periodic.profile_for(path.name)
    require(profile == "fixed" and revision in (REVISION, PILOT) and not (pilot and full), "unexpected profile")
    run = read(path/"run.json")
    require("source_run_sha256" in run and receipt.verified(run, reference["certificate"]),
            "invalid redacted receipt")
    result = periodic.replay(path, revision=revision, with_mcp=True)
    provider = mcp.provider_windows(run, buffers.load_prefixed(path, "engine-provider"))
    with gzip.open(path/periodic.survey.FILE, "rt") as stream:
        sockets = mcp.socket_windows(run, map(json.loads, stream))
    result["mcp"] = mcp.evidence(run, provider, sockets)
    result["gateway_queue"] = queues(path, run, pilot=pilot, full=full)
    if full:
        analysis = result["cadence"] = cadence.analyze(path)
        require(analysis["legacy"]["joint_measurement"] is result["checks"]["joint_measurement"]
                and analysis["legacy"]["diagnosis"] == result["legacy_diagnosis"]
                and all(analysis["fixed"][k] == result["periodic"]["paired_widths"][k]
                        for k in ("witnesses", "paired", "wide", "paired_wide")), "cadence recount differs")
    return result


def failures(row):
    missed = [*row["failed_checks"], *row["periodic"]["failed_checks"]]
    missed.extend("mcp_"+name for name, ok in row["mcp"]["checks"].items() if not ok)
    missed.extend(name for name, ok in row["gateway_queue"]["checks"].items() if not ok)
    return sorted(missed)


def verdicts(failed, matches, *, smoke_only):
    current = {k: v for k, v in failed.items() if not k.startswith("pilot/")}
    same = bool(matches and current) and all(matches.values())
    return {
        "failed_checks_by_guest": failed,
        "pilot": verdict(not any(v for k, v in failed.items() if k.startswith("pilot/"))),
        "original_periodic": "UNMEASURED" if smoke_only else verdict(
            same and all("joint_measurement" not in v for v in current.values())),
        "experiment": verdict(same and not any(current.values())),
        "release": "BLOCKED", "go_enabled_by_default": False,
    }


def comparison(root, *, smoke_only=False):
    build = verify_build(BUILD, SOURCE/"http3-buffer-lab/isolated/nginx")
    source = root.parent/study.PRIOR
    require(joint.digest(source) == study.SHA256, "different managed baseline")
    prior = read(source)["trials"]["on-1"]
    ref = {**prior, "certificate": receipt.identity(prior["certificate"])}
    names = order(root, smoke_only=smoke_only)
    trials = {k: check_run(root/k, reference=prior, revision=PILOT if k in PILOTS else REVISION) for k in names}
    current = {k: v for k, v in trials.items() if k not in PILOTS}
    full = {k: v for k, v in current.items() if v["role"] == "sustained"}
    matched = periodic.comparable(current, ref, is_full=lambda k: k in full)
    matched["pilot_inputs"] = all(periodic.comparable(
        {k: trials[k] for k in PILOTS}, ref, is_full=lambda k: False).values())
    matched["ordered"] = all(a["interval"]["end_ns"] < b["interval"]["start_ns"]
                             for a, b in pairwise(trials.values()))
    report = {
        "measured_revision": REVISION, "pilot_revision": PILOT, "reference_sha256": study.SHA256,
        "module_inputs_sha256": build,
        "preflight_only": smoke_only, "order": names, "trials": trials, "matched": matched,
        **verdicts({k: failures(v) for k, v in trials.items()}, matched, smoke_only=smoke_only),
    }
    if not smoke_only:
        report["fixed_periodic"] = verdict(all(matched.values()) and all(
            not v["periodic"]["failed_checks"] for v in full.values()))
        report["sustained_gateway"] = verdict(all(matched.values()) and all(
            all(v["gateway_queue"]["checks"].values()) and all(v["mcp"]["checks"].values())
            for v in full.values()))
        if all(matched.values()):
            report["first_pair_cost"] = {}
            for name, observed in (("ordinary", "observed"), ("padded", "padded-observed")):
                control, arm = full[name+"/fixed"], full[observed+"/fixed"]
                report["first_pair_cost"][name] = {
                    "latency": study.prior.contrast(control, arm), "resources": study.resources(control, arm),
                }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--smoke-only", action="store_true", help="replay only the pilot and four short profiles")
    options = parser.parse_args()
    report = comparison(options.root, smoke_only=options.smoke_only)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    raise SystemExit(0 if report["experiment"] == report["pilot"] == "PASS" else 1)
