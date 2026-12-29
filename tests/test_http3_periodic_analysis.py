"""Adversarial replay of paired, fixed-rate P04 samples."""
import gzip
import hashlib
import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def periods(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"scripts"))
    return importlib.import_module("http3_periodic_analysis")


def reading(module, tick=0, steps=0):
    survey = module.survey
    q = survey.q
    t = tick*survey.PERIOD_NS
    levels = [0]*(2*len(q.NAMES))
    levels[4:6] = [22, 22]
    i = 2*q.INDEX["stream_send_total"]
    levels[i:i+2] = [11, 11]
    state = {"steps": 4+steps, "versions": [1, 23, 0, 1, 0], "managed": steps, "app_steps": 2,
             "unmatched": [0, 0], "slots": [[3, 0, 0, 22, 0, 0, 0]], "levels": levels}
    queues = {k: [1]+[0]*8 for k in module.analysis.REQUIRED}
    queues["managed_app:engine"][1] = 22
    row = {"tick": tick, "time_ns": [t+4_000_000+i for i in range(4)], "first": state, "last": state,
           "outer_ns": [t, t+1, t+8_000_000, t+8_000_001], "outer": [[4+steps, 1, 23, 0, 1, 0, steps, 2]]*2,
           "regular": True, "same": True, "raced": 0, "kernel": queues, "stack": dict.fromkeys(module.account.NETWORK, 0)}
    return json.loads(json.dumps(row))


def archive(module, folder, records):
    path = folder/module.survey.FILE
    with gzip.open(path, "wt") as f:
        for record in records:
            f.write(json.dumps(record)+"\n")
    receipt = {"profile": "periodic", "pad_ns": 3_000_000, "step_ns": 20_291_667, "stride": 1, "origin_ns": 0,
               "ticks": len(records), "dumps": sum("skip" not in rec for rec in records),
               "skipped": records[-1]["tick"]+1-len(records), "bytes": path.stat().st_size}
    return path, receipt


def test_changed_wide_and_unavailable_outer_never_relabel_a_narrow_witness(periods, tmp_path):
    first = reading(periods)
    first["outer"][1] = [6, 1, 23, 0, 1, 0, 2, 2]
    second = reading(periods, 2, 2)
    second["outer"][0] = None
    third = reading(periods, 3, 2)
    path, receipt = archive(periods, tmp_path, [first, second, third])
    rows, stats = periods.decode(path, receipt)
    assert stats["complete"] == 3 and stats["skipped"] == 1
    result = periods.paired(rows, [], 0, 20)
    assert result["witnesses"] == [3]
    assert result["moving"] == result["unavailable"] == result["wide"] == [1]
    assert len(result["phases"]) == 24
    assert sum(p["witnesses"][0] for p in result["phases"]) == 3
    assert result["phases"][3]["wide"] == [1]
    assert result["movement_by_role"]["managed"] == 1
    assert periods.paired(rows, [(4_000_001, 4_000_002)], 0, 20)["witnesses"] == [2]


@pytest.mark.parametrize("key", ["pad_ns", "step_ns", "stride", "origin_ns", "ticks", "dumps", "bytes", "skipped"])
def test_fixed_settings_and_archive_shape_are_pinned(periods, tmp_path, key):
    path, receipt = archive(periods, tmp_path, [reading(periods)])
    receipt[key] += 1
    with pytest.raises(ValueError):
        periods.decode(path, receipt)


@pytest.mark.parametrize("bad", ["trigger", "short", "backward", "step", "version", "hidden", "same", "kernel"])
def test_replay_rejects_inconsistent_timelines_and_revisions(periods, tmp_path, bad):
    row = reading(periods, 1)
    if bad == "trigger":
        row["regular"] = False
    elif bad == "short":
        row["outer_ns"][2] -= 2_000_000
    elif bad == "backward":
        row["outer"][0][0] += 1
        row["outer"][0][6] += 1
    elif bad == "step":
        row["last"]["steps"] += 1
    elif bad == "version":
        row["outer"][1][2] += 10
    elif bad == "hidden":
        row["skip"] = "inactive"
    elif bad == "same":
        row["same"] = False
    elif bad == "kernel":
        row["kernel"]["managed_app:app"][1] = -1
    path, receipt = archive(periods, tmp_path, [reading(periods), row])
    with pytest.raises(ValueError):
        periods.decode(path, receipt)


def test_incomplete_fixed_dumps_cannot_hide_over_budget_queues(periods, tmp_path):
    partial = reading(periods, 1)
    partial.update(last=None, same=False)
    partial["kernel"]["managed_app:engine"][4] = 300000
    raced = reading(periods, 2)
    raced["raced"] = 1
    busy = reading(periods, 3)
    skip = {"skip": "contended", "time": busy["time_ns"][0], "tick": 3,
            "outer": [None, None], "outer_ns": busy["outer_ns"]}
    path, receipt = archive(periods, tmp_path, [reading(periods), partial, raced, skip])
    rows, stats = periods.decode(path, receipt)
    assert len(rows) == 1
    assert stats["contended"] == stats["second_contended"] == stats["socket_state_races"] == stats["counterexamples"] == 1


