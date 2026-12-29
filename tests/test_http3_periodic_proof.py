"""Original reader parity and fail-closed witness attribution."""
import gzip
import json
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUEST = ROOT/"benchmarks/results/2026-12-29-http3-periodic-proof/b1/fixed-smoke"


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import http3_periodic_proof as proof
    return proof


def test_gate_matches_unchanged_dispatch_for_every_combination(proof, monkeypatch):
    from summarize_http3_periodic import dispatch
    source = {}
    monkeypatch.setattr(dispatch.joint, "long_trial", lambda *_: {})
    monkeypatch.setattr(dispatch.buffers, "load_prefixed", lambda *_: [])
    monkeypatch.setattr(dispatch.joint, "measured_joints", lambda *_: source)
    for covered, valid, paired in product((False, True), repeat=3):
        for missing in range(7):
            source.update(covered=covered, valid=valid, fully_paired_samples=int(paired),
                          private_backlog_per_bin=[int(i != missing) for i in range(6)])
            control = dispatch.long_checks(None, {"joint": {"sustained": {}}}, None)
            assert proof.original(source) is control["joint_measurement"]
    source["private_backlog_per_bin"] = [1]*5
    with pytest.raises(ValueError, match="six"):
        proof.original(source)


def test_each_stream_of_closed_intervals_is_searched_separately(proof):
    # An exact probe inside an old read must not obscure its longer span.
    exclude = proof.Exclusions([(3, 4), (108, 111)], [(1, 100)])
    assert exclude.reason(6, 7) == "legacy"
    assert exclude.reason(4, 5) == "exact"
    assert exclude.reason(100, 101) == "legacy"
    assert exclude.reason(102, 108) == "exact"
    assert exclude.reason(101, 107) is None
    for bad in ([], [(1, 4), (4, 5)], [(2, 3), (1, 2)], [(1, 5), (2, 3)], [(7, 7)]):
        with pytest.raises(ValueError, match="interval"):
            proof.Exclusions([(1, 2)], bad)
        with pytest.raises(ValueError, match="interval"):
            proof.Exclusions(bad, [(1, 2)])


def test_same_revision_conflicts_cannot_be_overwritten(proof):
    old = proof.p.buffers.load_prefixed(GUEST, "sustained-joint")
    index = proof.Agreement(old)
    state = old[0]["changes"]
    compact = proof.compact_table(state)
    index.observe(compact)
    assert index.report()["equal_tables"] == 1
    for key in ("steps", "app_steps", "managed", "slots", "versions", "unmatched", "levels"):
        assert key in compact
    mutated = deepcopy(compact)
    mutated["levels"][-1] += 1
    index.observe(mutated)
    assert index.report()["different_tables"] == 1
    assert not index.report()["verified"]

    extra = deepcopy(old[0])
    extra["changes"]["app_steps"] += 1
    with pytest.raises(ValueError, match="conflict"):
        proof.Agreement([extra, *old])
    extra = deepcopy(old[0])
    extra["first"]["adapter"]["unmatched"][0] += 1
    with pytest.raises(ValueError, match="conflict"):
        proof.Agreement([extra, *old])


@pytest.fixture
def raw(proof):
    with gzip.open(GUEST/proof.p.survey.FILE) as source:
        return next(r for r in map(json.loads, source) if r["tick"] == 4)


def test_unchanged_original_eligibility_then_stricter_exclusions(proof, raw):
    p = proof.p
    start = raw["time_ns"][0] - 1
    end = raw["time_ns"][-1]
    row = p.periods.examine(raw, 1, start, Counter())
    assert p.account.private_backlog(row) and not any(row["first"]["adapter"]["unmatched"])

    def count(test, *, origin=start, exact=(1, 9), old=(1, 10)):
        windows = proof.Windows(origin, 1800, proof.Exclusions([exact], [old]))
        windows.add(test)
        return windows.report()

    result = count(row)
    for key in ("raw", "outside_exact", "isolated"):
        assert result[key]["witnesses"] == result[key]["paired"] == [1, 0, 0, 0, 0, 0]
    for reason, values in (("exact", {"exact": (start, start+1)}), ("legacy", {"old": (end, end+2)}),
                           ("boundary", {"origin": end - 300*10**9})):
        checks = count(row, **values)
        assert checks["raw"]["paired"][0] == 1
        assert checks["excluded"][reason]["paired"] == 1
        assert sum(checks["outside_exact"]["paired"]) == int(reason != "exact")
        assert not sum(checks["isolated"]["witnesses"])
    missing = deepcopy(row)
    del missing["kernel"]["public_tcp:client"]
    assert count(missing)["excluded"]["missing_endpoint"]["witnesses"] == 1
    unpaired = deepcopy(row)
    for key in ("first", "last"):
        unpaired[key]["adapter"]["unmatched"] = [0, 1]
    result = count(unpaired)["isolated"]
    assert result["witnesses"][0] and not result["paired"][0]

    ack = deepcopy(row)
    for role in p.account.PRIVATE:
        ack["kernel"][role][1:4] = [0, 77, 0]
    moving = deepcopy(row)
    moving["last"]["engine"]["version"] += 1
    moving["stable"] = False
    for bad in (moving, ack):
        assert not sum(count(bad)["raw"]["witnesses"])


