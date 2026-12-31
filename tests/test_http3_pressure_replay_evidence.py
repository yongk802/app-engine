"""Keep compiler-specific measurements separate from historical replay."""
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
VERIFIER = "b7d1761f04cecdb2d4a5aed4380f4981327a569e"
PINS = {
    "gop-smoke-control-1-summary.json.gz": "c758578999e1d7eb777ce6736d12dca4b0381b414af612d7b23185cef0886058",
    "gop-smoke-fixed-1-summary.json.gz": "35c087bc467064382a3871c501a9e979c50dff0dbb90a551024e0c9340140da7",
    "slot-control-9589f65.json": "a38a8864c6acbca8ecc598806cfbe7a572697f73c795e2ca87cf487408364098",
    "p04-replay-b7d1761.json": "c9b084347a3bfad7e78e384af687aefcf9454c117a51f9b005979225dbfee38d",
}


def checked(name):
    data = (RESULTS / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINS[name]
    return json.loads(gzip.decompress(data) if name.endswith(".gz") else data)


def test_historical_replay_kept_the_original_verdict_and_all_bytes():
    row = checked("p04-replay-b7d1761.json")
    path = "benchmarks/results/2026-12-29-http3-p04-upload/p04.json"
    assert row["source"] == VERIFIER and row["historical_file"] == path
    expected = (ROOT / path).read_bytes()
    assert row["scope"] == "offline historical replay only"
    assert row["observed_bytes"] == row["archived_bytes"] == len(expected)
    assert row["observed_sha256"] == row["archived_sha256"] == hashlib.sha256(expected).hexdigest()
    assert row["exact_replay"] is True and row["exit"] == 0 and row["status"] == "PASS"
    assert row["go_default"] is False and row["release"] == "BLOCKED"

def replay(arm, smoke):
    phase = "smoke" if smoke else "sustained"
    result = checked(f"gop-{phase}-{arm}-1-summary.json.gz")
    assert result["go_enabled_by_default"] is False and result["release"] == "BLOCKED"
    assert result["reader"] == ("fixed" if arm == "fixed" else None)
    evidence = result["evidence"]
    build = "slot-control-9589f65.json"
    assert evidence["build"] == checked(build)
    assert evidence["pressure_build_sha256"] == PINS[build]
    env = evidence["environment"]["declared_vm"]
    assert env["LAB_REVISION"] == "9589f65c40949a3ed2d305f96f1dba2dc4c067bd"
    assert env["LAB_GO_VERSION"] == "go version go1.27.5 darwin/arm64"
    for tool in evidence["build"].values():
        assert tool["vcs.revision"] == env["LAB_REVISION"]
        assert tool["vcs.modified"] == "false" and tool["version"] == "go1.27.5"
        assert tool["GOARCH"] == "arm64" and tool["GOOS"] == "linux" and tool["CGO_ENABLED"] == "0"
    isolation = evidence["isolation"]
    assert (isolation["vcpus"], isolation["memory_gib"], isolation["network_devices"]) == (4, 6, 0)
    assert evidence["pressure_context"]["oom_kills"] == 0
    assert ("periodic" in evidence) == (arm == "fixed")
    for stat in evidence["loss"]["sustained"].values():
        assert 0 < stat["injected_drops"] == stat["datagrams"] // 200
        assert 0 < stat["injected_loss_percent"] < 1
    release = evidence["release"]
    assert release["active_launches"] == 0 and release["child_exited"]
    assert release["release_status"] == [204, 204] and release["lease_after_release_status"] == [404, 404]
    return result


def test_both_upgraded_smokes_are_verified_but_neither_qualifies():
    end = 0
    for arm, count in (("control", 728), ("fixed", 732)):
        result = replay(arm, True)
        assert result["managed_p04"] == "PREFLIGHT_ONLY" and result["blocking"] == []
        evidence = result["evidence"]
        span = evidence["interval"]
        assert end < span["start_ns"] < span["end_ns"]
        end = span["end_ns"]
        assert len(evidence["checks"]) == 51 and all(v is True for v in evidence["checks"].values())
        assert evidence["all_mask_audits"] == 23 and evidence["failed_checks"] == []
        if arm == "fixed":
            assert evidence["periodic"]["failed_checks"] == []
        totals = evidence["outcomes"]
        assert totals["measured_offered"] == totals["measured_ok"] == count
        assert totals["all_failures"] == {}
        assert totals["all_unexpected"] == totals["invalid_successes"] == totals["all_502"] == 0
