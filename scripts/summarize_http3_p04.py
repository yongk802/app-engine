#!/usr/bin/env python3
"""Replay managed P04 with the adopted fixed reader and a mandatory ss control."""
import argparse
import gzip
import json
import sys
from pathlib import Path

import http3_periodic_proof as proof
import http3_pressure_compiler as upgraded
import summarize_http3_periodic_proof as study
from http3_dispatch_analysis import require
from http3_periodic_proof import p

ROOT = Path(__file__).resolve().parents[1]
REVISION = "738de4f567f8e64eb0887b96cf10dc0181cbd292"
BUILD = "ef819d524b6e767ecee479f99b5b77b492633393d94bdb595e5076f0aee59a8e"
CREDIT_FIXTURE = "6026756236f7d32967c04abad9dcc23407f83c598556e89bbea61b45e876d629"
REFERENCE = ROOT/"benchmarks/results/2026-12-29-http3-periodic-proof.json"
REFERENCE_HASH = "3f0551286834c74123cb6b1e1fa05c7591fa4f4118cd4251dedd035b98049ac3"
COMMON_SCHEMA = "62d8469a1688d22ef9be9c1e45eacb456137120ae51e72b2145e7ef1d2d1dae6"
PERIODIC = {"all_windows", "calibration", "no_counterexample", "paired_counts", "time"}
FIXED = {"agreement", "calibrated", "isolated", "original", "periodic", "same_counts", "trace"}
MCP = {"closed", "delivery", "engine", "gateway", "limits", "overlap"}
GATEWAY = {"gateway_accepts", "gateway_profile"}
FRESH = ("a/optimized-smoke", "b/fixed-smoke", "b/fixed", "a/optimized")


def failed(checks, expected, prefix):
    require(checks.keys() == expected and all(type(v) is bool for v in checks.values()),
            f"missing or malformed {prefix} checks")
    return {f"{prefix}.{k}" for k, ok in checks.items() if not ok}


def eligible_series(measured):
    return (measured["covered"] and measured["valid"] and not measured["counterexamples"]
            and 300 <= measured["first_s"] <= 301 and 2099 <= measured["last_s"] < 2100
            and 0 < measured["max_gap_s"] <= 5 and len(measured["stable_active_per_bin"]) == 6
            and min(measured["stable_active_per_bin"]) > 0)


def control_intact(row, legacy):
    cadence = row["control_cadence"]
    counts = legacy["private_backlog_per_bin"]
    return (eligible_series(legacy) and min(counts) >= 0
            and 0 <= legacy["fully_paired_samples"] <= sum(counts) == row["legacy_diagnosis"]["witnesses"]
            and set(cadence) == {"sustained", "pressure-h2", "pressure-h3", "pressure-duplex", "pressure-aggregate"}
            and all(v["scans"] >= 3 and v["final_delay_ns"] > 0 and
                    v["minimum_delay_ns"] >= (487_000_000 if phase == "sustained" else 41_000_000)
                    for phase, v in cadence.items()))


def fixed_failures(row):
    data, extra = row["periodic"], row["proof"]
    errors = failed(data["checks"], PERIODIC, "periodic") | failed(extra["checks"], FIXED, "proof")
    if data["failed_checks"] or data["whole_run"]["counterexamples"]:
        errors.add("periodic.adverse")
    measured, counts = data["measurement"], extra["windows"]
    if not eligible_series(measured) or not proof.original(measured):
        errors.add("periodic.measurement")
    if (not proof.reconciled(counts, measured, data["independent"], True)
            or not proof.sufficient(counts["outside_exact"]) or not proof.sufficient(counts["isolated"])):
        errors.add("periodic.independence")
    match = extra["agreement"]
    if (not match["verified"] or match["different_snapshots"] or match["different_tables"]
            or min(match["measured_unique_revisions"], match["measured_unique_steps"]) <= 0):
        errors.add("periodic.agreement")
    return errors