@pytest.mark.parametrize("loses_second", [True, False])
def test_incomplete_scans_have_no_credit_but_can_disprove_limits(proof, raw, loses_second):
    if loses_second:
        raw["last"], raw["same"] = None, False
    else:
        raw["raced"] = 1
    raw["kernel"]["browser_backhaul:engine"][4] = 262145
    stats = Counter()
    assert proof.p.periods.examine(raw, 1, raw["time_ns"][0], stats) is None
    assert stats["counterexamples"] == 1


def test_one_pair_only_needed_across_whole_sustained_run(proof):
    empty = {"witnesses": [1, 2, 3, 1, 2, 3], "paired": [0]*6}
    assert not proof.sufficient(empty)
    assert proof.sufficient({**empty, "paired": [0, 0, 1, 0, 0, 0]})
    assert not proof.sufficient({"witnesses": [1]*5+[0], "paired": [1, 0, 0, 0, 0, 0]})
    assert not proof.sufficient({"witnesses": [1]*6, "paired": [2, 0, 0, 0, 0, 0]})
    assert not proof.sufficient({"witnesses": [1]*5, "paired": [1]*5})


def test_preflight_is_only_a_calibration_not_a_sustained_result(proof):
    run = proof.p.read(GUEST/"run.json")
    legacy = proof.p.buffers.load_prefixed(GUEST, "sustained-joint")
    primary = proof.p.periodic(GUEST, run, legacy, full=False)
    recount = proof.compare_fixed(GUEST, run, primary)
    assert recount["agreement"] == {
        "equal_snapshots": 95, "different_snapshots": 0, "equal_tables": 59, "different_tables": 0,
        "measured_unique_revisions": 32, "measured_unique_steps": 21, "verified": True,
    }
    assert recount["checks"]["same_counts"]
    assert recount["checks"]["calibrated"]
    assert "original" not in recount["checks"] and "isolated" not in recount["checks"]
    assert recount["windows"]["raw"] == {"witnesses": [1], "paired": [0]}
    primary["measurement"]["fully_paired_samples"] = 1
    primary["whole_run"]["complete"] -= 1
    primary["checks"]["calibration"] = False
    wrong = proof.compare_fixed(GUEST, run, primary)
    assert not any(wrong["checks"][k] for k in ("same_counts", "trace", "calibrated"))


@pytest.fixture
def study(proof):
    import summarize_http3_periodic_proof as study
    return study


def candidates(study):
    trials = {}
    for name in study.ORDER:
        fixed, full = study.profile(name)
        checks = {"delivery": True}
        if full:
            checks["joint_measurement"] = False
        trial = {"checks": checks, "failed_checks": ["joint_measurement"] if full else []}
        if fixed:
            extra = {"trace": True, "calibrated": True, "same_counts": True, "periodic": True, "agreement": True}
            if full:
                extra.update(original=True, isolated=True)
            trial["proof"] = {"checks": extra}
            trial["periodic"] = {"failed_checks": []}
        if name[0] in "cd":
            trial["mcp"] = {"checks": {"delivery": True}}
            trial["gateway_queue"] = {"checks": {"gateway_accepts": True}}
        trials[name] = trial
    return trials


def test_verdicts_keep_controls_and_workload_failures_separate(study):
    trials = candidates(study)
    matched = {"identical_inputs": True}
    ok = study.verdicts(trials, matched)
    assert ok["original_periodic"] == "FAIL"
    assert ok["fixed_original_criteria"] == ok["fixed_independent"] == "PASS"
    assert ok["sustained_common"] == ok["fixed_with_workload"] == "PASS"
    assert ok["release"] == "BLOCKED" and not ok["go_enabled_by_default"]
    trials["d/fixed"]["mcp"]["checks"]["delivery"] = False
    result = study.verdicts(trials, matched)
    assert result["sustained_common"] == result["fixed_with_workload"] == "FAIL"
    assert result["fixed_independent"] == "PASS"
    trials["b2/fixed"]["proof"]["checks"]["isolated"] = False
    result = study.verdicts(trials, matched)
    assert result["fixed_original_criteria"] == "PASS"
    assert result["fixed_independent"] == "FAIL"
    trials["c/fixed"]["proof"]["checks"]["original"] = False
    assert study.verdicts(trials, matched)["fixed_original_criteria"] == "FAIL"


