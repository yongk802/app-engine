"""Independent checks on the recorded study. Do not use the scorer to reconstruct its inputs."""
import gzip
import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from statistics import median

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload"


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def results():
    return json.loads((DATA/"uploads.json").read_bytes())["diagnostic"]


def test_qualification_evidence_is_complete_and_keeps_the_two_failed_controls():
    source = DATA/"p04.json"
    assert sha(source) == "5925ddd3c92b8f4cd20135f59240cdf8fb2ef22f38527aa3332d539418b3de21"
    result = json.loads(source.read_bytes())
    assert result["managed_p04"] == "PASS" and all(result["matched"].values())
    assert result["release"] == "BLOCKED" and result["go_enabled_by_default"] is False
    assert result["order"] == ["a/optimized-smoke", "b/fixed-smoke", "b/fixed", "a/optimized"]
    checks = result["decisions"]
    assert [checks[k]["managed_p04"] for k in result["order"]] == [
        "PREFLIGHT_ONLY", "PREFLIGHT_ONLY", "PASS", "CONTROL_ONLY"]
    verified = 0
    for name, row in result["trials"].items():
        files = {f.name: sha(f) for f in (DATA/"qualification"/name).iterdir()}
        assert files == row["raw_file_sha256"]
        verified += len(files)
        if row["role"] == "sustained":
            assert row["failed_checks"] == ["joint_measurement"] and checks[name]["ss_control"] == "FAIL"
            assert row["memory"]["passed"] and row["outcomes"]["all_failures"] == {}
            assert row["outcomes"]["measured_offered"] == row["outcomes"]["measured_ok"]
    assert verified == 178
    fixed = result["trials"]["b/fixed"]
    isolated = fixed["proof"]["windows"]["isolated"]
    assert isolated["witnesses"] == [32, 31, 26, 16, 27, 32]
    assert isolated["paired"] == [4, 8, 7, 5, 4, 3] and all(fixed["proof"]["checks"].values())


def test_full_upload_summary_is_bound_to_the_actual_saved_guests(monkeypatch, results, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import summarize_http3_upload_study as study
    entries = results["guests"]
    study.verify_series(DATA, entries)
    first = next(iter(entries))
    altered = {**entries, first: {**entries[first], "compact_sha256": "bad"}}
    with pytest.raises(ValueError, match="archive"):
        study.verify_series(DATA, altered)
    (tmp_path/"p04.json").write_text("{}")
    with pytest.raises(ValueError, match="qualification"):
        study.verify_series(tmp_path, entries)


def test_rank_228_and_shared_paired_bootstrap_match_both_reported_intervals(results):
    assert results["schedule"]["counted"] == list(range(1, 21))
    assert results["schedule"]["excluded"] == [] and results["schedule"]["complete"]
    assert Counter(b["order"] for b in results["blocks"]) == {"ab": 10, "ba": 10}
    # Index the slots directly. Rank 228 of 240 is the 13th largest duration.
    samples = {}
    for name, guest in results["guests"].items():
        path = DATA/"diagnostic"/(name+".json.gz")
        assert guest["compact_sha256"] == sha(path)
        with gzip.open(path) as stream:
            batch = json.load(stream)
        assert batch["managed_p04"] == "INELIGIBLE"
        assert batch["failed_checks"] == sorted([*guest["diagnostic_failures"], "sustained_rss_and_offered_work"])
        assert batch["duration_check"]["status"] == "insufficient_duration" and batch["rss"]["passed"]
        assert all(0 < x["injected_loss_percent"] < 1 for x in batch["loss"].values())
        source = batch["trace"]
        assert len(source["uploads"]) == 600
        for lane in ("h2", "h3"):
            rows = [u for u in source["uploads"] if u["lane"] == lane and 300 <= u["start_s"] < 1500]
            assert len(rows) == 240 and all(u["outcome"] == "ok" and u["connection_reused"]
                                            and u["alpn"] == lane and u["group"] == "X25519MLKEM768"
                                            and u["status"] == 200 for u in rows)
            assert [u["dispatch_ns"]["due"]-source["epoch_ns"] for u in rows] == list(
                range(300_000_000_000, 1_500_000_000_000, 5_000_000_000))
            value = round(sorted((u["end_s"]-u["start_s"])*1000 for u in rows)[-13], 3)
            latency = guest["lanes"][lane]["latency_ms"]
            assert value == latency["p95"] and latency["p99"] is None
            samples[name, lane] = value
    assert len(samples) == 84
    rng = random.Random(20261222)
    draws = [[int(rng.random()*20) for _ in range(20)] for _ in range(10_000)]
    for lane in ("h2", "h3"):
        pairs = [(samples[f"pair-{i:02}/optimized", lane], samples[f"pair-{i:02}/fixed", lane]) for i in range(1, 21)]
        reported = results["effects_ms"][lane]["p95"]
        assert reported["increased"] == sum(b > a for a, b in pairs)
        for key, observations in (("b_over_a", [b/a for a, b in pairs]), ("b_minus_a", [b-a for a, b in pairs])):
            assert reported[key]["median"] == median(observations)
            boot = sorted(median(observations[i] for i in indices) for indices in draws)
            assert [boot[249], boot[-251]] == reported[key]["confidence_interval"]
        low, high = reported["b_over_a"]["confidence_interval"]
        assert low < 1 < high


def test_all_adverse_outcomes_remain_in_the_saved_comparison(results):
    assert results["status"] == "FAILED_CHECKS"
    audit = json.loads((DATA/"delivery.json").read_bytes())
    assert audit["complete"] and len(audit["failures"]) == 3
    assert set(results["failed_guests"]) == audit["failures"].keys()
    missed = Counter()
    for label, row in audit["failures"].items():
        assert row["compact_sha256"] == results["guests"][label]["compact_sha256"]
        assert row["outcomes"]["all_failures"] == results["guests"][label]["all_failures"]
        assert row["only_unsent_short_calls"] and row["checks_failed"] == ["completed_with_verified_tls", "delivery"]
        for entry in row["local_misses"]["examples"]:
            assert entry["sent"] is False and entry["op"] == "short"
            if entry["outcome"] == "client_queue_full":
                assert sum(call["lane"] == entry["lane"] for call in entry["concurrent_successes"]) == 6
            else:
                assert entry["wake_late_ms"] >= 100
            missed[entry["outcome"]] += 1
    assert missed == {"client_queue_full": 28, "schedule_miss": 8}
    assert results["delivery"]["measured_offered"]-results["delivery"]["measured_ok"] == 36
    assert results["delivery"]["invalid_successes"] == 0


def test_figure_tracks_all_pairs_and_each_unsent_call_count(monkeypatch, results):
    from xml.etree import ElementTree
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    from http3_upload_plot import figure
    svg = figure(results)
    tree = ElementTree.fromstring(svg)
    assert len(tree.findall(".//{*}g[@data-block]")) == 20
    for i, block in enumerate(results["blocks"], 1):
        group = tree.find(f".//{{*}}g[@data-block='{i}']")
        labels = list(group.itertext())
        assert block["order"].upper() in labels
        for row in block["lanes"].values():
            assert f"{100*(row['b']['p95']/row['a']['p95']-1):+.1f}%" in labels
        for arm in ("a", "b"):
            calls = results["guests"][block[arm]]["all_unexpected"]
            if calls:
                assert f"{arm.upper()}  {calls}" in labels
    assert (DATA/"paired-p95.svg").read_text() == svg