def evaluate(row, *, archived=False):
    """Accept only an internal raw replay or the pinned, audited proof report."""
    result = {"release": "BLOCKED", "go_enabled_by_default": False, "reader": "fixed"}
    require(row["role"] in {"smoke", "sustained"}, "unexpected trial type")
    if row["role"] == "smoke":
        # Preserve the original (misleading) fixed label only in archived series output.
        return {**result, "reader": "fixed" if archived or "periodic" in row else None,
                "managed_p04": "PREFLIGHT_ONLY", "blocking": study.failures(row)}
    checks = row["checks"]
    require(study.sha_table(sorted(checks)) == COMMON_SCHEMA
            and all(type(v) is bool for v in checks.values())
            and sorted(k for k, ok in checks.items() if not ok) == sorted(row["failed_checks"]),
            "changed or incomplete common checks")
    run = row["workload"]
    require((run["warmup_s"], run["measure_s"], run["sample_s"]) == (300, 1800, 5),
            "managed P04 requires 300+1800 seconds")
    # Only absence of positive evidence from the legacy reader may be nonblocking.
    # Never mutate its original result, hide its failure, or waive its safety checks.
    legacy = row["joint"]["sustained"]["measurement"]
    require(proof.original(legacy) is checks["joint_measurement"], "inconsistent original verdict")
    errors = set(row["failed_checks"]) - {"joint_measurement"}
    if not control_intact(row, legacy):
        errors.add("ss.integrity")
    if "mcp" in row or "gateway_queue" in row:
        require("mcp" in row and "gateway_queue" in row, "incomplete gateway evidence")
        errors.update(failed(row["mcp"]["checks"], MCP, "mcp"))
        errors.update(failed(row["gateway_queue"]["checks"], GATEWAY, "gateway"))
    result.update(ss_control=p.verdict(checks["joint_measurement"]), common=p.verdict(not errors))
    require(("periodic" in row) == ("proof" in row), "incomplete fixed evidence")
    if "periodic" not in row:
        return {**result, "reader": None, "managed_p04": "CONTROL_ONLY", "blocking": sorted(errors)}
    errors.update(fixed_failures(row))
    if "pressure_build_sha256" in row and not errors:
        return {**result, "managed_p04": "REQUIRES_CONTROL", "blocking": []}
    return {**result, "managed_p04": p.verdict(not errors), "blocking": sorted(errors)}


def adoption(path=REFERENCE):
    """Apply the approved selection to the immutable report without rewriting history."""
    require(p.joint.digest(path) == REFERENCE_HASH, "unverified prior report digest")
    old = p.read(path)
    require(old["order"] == list(study.ORDER) and all(old["matched"].values()), "prior cohort differs")
    rows = {k: evaluate(old["trials"][k], archived=True) for k in old["order"]}
    full = [rows[k] for k in study.LONG]
    return {
        "source_sha256": REFERENCE_HASH, "archived_original": old["original_periodic"],
        "trials": rows, "managed_p04": p.verdict(all(t["common"] == "PASS" for t in full)
            and all(rows[k]["managed_p04"] == "PASS" for k in study.LONG if study.profile(k)[0])),
        "release": "BLOCKED", "go_enabled_by_default": False,
    }


def build_revision(path, trusted):
    receipt = path/"queue-build.json"
    if trusted is None:
        require(p.joint.digest(receipt) == BUILD, "unknown build, supply an independent preflight build receipt")
        return REVISION
    # Explicit independent pin for future clean lab builds, never a self-supplied trial file.
    require(not trusted.samefile(receipt) and p.joint.digest(trusted) == p.joint.digest(receipt),
            "build receipt is not independent or changed")
    expected = p.read(trusted)
    require(set(expected) == {"edge", "resource-client"}, "wrong lab executables")
    revision = expected["edge"]["vcs.revision"]
    require(revision == expected["resource-client"]["vcs.revision"], "mixed build revisions")
    if revision == upgraded.REVISION:
        require(p.joint.digest(trusted) == upgraded.RECEIPT_SHA256, "unregistered pressure build")
    return revision


def comparison_reference(prior, revision):
    """Derive the expected environment without changing the stored 1.27.2 comparison."""
    if revision != upgraded.REVISION:
        return prior
    environment = prior["environment"]
    declared = dict(environment["declared_vm"], LAB_GO_VERSION=upgraded.COMPILER)
    return dict(prior, environment=dict(environment, declared_vm=declared))


def check_helpers(run):
    require(study.sha_table(run["credit_fixture_sha256"]) == CREDIT_FIXTURE, "unexpected credit fixture")


def comparison_arm(name, row, revision=REVISION):
    fixed, full = study.profile(name)
    return (("periodic" in row) == fixed and row["role"] == ("sustained" if full else "smoke")
            and "mcp" not in row and "gateway_queue" not in row
            and set(row["build"]) == {"edge", "resource-client"}
            and all(v["vcs.revision"] == revision for v in row["build"].values())
            and (revision != upgraded.REVISION or row.get("pressure_build_sha256") == upgraded.RECEIPT_SHA256))


class _Capture:
    """Give frozen, folder-based scorers the name implied by the run receipt."""

    def __init__(self, path, fixed, full):
        self._path = path
        self.name = ("fixed" if fixed else "optimized") + ("" if full else "-smoke")

    def __truediv__(self, other):
        return self._path / other

    def __getattr__(self, key):
        return getattr(self._path, key)


def mcp_evidence(path, run):
    """Select the workload from the signed-off configuration, independent of the folder name."""
    gateway = study.gateway
    profile = run["mcp_queue_profile"]
    require(not profile["observed"], "synchronous MCP callback studies need separate scoring")
    label = "padded" if profile["padded"] else "ordinary"
    n = len(run["mcp_discovery"]["rows"])+7
    provider = gateway.mcp.provider_windows(run, p.buffers.load_prefixed(path, "engine-provider"))
    with gzip.open(path/p.survey.FILE) as stream:
        sockets = gateway.mcp.socket_windows(run, map(json.loads, stream))
    checks = {"gateway_profile": gateway.audit.profile_ok(profile, label, pilot=False),
              "gateway_accepts": run["tcp_nodelay"]["engine"]["mcp_server"] == [n, n]}
    return {"mcp": gateway.mcp.evidence(run, provider, sockets),
            "gateway_queue": {"profile": profile, "shapes": gateway.shapes(run), "checks": checks}}


