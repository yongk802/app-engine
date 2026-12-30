#!/usr/bin/env python3
"""Run only the pinned provider and synthetic loopback policy checks, entirely offline."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
from pathlib import Path

EDGE = Path(__file__).resolve().parent / "http3-edge"
APP = "app-engine-http3-edge"
PROVIDER = "github.com/quic-go/quic-go"
IDLE = "TestHybridPolicyIdleReclaimsConnection"
SCOPE = "TestHybridPolicyScopeAcrossMigrationAndReconnect"
# Exact top-level names and the expected number of subtests in this pinned version.
CHECKS = {
    PROVIDER: {
        "TestServerRetry": 0, "TestServerTokenValidation": 6, "TestConnectionIdleTimeoutDuringHandshake": 0,
        "TestConnectionHandshakeIdleTimeout": 0, "TestConnectionIdleTimeout": 2, "TestConnectionPathValidation": 9,
        "TestStreamsMapStreamLimits": 2, "TestStreamsMapStreamCreditRelease": 2,
        "TestConnectionFlowControlWindowUpdate": 0, "TestStreamWindowUpdate": 0,
    },
    PROVIDER + "/internal/ackhandler": {"TestSentPacketHandlerAmplificationLimitServer": 2},
    PROVIDER + "/internal/handshake": {"TestSessionResumptionDisabled": 0},
    APP: {
        SCOPE: 0, IDLE: 0, "TestBridgeOwnsTransportMetadataAndAltSvc": 0,
        "TestPolicyTLSSettingsOnBothHops": 0,
        "TestEdgeReadinessRequiresMutualTLS": 0, "TestEdgeReadinessRequiresTrustedClientCertificate": 0,
        "TestEdgeReadinessRequiresApplicationAcceptance": 0, "TestEdgeReadinessRejectsClassicalOnlyBackhaul": 0,
        "TestBridgeRefusesAtAdmissionLimitAndRecovers": 0,
    },
    APP + "/cmd/policy-client": {"TestOnlyPreRetryInitialAndPeerLimitsCount": 0},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def go(*args):
    env = dict(os.environ, GOMAXPROCS="1", CGO_ENABLED="0", GOWORK="off", GOPROXY="off", GONOPROXY="none",
               GOTOOLCHAIN="local", GOFLAGS="")
    output = subprocess.run(["go", *args], env=env, cwd=EDGE, capture_output=True, check=True, timeout=110)
    require(len(output.stdout) <= 1 << 20, "excessive Go test output")
    return output.stdout.decode("utf-8")


def observations(rows, test):
    lines = [row.get("Output", "") for row in rows if row.get("Package") == APP and row.get("Test") == test]
    prefix = "app-engine edge resources "
    reports = [json.loads(line[len(prefix):]) for line in lines if line.startswith(prefix)]
    require(len(reports) == 1, "missing or duplicate cleanup report")
    report = reports[0]
    for key in ("connections", "exchanges"):
        require(report[key]["active"] == report[key]["refused"] == 0 and report[key]["peak"] > 0,
                "incomplete exchange or connection cleanup")
    require(report["response_buffers_allocated"] == report["response_buffers_idle"] > 0,
            "response buffer still in use")
    result = {"active_connections": 0, "active_exchanges": 0, "busy_response_buffers": 0}
    if test == SCOPE:
        keys = ("tickets", "requests", "denials", "effects")
        found = re.findall(r"scope: tickets=(\d+) requests=(\d+) denials=(\d+) effects=(\d+)\n", "".join(lines))
        require(found == [("0", "8", "3", "1")], "unexpected scope counters")
        return {**result, **dict(zip(keys, map(int, found[0])))}
    found = re.findall(r"idle: remote=h3_no_error elapsed_ms=(\d+) reconnect=200\n", "".join(lines))
    require(len(found) == 1 and 29000 <= int(found[0]) <= 35000, "missing remote idle timer evidence")
    return {**result, "remote": "h3_no_error", "elapsed_ms": int(found[0]), "reconnect": 200}


def early_data(module, version):
    # Upstream's unmodified simulated-network test and its own helpers. No
    # unrelated HTTP tests or additions to the App Engine module graph.
    source = Path(module["Dir"]) / "integrationtests/self"
    name = "Test0RTTRejectedWhenDisabled"
    data = go("-C", str(source), "test", "-json", "-mod=readonly", "-p=1", "-parallel=1", "-count=1",
              "-timeout=20s", "-run", f"^{name}$", "self_test.go", "simnet_helper_test.go",
              "resumption_test.go", "zero_rtt_test.go", "-args", "-version", str(version))
    rows = [json.loads(line) for line in data.splitlines()]
    require([row.get("Test") for row in rows if row["Action"] in {"pass", "fail", "skip"}] == [name, None]
            and all(row["Action"] not in {"skip", "fail", "build-fail"} for row in rows),
            "missing provider early-data rejection")
    trace = "".join(row.get("Output", "") for row in rows if row.get("Test") == name)
    packets = re.findall(r"Sent (\d+) 0-RTT packets\.", trace)
    require(len(packets) == 1 and int(packets[0]) > 0, "provider fixture sent no early data")
    return {"passed": name, "sent_packets": int(packets[0]), "processed_packets": 0}


def summarize(rows):
    passed = set()
    for row in rows:
        action = row["Action"]
        require(action not in {"fail", "skip", "build-fail"}, "failed or skipped policy check")
        if action == "pass":
            key = (row["Package"], row.get("Test", ""))
            require(key not in passed, "duplicate test result")
            passed.add(key)
    top = {(package, name) for package, tests in CHECKS.items() for name in ("", *tests)}
    require({(package, name.partition("/")[0]) for package, name in passed} == top and top <= passed,
            "missing or unexpected policy tests")
    for package, tests in CHECKS.items():
        for name, count in tests.items():
            actual = sum(pkg == package and test.startswith(name + "/") for pkg, test in passed)
            require(actual == count, "provider subtest set changed")
    return {"passed_tests_and_subtest_counts": CHECKS, "scope": observations(rows, SCOPE),
            "idle": observations(rows, IDLE)}


def main():
    require(go("env", "GOVERSION").strip() == "go1.27.2", "expected Go 1.27.2")
    module = json.loads(go("list", "-mod=readonly", "-m", "-json", PROVIDER))
    require(module["Path"] == PROVIDER and module["Version"] == "v0.67.0" and "Replace" not in module
            and module["Sum"] == "h1:Hkbp3hI0oyGE3yAo/+HlqLNnxhoxwdW397waplyrXCQ=", "unexpected provider")
    require(go("mod", "verify").strip() == "all modules verified", "unverified modules")
    tests = "|".join(name for names in CHECKS.values() for name in names)
    # The provider's own testdata lookup uses runtime.Caller and needs the source path.
    data = go("test", "-json", "-mod=readonly", "-tags=policyqualification", "-p=1", "-parallel=1", "-count=1",
              "-timeout=60s", "-run", f"^({tests})$", *CHECKS)
    results = summarize([json.loads(line) for line in data.splitlines()])
    results["simulated_early_data"] = {f"quic_v{version}": early_data(module, version) for version in (1, 2)}
    sources = ("go.mod", "go.sum", "config.go", "bridge.go", "main.go", "resource_bounds.go", "main_test.go",
               "lifecycle_test.go", "policy_evidence_test.go", "tls_policy_test.go", "tls_policy_idle_test.go",
               "cmd/policy-client/main.go", "cmd/policy-client/main_test.go", "../verify_http3_provider_policy.py")
    report = {"schema": "http3-provider-policy.v1", "host": [platform.system(), platform.machine()],
              "scope": "loopback-synthetic-and-provider-tests", "release": "BLOCKED", "go_default": False,
              "go": "1.27.2", "quic_go": module["Version"], "module_sum": module["Sum"],
              "source_sha256": {path: hashlib.sha256((EDGE / path).read_bytes()).hexdigest() for path in sources},
              "results": results}
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
        # Never print raw provider output, connection identifiers or trace material.
        raise SystemExit(f"Provider policy verification blocked ({type(exc).__name__})") from None
