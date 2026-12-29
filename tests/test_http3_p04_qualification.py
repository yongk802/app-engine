"""P04 qualification selects only the fresh, complete fixed reader evidence."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROOF = ROOT/"benchmarks/results/2026-12-29-http3-periodic-proof.json"


@pytest.fixture
def policy(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"scripts"))
    import summarize_http3_p04 as policy
    return policy


@pytest.fixture(scope="module")
def historical():
    return json.loads(PROOF.read_bytes())["trials"]


@pytest.fixture
def trial(historical):
    return deepcopy(historical["b1/fixed"])


def test_owner_adopts_the_reader_under_the_same_thresholds(policy, historical):
    for k in ("b1/fixed", "b2/fixed", "c/fixed", "d/fixed"):
        row = historical[k]
        before = deepcopy(row)
        verdict = policy.evaluate(row)
        assert verdict["managed_p04"] == "PASS"
        assert verdict["reader"] == "fixed"
        assert verdict["ss_control"] == "FAIL"
        assert verdict["release"] == "BLOCKED"
        assert not verdict["blocking"] and not verdict["go_enabled_by_default"]
        assert row == before and row["failed_checks"] == ["joint_measurement"]
    for key in ("a1/optimized", "a2/optimized"):
        assert policy.evaluate(historical[key])["managed_p04"] == "CONTROL_ONLY"
    for key in ("a1/optimized-smoke", "b1/fixed-smoke", "c/fixed-smoke"):
        assert policy.evaluate(historical[key])["managed_p04"] == "PREFLIGHT_ONLY"


def test_no_shared_check_can_be_waived(policy, trial):
    for key in trial["checks"]:
        if key == "joint_measurement":
            continue
        trial["checks"][key] = False
        trial["failed_checks"].append(key)
        assert policy.evaluate(trial)["managed_p04"] == "FAIL", key
        trial["checks"][key] = True
        trial["failed_checks"].remove(key)
    del trial["checks"]["rss_calculations_agree"]
    with pytest.raises(ValueError, match="checks"):
        policy.evaluate(trial)


@pytest.mark.parametrize("change", ["valid", "covered", "counterexamples"])
def test_unsafe_or_broken_control_is_blocking(policy, trial, change):
    m = trial["joint"]["sustained"]["measurement"]
    m[change] = [37] if change == "counterexamples" else False
    assert policy.evaluate(trial)["managed_p04"] == "FAIL"


@pytest.mark.parametrize("kind", ["no_pair", "window", "timing", "different", "unverified",
                                  "race", "common", "original_only"])
def test_control_cannot_supply_missing_fixed_evidence(policy, trial, kind):
    old = trial["joint"]["sustained"]["measurement"]
    old.update(private_backlog_per_bin=[2]*6, fully_paired_samples=1)
    trial["checks"]["joint_measurement"] = True
    trial["failed_checks"] = []
    fixed = trial["periodic"]
    if kind == "no_pair":
        fixed["measurement"]["fully_paired_samples"] = 0
    if kind == "window":
        trial["proof"]["windows"]["isolated"]["witnesses"][3] = 0
    if kind == "timing":
        fixed["measurement"]["covered"] = False
    if kind == "different":
        trial["proof"]["agreement"]["different_tables"] = 1
    if kind == "unverified":
        trial["proof"]["checks"]["trace"] = False
    if kind == "race":
        fixed["whole_run"]["counterexamples"] = 1
    if kind == "common":
        fixed["checks"]["calibration"] = False
    if kind == "original_only":
        del trial["proof"]
        with pytest.raises(ValueError):
            policy.evaluate(trial)
    else:
        assert policy.evaluate(trial)["managed_p04"] == "FAIL"


def test_mcp_requirements_carry_over(policy, historical):
    sample = deepcopy(historical["d/fixed"])
    sample["mcp"]["checks"]["gateway"] = False
    assert policy.evaluate(sample)["managed_p04"] == "FAIL"
    del sample["gateway_queue"]
    with pytest.raises(ValueError):
        policy.evaluate(sample)


def test_frozen_proof_stays_red_while_adopted_verdict_is_separate(policy):
    result = policy.adoption()
    assert result["archived_original"] == "FAIL"
    assert result["managed_p04"] == "PASS"
    assert len(result["trials"]) == 11
    assert result["trials"]["c/fixed-smoke"]["blocking"] == ["event_coverage"]
    assert sum(v["managed_p04"] == "PASS" for v in result["trials"].values()) == 4


def test_bad_profile_missing_control_and_changed_digests_block(policy, tmp_path):
    path = tmp_path/"fixed"
    path.mkdir()
    (path/"run.json").write_text('{"upload_diagnostic":"fixed"}')
    with pytest.raises(ValueError, match="diagnostic"):
        policy.replay(path)
    (path/"run.json").write_text("{}")
    with pytest.raises(ValueError, match="evidence"):
        policy.replay(path)
    with pytest.raises(ValueError, match="digest"):
        policy.adoption(path/"run.json")


@pytest.mark.parametrize("side", ["a/optimized-smoke", "b/fixed-smoke"])
def test_new_preflights_cannot_qualify(policy, side):
    guest = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload/qualification"/side
    row = policy.replay(guest)
    assert policy.evaluate(row)["managed_p04"] == "PREFLIGHT_ONLY"
    assert "hostname" not in row["certificate"] and row["control_cadence"]
    assert not policy.command_passed(policy.evaluate(row))
    if side.startswith("b/"):
        assert all(row["proof"]["checks"].values())
    else:
        assert "periodic" not in row


def test_callback_free_mcp_evidence_is_independent_of_arm_label(policy, historical, tmp_path):
    root = PROOF.with_suffix("")/"c/fixed-smoke"
    for name in ("engine-provider.jsonl.gz", "queue-survey.jsonl.gz"):
        (tmp_path/name).write_bytes((root/name).read_bytes())
    data = policy.mcp_evidence(tmp_path, json.loads((root/"run.json").read_bytes()))
    stored = historical["c/fixed-smoke"]
    assert all(json.loads(json.dumps(data[k])) == stored[k] for k in data)


def test_replay_needs_an_independent_tool_pin(policy, tmp_path):
    folder = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload/qualification/b/fixed-smoke"
    receipt = folder/"queue-build.json"
    separate = tmp_path/"tools.json"
    separate.write_bytes(receipt.read_bytes())
    assert policy.build_revision(folder, separate) == policy.REVISION
    for bad in (receipt, PROOF):
        with pytest.raises(ValueError, match="independent"):
            policy.build_revision(folder, bad)


def test_reader_selection_comes_from_receipt_not_folder(policy, tmp_path):
    guest = ROOT/"benchmarks/results/2026-12-29-http3-p04-upload/qualification/b/fixed-smoke"
    folder = tmp_path/"lab-17"
    import shutil
    shutil.copytree(guest, folder)
    assert policy.replay(folder)["proof"]["checks"]["calibrated"]
    assert not policy.command_passed(policy.evaluate(policy.replay(folder)))


def test_archived_guests_cannot_masquerade_as_a_fresh_pair(policy):
    with pytest.raises(ValueError, match="build"):
        policy.build_revision(PROOF.with_suffix("")/"b1/fixed", None)
    with pytest.raises(ValueError, match="fixture"):
        policy.check_helpers({"credit_fixture_sha256": {"credited_app.py": "changed"}})


def test_expected_build_and_no_mcp_in_the_fresh_pair(policy, historical):
    old = historical["b1/fixed"]
    assert not policy.comparison_arm("b/fixed", old)
    fresh = {**old, "build": {k: dict(v, **{"vcs.revision": policy.REVISION}) for k, v in old["build"].items()}}
    assert policy.comparison_arm("b/fixed", fresh)
    assert not policy.comparison_arm("b/fixed", {**fresh, "mcp": {}})
    assert not policy.comparison_arm("a/optimized", fresh)
    assert not policy.comparison_arm("b/fixed-smoke", fresh)


def test_missing_or_disagreeing_control_counts_and_cadence_fail_closed(policy, trial):
    trial["legacy_diagnosis"]["witnesses"] += 1
    assert "ss.integrity" in policy.evaluate(trial)["blocking"]
    trial["legacy_diagnosis"]["witnesses"] -= 1
    del trial["control_cadence"]["sustained"]
    assert policy.evaluate(trial)["managed_p04"] == "FAIL"


def test_approved_absence_does_not_erase_evidence_from_one_reader(policy, trial):
    old = trial["joint"]["sustained"]["measurement"]
    old.update(private_backlog_per_bin=[3]*6, fully_paired_samples=1)
    trial["legacy_diagnosis"]["witnesses"] = 18
    trial["checks"]["joint_measurement"] = True
    trial["failed_checks"] = []
    verdict = policy.evaluate(trial)
    assert verdict["ss_control"] == verdict["managed_p04"] == "PASS"
    old.update(private_backlog_per_bin=[3]*5+[0], fully_paired_samples=0)
    trial["legacy_diagnosis"]["witnesses"] = 15
    trial["checks"]["joint_measurement"] = False
    trial["failed_checks"] = ["joint_measurement"]
    verdict = policy.evaluate(trial)
    assert verdict["ss_control"] == "FAIL" and verdict["managed_p04"] == "PASS"