def replay(path, trusted=None):
    """Recompute the checks from a private or scrubbed standalone guest."""
    require(study.locked_inputs() == study.FROZEN, "original gate or observer source changed")
    run = p.read(path/"run.json")
    require("upload_diagnostic" not in run, "upload diagnostics cannot qualify P04")
    fixed = "queue_survey" in run
    files = list(path.iterdir())
    require(not path.is_symlink() and all(f.is_file() and not f.is_symlink() for f in files)
            and len(files) == 44+int(fixed), "incomplete or unexpected guest evidence")
    prior = study.reference(REFERENCE)
    full = run["workload"] == prior["workload"]
    short = {**prior["workload"], "warmup_s": 2, "measure_s": 20, "sample_s": 0.5}
    require(full or run["workload"] == short, "unexpected workload or timing")
    check_helpers(run)
    require(p.receipt.verified(run, prior["certificate"])
            and p.joint.digest(path/"isolation.json") == study.ISOLATION, "unmatched lab identity or isolation")
    mcp = "mcp_discovery" in run
    require(mcp == ("mcp_queue_profile" in run) and (not mcp or fixed), "inconsistent MCP evidence")
    revision = build_revision(path, trusted)
    if revision == upgraded.REVISION:
        require(upgraded.matches(run, p.read(path/"queue-build.json")), "wrong compiler or binaries")
    capture = _Capture(path, fixed, full)
    result = p.replay(capture, revision=revision, with_mcp=mcp)
    result["control_cadence"] = proof.control(path, run)
    if fixed:
        result["proof"] = proof.compare_fixed(capture, run, result["periodic"])
    if mcp:
        result.update(mcp_evidence(path, run))
    require(result["raw_file_sha256"].keys() == {f.name for f in files}, "unverified guest file")
    ref = dict(comparison_reference(prior, revision), certificate=p.receipt.identity(prior["certificate"]))
    require(all(p.comparable({path.name: result}, ref, is_full=lambda _: full).values()),
            "incompatible baseline inputs")
    if revision == upgraded.REVISION:
        result["pressure_build_sha256"] = upgraded.RECEIPT_SHA256
    return result


def series(root, trusted=None):
    if trusted is not None:
        require(p.joint.digest(trusted) == upgraded.RECEIPT_SHA256, "unregistered pressure series")
    require(study.gateway.folders(root) == {"a", "b"}, "expected both reader profiles")
    names = {arm+"/"+key for arm in ("a", "b") for key in study.gateway.folders(root/arm)}
    require(names == set(FRESH), "incomplete or unexpected reader pair")
    trials = {k: replay(root/k, trusted) for k in FRESH}
    results = {k: evaluate(row, archived=trusted is None) for k, row in trials.items()}
    revision = REVISION if trusted is None else upgraded.REVISION
    prior = comparison_reference(study.reference(REFERENCE), revision)
    ref = dict(prior, certificate=p.receipt.identity(prior["certificate"]))
    matched = p.comparable(trials, ref, is_full=lambda k: study.profile(k)[1])
    matched["profiles"] = all(comparison_arm(k, t, revision) for k, t in trials.items())
    expected = "PASS" if trusted is None else "REQUIRES_CONTROL"
    ready = (all(matched.values()) and not any(v["blocking"] for v in results.values())
             and results["b/fixed"]["managed_p04"] == expected
             and results["a/optimized"]["managed_p04"] == "CONTROL_ONLY")
    return {"managed_p04": p.verdict(ready), "release": "BLOCKED", "go_enabled_by_default": False,
            "acceptance_sha256": study.GATES, "scoring_inputs_sha256": study.FROZEN,
            "order": FRESH, "matched": matched, "trials": trials, "decisions": results,
            **({"historical_adoption": adoption()} if trusted is None else
               {"pressure_build_sha256": upgraded.RECEIPT_SHA256})}


def command_passed(decision):
    return decision["managed_p04"] == "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--guest", type=Path, help="fresh fixed or optimized guest directory")
    mode.add_argument("--series", type=Path, help="reproduce the fresh qualification and ss control study")
    mode.add_argument("--prior-proof", action="store_true", help="score the pinned earlier evidence")
    parser.add_argument("--trusted-build", type=Path, help="separately recorded build receipt for a new guest")
    args = parser.parse_args()
    if args.trusted_build and args.prior_proof:
        parser.error("--trusted-build requires --guest or --series")
    if args.guest:
        trial = replay(args.guest, args.trusted_build)
        result = {**evaluate(trial), "evidence": trial}
    else:
        result = series(args.series, args.trusted_build) if args.series else adoption()
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0 if command_passed(result) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyError, TypeError, IndexError, ValueError, OSError, EOFError, ArithmeticError) as error:
        print(f"Managed P04 blocked by malformed or unverified evidence ({type(error).__name__})", file=sys.stderr)
        raise SystemExit(2) from None