def test_old_periodic_diagnosis_distinguishes_changes_already_seen_before_kernel(periods):
    survey = periods.analysis
    row = survey.observation(reading(periods), 1, 0)
    row["changes"] = {"versions": [1, 23, 1, 1, 0]}
    row["last"]["tls"]["version"] += 1
    row["last"]["engine"]["version"] += 2
    row["stable"] = False
    summary = periods.diagnosis([row], 0, 20)
    assert summary["private_backlog"] == 1 and not summary["stable_backlog"]
    assert summary["pre_kernel_changed"] == summary["after_copy_changed"] == 1
    assert summary["changed_by_role"]["tls"] == summary["changed_by_role"]["engine"] == 1
    assert summary["changed_by_role"]["quic"] == 0
    assert summary["phase_median_ns"]["kernel"] == 1


def test_independent_witnesses_and_original_failures_are_kept_separate(periods):
    report = importlib.import_module("summarize_http3_periodic")
    trials = {k: {"checks": {"joint_measurement": False, "queue_delivery": True},
                  "failed_checks": ["joint_measurement"]} for k in report.LONG}
    for k in report.FIXED:
        trials[k]["periodic"] = {"failed_checks": []}
    result = report.decisions(trials, {"matched": True})
    assert result["original_periodic"] == "FAIL" and result["fixed_periodic"] == "PASS"
    assert result["release"] == "BLOCKED" and not result["go_enabled_by_default"]
    trials["fixed"]["periodic"]["failed_checks"].append("all_windows")
    assert report.decisions(trials, {"matched": True})["fixed_periodic"] == "FAIL"
    trials["fixed"]["periodic"]["failed_checks"].clear()
    trials["fixed"]["failed_checks"].append("queue_delivery")
    assert report.decisions(trials, {"matched": True})["sustained_other_checks"] == "FAIL"
    assert report.decisions(trials, {"matched": False})["fixed_periodic"] == "FAIL"


def test_do_not_pool_partial_witnesses_or_pick_the_best_phase(periods):
    report = importlib.import_module("summarize_http3_periodic")
    x = {"witnesses": [2]*6, "paired": [1]*6}
    measured = {"private_backlog_per_bin": [3]*6, "valid": True, "covered": True, "fully_paired_samples": 6}
    assert report.whole_coverage(measured, x, x)
    assert not report.whole_coverage(measured, x, x | {"paired": [2]*6})
    missing = x | {"witnesses": [2, 2, 2, 2, 0, 2], "paired": [0, 0, 0, 0, 0, 1]}
    assert not report.whole_coverage(measured, missing, missing)
    assert not report.whole_coverage(measured | {"covered": False}, x, x)


def test_guest_cost_includes_the_reader_and_separates_server_processes(periods):
    def point(time, tick):
        return {"monotonic_s": time, "usage_us": tick*1_000_000, "vm_total_ticks": tick*400, "vm_idle_ticks": tick*200}

    def sample(time):
        return {"elapsed_s": time, "roles": {"engine": [{"cpu_ticks": 10*time}], "app": [{"cpu_ticks": 20*time}]}}

    pulses = [point(k, k) for k in (100, 102, 104, 106, 108, 110)]
    resources = [sample(k) for k in range(11)]
    estimate = periods.cost(pulses, resources, [], 100, 2, 10, 100)
    assert estimate["guest_cpu_cores"] == 1 and estimate["server_cpu_cores"] == 0.3
    assert estimate["guest_window_s"] == 6 and estimate["server_window_s"] == 7
    assert estimate["vm_idle_percent"] == 50 and estimate["shorts"]["h2"]["p95"] is None
    pulses[2]["usage_us"] = 0
    with pytest.raises(ValueError):
        periods.cost(pulses, resources, [], 100, 2, 10, 100)


def test_repeated_control_is_retained_in_the_match_and_cannot_erase_first_failure(periods, tmp_path):
    report = importlib.import_module("summarize_http3_periodic")
    for k in report.LONG:
        (tmp_path/k).mkdir()
        (tmp_path/(k+"-smoke")).mkdir()
    (tmp_path/"control-2").mkdir()
    names = report.guest_names(tmp_path)
    assert names[-6:] == ["control", "control-2", "original", "optimized", "fixed", "original-fixed"]
    assert report.profile_for("control-2") == ("control", True)
    assert report.profile_for("original-fixed-smoke-2") == ("original-fixed", False)
    assert report.profile_for("original-fixed-2") == ("original-fixed", True)
    (tmp_path/"optimized-3").mkdir()
    with pytest.raises(ValueError):
        report.guest_names(tmp_path)


