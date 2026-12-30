"""Recheck the retained shaped-lab observations without launching a client or container."""

import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
MEASURED = "15fa8e353da3904f8cde76ffe92914128a7392d4"
PINS = {
    "probe": "769effc5066331e9e0f1d198086fcda01c7cfe6b21c2e83214fb46792a81f871",
}


def checked(name, pin):
    raw = (RESULTS / f"mixed-{name}").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == pin
    if name.endswith(".gz"):
        raw = gzip.decompress(raw)
    assert len(raw) < 3 << 20
    return json.loads(raw)


def read(mode, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_mixed_diagnostic as lab

    result = checked(f"{mode}-summary.json", PINS[mode])
    plan = checked(f"{mode}-plan.json", result["plan_sha256"])
    assert result["schema"] == lab.SCHEMA
    assert result["status"] == "PASS" and result["stage"] == "finished"
    assert result["mode"] == plan["mode"] == mode
    assert result["runner"] == plan["runner"] == MEASURED
    assert result["P02"] == result["P03"] == result["release"] == "BLOCKED"
    assert result["go_default"] is False
    if mode != "probe":
        prior = "probe" if mode == "control" else "control"
        assert result["previous_sha256"] == PINS[prior]
        previous = checked(f"{prior}-summary.json", PINS[prior])
        assert previous["inputs"] == result["inputs"] and previous["daemon"] == result["daemon"]
    proof = (RESULTS / "package-e9502dd.json").read_bytes()
    source = result["inputs"]
    assert source == plan["inputs"]
    assert source["proof_sha256"] == hashlib.sha256(proof).hexdigest() == "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc"
    assert source["linux_edge_sha256"] == json.loads(proof)["edges"]["linux-arm64"]["sha256"]
    assert source["candidate"] == "e9502dd0d6167bb3336f3373a328b7415c17e69c"
    assert source["incumbent"] == "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
    assert source["go"] == "go1.27.5" and source["image"] == lab.containers.IMAGE == plan["image"]
    order = lab.schedule(mode)
    assert plan["order"] == [[seed, arms] for seed, arms in order]
    assert plan["profiles"] == [lab.profile(seed) for seed, _ in order]
    assert all(p["loss_percent_per_direction"] == 0.5 and p["delay_ms_per_direction"] == 25
               for p in plan["profiles"])
    expected = [(s, a) for s, arms in order for a in arms]
    assert len(expected) == len(result["arms"]) == {"probe": 3, "control": 8, "mixed": 6}[mode]
    identities, measured = {}, []
    for i, ((seed, arm), row) in enumerate(zip(expected, result["arms"], strict=True), start=1):
        raw = checked(f"{mode}-arm-{i:02d}.json.gz", row["sha256"])
        assert row["status"] == raw["status"] == "PASS"
        assert row["stage"] == raw["stage"] == "finished"
        assert row["arm"] == raw["arm"] == arm and row["seed"] == raw["seed"] == seed
        assert row["seconds"] == raw["seconds"] > 0
        assert raw["released"] is True and raw["teardown"] == {"shape": "absent", "app": "absent"}
        assert raw["identity"] == identities.setdefault(seed, raw["identity"])
        assert lab.verify_shape(raw["before"], arm, None, seed, False)
        assert lab.verify_shape(raw["after"], arm, None, seed, True)
        assert raw["observed_below_one_percent"] is True
        assert row["loss_percent"] == raw["after"]["observed_loss_percent"]
        data = raw["workload"]
        lab.validate(arm, data, mode != "probe")
        if mode != "probe":
            assert data["primary"]["successful_short_requests"] == row["successes"] == 512
            assert data["cpu"]["total_ns"] == row["cpu_ns"] > 0
            assert data["p95_ms"] == row["p95_ms"] > 0
        measured.append(data)
    assert len({h["certificate_sha256"] for h in identities.values()}) == len(order)
    return measured


def test_verified_handshakes_precede_the_workload(monkeypatch):
    arms = read("probe", monkeypatch)
    assert [a["probe"]["alpn"] for a in arms] == ["h2", "h3", "h3"]
    assert all(set(a) == {"status", "probe"} for a in arms)

def test_initial_caddy_cleanup_failure_remains_distinct():
    early = checked("early-chronology.json", "568a2d0d62c99cd456482e5104d74e0c36d1ccc9ff649f11dc71073ea3f85870")
    assert early["go_default"] is False and early["release"] == "BLOCKED"
    first, diagnostic, corrected = early["attempts"]
    assert first["revision"] == diagnostic["revision"] == "d2d3b4f371d6bf12123642cad459c630e639488b"
    assert corrected["revision"] == "9b2c6932771e6b2d90be55675247ca73f48966ba"
    assert [probe["released"] for probe in first["probes"]] == [True, False, True]
    failed = first["probes"][1]
    assert failed["arm"] == "caddy_h3" and failed["stage"] == "shutdown"
    waited, = diagnostic["probes"]
    normal, = corrected["probes"]
    assert waited["arm"] == normal["arm"] == failed["arm"]
    assert waited["diagnostic_wait_seconds"] == 29.917 and waited["exit"] == 0
    assert normal["released"] and "diagnostic_wait_seconds" not in normal
    assert normal["handshake"] == waited["handshake"] == failed["handshake"]
