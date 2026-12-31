"""Recheck the retained shaped-lab observations without launching a client or container."""

import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
MEASURED = "15fa8e353da3904f8cde76ffe92914128a7392d4"
PINS = {
    "mixed": "8a64a1dae20ceb23fb378aa7c95199662b8b68273240b9cff6f90674b01f2a86",
    "control": "77a0d9325836478bc090d7696a5e310d493f11a7dce13ed28c8f8d67b2ec2d70",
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
            from http3_timing_audit import mixed_timing

            timing = mixed_timing(data)
            assert timing["minimum_scheduler_delay_ns"] >= 0
            assert timing["minimum_chunk_interval_ns"] >= 40_000_000
            assert 0 < timing["sampling_ns"] < data["primary"]["duration_ms"] * 1_000_000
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


def test_repeatability_before_the_mixed_comparison(monkeypatch):
    controls = read("control", monkeypatch)
    assert sum(arm["primary"]["successful_short_requests"] for arm in controls) == 4096
    pairs = [(0, 3), (1, 2), (4, 7), (5, 6)]
    assert all(controls[i]["arm"] == controls[j]["arm"] for i, j in pairs)
    assert [round(controls[j]["p95_ms"] / controls[i]["p95_ms"], 4) for i, j in pairs] == [
        0.8248, 1.0558, 1.2360, 0.6250,
    ]
    assert [round(controls[j]["cpu"]["total_ns"] / controls[i]["cpu"]["total_ns"], 4)
            for i, j in pairs] == [1.0045, 0.9809, 1.0441, 1.0209]


def diagnose(workload):
    """Explore upload-lane interference without changing the measured short cohort."""
    from statistics import fmean

    offers = []
    for epoch in workload["primary"]["epochs"]:
        uploading = epoch["upload"]["session_index"]
        for row in epoch["short_requests"]:
            # 'app' is a wall-clock marker. It cannot separate client,
            # edge, path, backhaul and application work.
            before = row["ingress_ms_from_issue"]["app"]
            after = row["complete_ms"] - row["issued_ms"] - before
            assert 0 <= before and 0 <= after
            offers.append((row["latency_ms"], row["queue_ms"], before, after,
                           row["session_index"] == uploading))
    tail = sorted(offers, key=lambda item: item[0])[-26:]
    assert len(offers) == 512 and sum(item[-1] for item in offers) == 128
    assert tail[0][0] == workload["p95_ms"]
    return [sum(item[-1] for item in tail), *(round(fmean(x[col] for x in tail), 3) for col in range(4))]


def test_paired_diagnostic_raw_timing_and_service_cpu(monkeypatch):
    arms = read("mixed", monkeypatch)
    assert len(arms) == 6
    comparisons = [(2, 0), (2, 1), (3, 4), (3, 5)]
    assert [round(arms[i]["p95_ms"] / arms[j]["p95_ms"], 4) for i, j in comparisons] == [
        0.2805, 1.3750, 1.2586, 0.2031,
    ]
    assert [round(arms[i]["cpu"]["total_ns"] / arms[j]["cpu"]["total_ns"], 4)
            for i, j in comparisons] == [1.8493, 1.4412, 1.3297, 1.5322]
    assert [diagnose(row) for row in arms] == [
        [22, 551.709, 391.147, 118.802, 40.495],
        [22, 96.395, 2.203, 58.305, 35.046],
        [19, 279.337, 140.962, 95.958, 41.497],
        [23, 135.394, 32.698, 52.275, 49.408],
        [16, 80.952, 0.185, 42.03, 37.961],
        [26, 646.291, 461.285, 143.218, 39.861],
    ]