def test_optimized_return_follows_the_reference_repeat_and_requires_the_same_profile(periods, tmp_path):
    report = importlib.import_module("summarize_http3_periodic")
    for k in report.LONG:
        (tmp_path/k).mkdir()
        (tmp_path/(k+"-smoke")).mkdir()
    arm = tmp_path/"fixed-return"
    arm.mkdir()
    with pytest.raises(ValueError):
        report.guest_names(tmp_path)
    (tmp_path/"original-fixed-2").mkdir()
    assert report.guest_names(tmp_path)[-4:] == ["fixed", "original-fixed", "original-fixed-2", "fixed-return"]
    assert report.profile_for(arm.name) == ("fixed", True)
    (arm/"run.json").write_text('{"queue_changes": {"fast": false}}')
    with pytest.raises(ValueError, match="incorrect observer"):
        report.replay(arm)
    (tmp_path/"fixed-return-2").mkdir()
    assert report.guest_names(tmp_path)[-2:] == ["fixed-return", "fixed-return-2"]
    assert report.profile_for("fixed-return-2") == ("fixed", True)
    (tmp_path/"fixed-return-3").mkdir()
    with pytest.raises(ValueError):
        report.guest_names(tmp_path)


def test_failed_return_cannot_be_pooled_with_the_earlier_fixed_profile(periods):
    report = importlib.import_module("summarize_http3_periodic")
    trials = {k: {"checks": {"joint_measurement": False}, "failed_checks": ["joint_measurement"]}
              for k in (*report.LONG, "original-fixed-2", "fixed-return", "fixed-return-2")}
    for k in (*report.FIXED, "original-fixed-2", "fixed-return", "fixed-return-2"):
        trials[k]["periodic"] = {"failed_checks": []}
    trials["fixed-return"]["periodic"]["failed_checks"] = ["all_windows"]
    trials["fixed-return"]["failed_checks"].append("measurement_clean")
    result = report.decisions(trials, {"matched": True})
    assert result["fixed_periodic"] == result["sustained_other_checks"] == "FAIL"
    assert result["release"] == "BLOCKED" and result["go_enabled_by_default"] is False


def test_warmup_misses_use_actual_wake_and_include_only_pending_slots(periods):
    def worker(lane, start, end):
        return {"lane": lane, "op": "short", "outcome": "ok", "dispatch_ns": {"start": start, "end": end}}

    missed = {"lane": "h3", "op": "short", "outcome": "client_queue_full", "dispatch_ns": {"wake": 10, "due": 9}}
    events = [worker("h3", 2, 11), worker("h3", 8, 10), worker("h2", 10, 12), worker("h2", 11, 14), missed]
    assert periods.open_at_miss(events, missed) == [events[0], events[2]]


def test_miss_context_measures_vm_scheduler_wait_separately_from_timer_lateness(periods):
    when = 2_000_000_000
    one = [when-800_000_000, 15, 5, 7, 15, 20]
    two = [when+100_000_000, 3_000_000, 900005, 700007, 200015, 700020]
    timers = [[when-1, 5000], [when+2, 50000], [when+2_000_000_000, 123456789]]
    result = periods.timer_context(when, [one, two], timers, timers)
    assert result["max_lateness_ms"] == {"guest": 3, "host": 0.05, "engine_loop": 0.05}
    assert result["engine_cpu_ms"] == 0.9 and result["engine_wait_ms"] == 0.7


def test_receipt_hides_the_name_and_verifies_every_original_byte(periods):
    import hashlib

    public = importlib.import_module("http3_periodic_receipt")
    certificate = {"hostname": "lab.localhost", "leaf": "certificate-fingerprint", "trust": "system"}
    data = {"certificate": certificate, "samples": [{"bytes": 4532}], "status": "collected"}
    raw = (json.dumps(data, sort_keys=True, indent=2)+"\n").encode()
    encoded = public.export(raw)
    assert b"lab.localhost" not in encoded
    copy = json.loads(encoded)
    assert copy["source_run_sha256"] == hashlib.sha256(raw).hexdigest()
    assert copy["samples"] == data["samples"] and copy["certificate"]["leaf"] == certificate["leaf"]
    assert public.verified(copy, certificate) and public.verified(data, certificate)
    assert not public.verified(copy, certificate | {"hostname": "another.localhost"})
    assert not public.verified(copy | {"status": "modified"}, certificate)
    assert not public.verified(copy | {"certificate": data["certificate"]}, certificate)
    with pytest.raises(ValueError):
        public.export(encoded)
    with pytest.raises(ValueError):
        public.export(raw+b" ")
    with pytest.raises(ValueError):
        public.export(public.encode(data | {"copy": certificate["hostname"]}))