def test_missing_negative_control_or_failed_attempt_is_fatal(study):
    trials = candidates(study)
    for name in ("a2/optimized", "c/fixed-smoke", "b1/fixed", "d/fixed"):
        with pytest.raises(ValueError, match="attempt"):
            study.verdicts({k: v for k, v in trials.items() if k != name}, {"known": True})
    for matched in ({}, {"identical_inputs": False}):
        result = study.verdicts(trials, matched)
        assert result["fixed_original_criteria"] == result["sustained_common"] == "FAIL"
    trials["b1/fixed"]["checks"]["delivery"] = False
    trials["b1/fixed"]["failed_checks"].append("delivery")
    assert study.verdicts(trials, {"known": True})["fixed_with_workload"] == "FAIL"


def test_redacted_comparable_receipt_matches_both_views(study):
    prior = study.reference(GUEST.parents[1])
    result = study.trial(GUEST, prior)
    assert result["failed_checks"] == []
    assert result["proof"]["checks"] == dict.fromkeys(
        ("calibrated", "trace", "same_counts", "agreement", "periodic"), True)
    assert "hostname" not in result["certificate"]
    assert set(result["raw_file_sha256"]) == {f.name for f in GUEST.iterdir()}
    original_c = study.trial(GUEST.parents[1]/"c/fixed-smoke", prior)
    assert study.failures(original_c) == ["event_coverage"]
    assert original_c["gateway_queue"]["shapes"]["ordinary"]["success"] == 20
    assert study.locked_inputs() == study.FROZEN


def test_envelope_rejects_omissions_and_unexpected_objects(tmp_path, study):
    for name in study.ORDER:
        (tmp_path/name).mkdir(parents=True)
    study.check_order(tmp_path)
    marker = tmp_path/"c/fixed-smoke-2"
    marker.rmdir()
    with pytest.raises(ValueError, match="attempt"):
        study.check_order(tmp_path)
    marker.symlink_to(tmp_path/"c/fixed-smoke", target_is_directory=True)
    with pytest.raises(ValueError, match="trial"):
        study.check_order(tmp_path)
    marker.unlink()
    marker.mkdir()
    (tmp_path/"d/fixed-12").mkdir()
    with pytest.raises(ValueError, match="attempt"):
        study.check_order(tmp_path)


def test_matching_but_empty_or_disagreeing_calibrations_cannot_pass(proof):
    run = proof.p.read(GUEST/"run.json")
    assert proof.calibrated(run)
    for role, field in (("public_tcp:edge", "receive_queue_bytes"),
                        ("public_tcp:client", "transmit_unsent_bytes"),
                        ("public_udp:edge", "receive_allocated_bytes")):
        empty = deepcopy(run)
        full = empty["queue_changes"]["calibration"]["full"]
        full[role][0][field] = 0
        empty["queue_survey"]["calibration"] = proof.p.joint_probe.kernel_stats(full)
        assert not proof.calibrated(empty)
    run["queue_changes"]["calibration"]["exact"]["edge"][1][2] += 1
    assert not proof.calibrated(run)


def test_control_uses_the_original_intervals_except_for_the_final_wake(proof, monkeypatch):
    run = proof.p.read(GUEST/"run.json")
    observed = proof.control(GUEST, run)
    assert observed["sustained"]["minimum_delay_ns"] >= 487_000_000
    assert observed["sustained"]["final_delay_ns"] < 487_000_000
    for key in ("version", "pressure_interval_s", "sustained_interval_s", "remaining_endpoints"):
        wrong = deepcopy(run)
        wrong["joint"][key] += 1
        with pytest.raises(ValueError, match="control"):
            proof.control(GUEST, wrong)
    mutate = proof.p.buffers.load_prefixed(GUEST, "sustained-joint")
    mutate[1]["time_ns"][0] = mutate[0]["time_ns"][-1]+40_000_001
    monkeypatch.setattr(proof.p.buffers, "load_prefixed", lambda *_: mutate)
    with pytest.raises(ValueError, match="cadence"):
        proof.control(GUEST, run)