ARCHIVE = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-28-http3-periodic-p04"


def test_confirmation_retains_the_complete_pre_maintenance_comparison():
    report = json.loads(ARCHIVE.with_suffix(".json").read_bytes())
    assert report["order"][10:] == ["fixed", "original-fixed", "original-fixed-2", "fixed-return"]
    # Pin the first twelve replays, including every guest digest. The confirmation
    # comparison uses the latest attempt for each arm and changes by design.
    original = {key: report[key] for key in ("observer_comparison", "historical")}
    original["order"] = report["order"][:12]
    for key in ("trials", "failed_checks_by_guest"):
        original[key] = {name: report[key][name] for name in original["order"]}
    encoded = json.dumps(original, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    assert hashlib.sha256(encoded).hexdigest() == "211d2f0958c7f32723fb7e2d2549b4d88b4bb827666c234831ab77358e890631"
    check = report["confirmation"]
    assert check["profiles"] == {
        "control": "control-2", "original": "original", "optimized": "optimized",
        "fixed": "fixed-return", "original-fixed": "original-fixed-2",
    }
    assert check["release"] == "BLOCKED" and check["go_enabled_by_default"] is False
    assert check["original_periodic"] == "FAIL"
    assert check["fixed_periodic"] == check["sustained_other_checks"] == "PASS"
    for guest, offered in (("original-fixed-2", 65459), ("fixed-return", 65565)):
        trial = report["trials"][guest]
        assert report["failed_checks_by_guest"][guest] == ["joint_measurement"]
        assert trial["offered"]["measured"]["ok"] == trial["offered"]["measured"]["offered"] == offered
        assert trial["outcomes"]["all_unexpected"] == trial["cost"]["misses"]["count"] == 0
    last = report["trials"]["fixed-return"]["joint"]["sustained"]["measurement"]
    assert last["private_backlog_per_bin"] == [0, 0, 0, 0, 0, 1]
    assert last["fully_paired_samples"] == 0
    assert last["witness"]["adapter"]["unmatched_edge_app"] == [4, 0]


def test_archived_periodic_profiles_are_distinct_and_reproducible(periods):
    study = importlib.import_module("summarize_http3_periodic")
    root = ARCHIVE
    report = json.loads(root.with_suffix(".json").read_text())
    assert report["release"] == "BLOCKED" and report["go_enabled_by_default"] is False
    assert report["experiment"] == report["original_periodic"] == report["sustained_other_checks"] == "FAIL"
    assert report["fixed_periodic"] == "PASS" and all(report["matched"].values())
    assert report["order"] == study.guest_names(root)
    assert len(report["order"]) == 14
    reference = study.read(root.parent/study.study.PRIOR)["trials"]["on-1"]["certificate"]
    total = 0
    for name in report["order"]:
        row = report["trials"][name]
        guest = root/name
        record = json.loads((guest/"run.json").read_text())
        assert "hostname" not in record["certificate"] and row["certificate"] == record["certificate"]
        assert "hostname_sha256" in row["certificate"]
        assert study.receipt.verified(record, reference)
        assert row["source_run_sha256"] == record["source_run_sha256"]
        hashes = row["raw_file_sha256"]
        assert set(hashes) == {p.name for p in guest.iterdir()}
        for path in guest.iterdir():
            assert path.is_file() and not path.is_symlink()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == hashes[path.name]
            total += 1
    assert total == 529 + 2*45
    trials = report["trials"]
    assert trials["control"]["cost"]["misses"]["count"] == 1
    assert trials["control-2"]["cost"]["misses"]["count"] == 0
    assert trials["fixed"]["failed_checks"] == ["joint_measurement"]
    assert trials["original-smoke"]["failed_checks"] == ["event_coverage"]
    assert trials["original-smoke-2"]["failed_checks"] == []
    last = trials["original-fixed"]
    assert last["outcomes"]["all_unexpected"] == last["cost"]["misses"]["count"] == 17
    assert len(last["cost"]["misses"]["examples"]) == 17
    assert all(not item["sent"] for item in last["cost"]["misses"]["examples"])
    assert all(not trials[key]["checks"]["joint_measurement"] for key in study.LONG)
    for key in (*study.FIXED, "original-fixed-2", "fixed-return"):
        result = trials[key]["periodic"]
        assert result["failed_checks"] == []
        assert min(result["independent"]["witnesses"]) > 0
        assert sum(result["independent"]["paired"]) > 0
        assert min(result["sensitivity"]["exclude_within_5ms"]["witnesses"]) > 0
        assert result["paired_widths"]["wide_phases_covering_every_window"] == 0
