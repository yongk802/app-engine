"""Keep every queue or observation failure visible in saved P04 evidence."""
import copy
import importlib
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("http3_queue_accounting")


def snapshot(audit):
    q = audit.q
    data = {
        "steps": 4, "versions": [1, 1201, 0, 1, 0], "managed": 0, "app_steps": 2,
        "opens": [1, 0, 1, 0], "peak": [2100, 2100], "unmatched": [0, 0],
        "gauges": [[0]*7 for _ in q.NAMES], "slots": [[3, 0, 0, 1200, 0, 0, 0]],
    }
    data["gauges"][2] = [1200, 1200, 1, 1200, 0, 1200, 1200]
    data["gauges"][q.INDEX["stream_send_total"]] = [900, 900, 1, 900, 0, 900, 900]
    return data


def test_screen_keeps_aliases_disjoint_and_propagates_real_counterexamples(audit):
    data = snapshot(audit)
    assert audit.validate(data) == (2100, 2100)
    assert not audit.excess(data)
    data["peak"][1] = 262145
    assert audit.excess(data)
    data["peak"][1] = 2100
    data["gauges"][2][-1] = 32769
    assert audit.excess(data)


@pytest.mark.parametrize(("key", "index"), [("versions", 3), ("slots", 0), ("peak", 1),
                                          ("opens", 0), ("unmatched", 1), ("gauges", 2)])
def test_rejects_false_revisions_missing_owners_and_lost_bytes(audit, key, index):
    data = snapshot(audit)
    if key == "gauges":
        data[key][index][4] += 1
    elif key == "slots":
        data[key][index][3] -= 1
    else:
        data[key][index] = 1 if key == "unmatched" else 0
    with pytest.raises(ValueError):
        audit.validate(data)


def test_stable_legacy_fence_compares_all_live_bytes_and_slot_tags_are_absent(audit):
    data = snapshot(audit)
    row = audit.legacy(data)
    assert audit.aligned(row, data)
    row["adapter"]["workers"] = [1, 200, 300]
    assert audit.aligned(row, data)
    row["quic"]["bytes"]["stream_send_total"][0] -= 1
    assert not audit.aligned(row, data)
    row = audit.legacy(data)
    row["adapter"]["versions"][1] -= 1
    assert not audit.aligned(row, data)


def test_rejects_reset_or_two_values_for_one_step(audit):
    data = snapshot(audit)
    changed = copy.deepcopy(data)
    changed["gauges"][2][5] += 1
    assert audit.follows(data, data)
    assert not audit.follows(data, changed)
    changed["steps"] += 1
    changed["versions"][1] -= 1
    assert not audit.follows(data, changed)


def test_http1_health_preflight_must_not_enter_a_measured_interval(audit):
    data = snapshot(audit)
    data["slots"][0][0] = 1
    with pytest.raises(ValueError):
        audit.validate(data)
    assert audit.validate(data, preflight=True) == (2100, 2100)


def test_exact_tcp_is_a_separate_witness_and_requires_an_unchanged_bracket(audit):
    data = snapshot(audit)
    record = [1, 5000, 3456, 0, 0, 0]
    event = {"sequence": 1, "time_ns": [10, 12, 15, 18], "kernel": [record]*3, "delivered": 1544,
             "state": data, "end": 4, "same": True}
    assert audit.classify(event) == ("ok", "paired")
    assert audit.classify(event | {"end": 9, "same": False}) == ("ok", "moving")
    assert audit.classify(event | {"end": None, "same": False}) == ("ok", "contended")
    assert audit.classify(event | {"delivered": 0}) == ("disagree", "rejected")
    with pytest.raises(ValueError):
        audit.classify(event | {"end": 9})
    empty = [1, 1544, 0, 0, 4, 0]
    assert audit.classify(event | {"kernel": [empty]*3}) == ("ok", "inactive")
    data["slots"][0][0] = 0
    data["unmatched"] = [0, 1]
    data["opens"] = [0, 0, 1, 0]
    assert audit.classify(event) == ("ok", "unpaired")


def test_calibration_fails_for_zero_or_divergent_values(audit):
    def item(vals):
        return {"receive_queue_bytes": vals[2], "transmit_unsent_bytes": vals[3],
                "transmit_queue_bytes": vals[4]}

    rx, tx = [1, 10, 10, 0, 0, 0], [1, 0, 0, 5, 5, 5]
    data = {"full": {"public_tcp:edge": [item(rx)], "public_tcp:client": [item(tx)],
                     "public_udp:edge": [{"receive_allocated_bytes": 1024}]},
            "exact": {"edge": [rx]*3, "client": [tx]*3}}
    assert audit.calibrated(data)
    data["full"]["public_tcp:edge"][0]["receive_queue_bytes"] -= 1
    assert not audit.calibrated(data)
    rx[1] = rx[2] = 0
    data["full"]["public_tcp:edge"][0] = item(rx)
    assert not audit.calibrated(data)


def test_independent_meter_catches_a_missing_short_lived_change(audit):
    data = snapshot(audit)
    reports = {}
    for role, fields in audit.q.DOMAINS.items():
        reports[role] = {}
        for key in fields:
            n, _, changes, _, _, peak, owner = data["gauges"][audit.q.INDEX[key]]
            reports[role][key] = {
                "live_bytes": n, "changes": changes, "window_peak_bytes": peak,
                "window_owner_peak_bytes": owner,
            }
    rows = [{"kind": "buffer", "provider": role, "gauges": fields} for role, fields in reports.items()]
    assert audit.providers(rows, data)["disagreements"] == []
    reports["quic"]["stream_send_total"]["changes"] += 1
    assert audit.providers(rows, data)["disagreements"] == ["stream_send_total"]
    del reports["tls"]["h2_data_handler"]
    assert "h2_data_handler" in audit.providers(rows, data)["disagreements"]


def test_lost_event_or_missing_bin_cannot_pass(audit):
    measured = {"witnesses": [2, 2, 2, 2, 2, 2], "paired": [0, 1, 0, 0, 0, 0],
                "first_s": 300.1, "last_s": 2099.8, "max_gap_s": 0.25}
    assert audit.enough(measured, 300, 1800)
    assert not audit.enough(measured | {"witnesses": [8, 8, 0, 8, 8, 8]}, 300, 1800)
    assert not audit.enough(measured | {"paired": [0]*6}, 300, 1800)
    assert not audit.enough(measured | {"max_gap_s": 7}, 300, 1800)


def test_conservation_checks_every_callback_and_does_not_ignore_probe_failures(audit):
    data = snapshot(audit)
    data["gauges"][audit.q.INDEX["managed_read_queue"]] = [0, 0, 4, 21, 21, 15, 15]
    probe = {
        "connections": 2, "received": 15, "remainder": 6, "removed": 19, "retired": 2, "live_owners": 0,
        "callbacks": 3, "events": 2, "capped": 0, "period_ns": 100000000, "max_unread": 18, "failures": {},
        "conservation": {"before": {"ok": 2, "moving": 1}, "after": {"ok": 3}},
    }
    assert audit.conserved(probe, data, 2, 2)
    assert not audit.conserved(probe | {"received": 16}, data, 2, 2)
    assert not audit.conserved(probe | {"callbacks": 4}, data, 2, 2)
    assert not audit.conserved(probe | {"failures": {"ValueError": 1}}, data, 2, 2)
    assert not audit.conserved(probe, data, 3, 2)
    probe["conservation"]["before"] = {"ok": 2, "disagree": 1}
    assert not audit.conserved(probe, data, 2, 2)


def test_timeline_handles_overlap_but_never_allows_a_late_old_reading(audit):
    data = snapshot(audit)
    later = copy.deepcopy(data)
    later["versions"][0] += 1
    later["steps"] += 1
    stamps = [(4, 10, 12, data), (5, 11, 15, later)]
    assert audit.ordered(stamps, later)
    assert not audit.ordered([*stamps, (4, 16, 18, None)], later)
    assert not audit.ordered([*stamps, (6, 16, 18, None)], later)


def test_credits_match_independent_teardown_including_cancellation(audit):
    data = snapshot(audit)
    data["opens"] = [5, 5, 4, 4]
    data["slots"] = []
    data["gauges"][0] = [0, 0, 2, 1000, 1000, 1000, 1000]
    data["gauges"][2] = [0, 0, 2, 1200, 1200, 1200, 1200]
    data["versions"][1] = 1200+1000+8
    app = {"opened": 4, "closed": 4, "sent_bytes": 1200, "returned_bytes": 1000, "retired_bytes": 200,
           "peak_bytes": 1200, "peak_owner_bytes": 1200}
    edge = {"opened": 5, "closed": 5, "peak_upload_outstanding_bytes": 1000}
    assert audit.credited(app, edge, data)
    assert not audit.credited(app | {"retired_bytes": 0}, edge, data)
    assert not audit.credited(app, edge | {"closed": 4}, data)


def test_all_stable_fences_are_checked_and_contention_cannot_erase_a_mismatch(audit):
    data = snapshot(audit)
    before = audit.legacy(data)
    row = {"first": before, "last": before, "stable": True, "time_ns": [10, 11, 12, 13], "changes": data}
    assert audit.fences([row], [])[0]["aligned"] == 1
    middle = copy.deepcopy(data)
    middle["gauges"][audit.q.INDEX["stream_send_total"]][1] -= 1
    result, valid = audit.fences([row | {"changes": middle}, row | {"changes": None}], [])
    assert not valid and result["contended"] == 1 and result["mismatches"] == 1
    assert not audit.fences([row | {"changes": None}], [])[1]


def test_schedule_is_from_the_unchanged_guest_clock(audit):
    sample = {"time_ns": [3004000000], "elapsed_s": 2.004}
    assert audit.origin([sample]) == 1000000000
    with pytest.raises(ValueError):
        audit.origin([sample, {**sample, "elapsed_s": 2.1}])


def test_saved_smoke_requires_all_changed_queues_and_disabled_rollback(audit):
    report = importlib.import_module("summarize_http3_queue_changes")
    root = SCRIPTS.parent/"benchmarks/results/2026-12-27-http3-queue-changes"
    before = report.replay(root/"control-smoke", changed=False, full=False)
    after = report.replay(root/"events-smoke", changed=True, full=False)
    assert not before["failed_checks"] and not after["failed_checks"]
    assert before["checks"]["observer_absent"]
    receipt = after["queue_changes"]
    assert receipt["terminal"]["steps"] == 960769
    assert receipt["providers"]["disagreements"] == []
    assert receipt["measured"]["paired"] == [2]
    assert "joint_measurement" not in after["checks"]
    assert not report.qualifies({"events-smoke": after, "control-smoke": before}, {})


def test_new_evidence_cannot_erase_the_original_whole_socket_failure(audit):
    report = importlib.import_module("summarize_http3_queue_changes")
    trials = {key: {"failed_checks": [], "checks": {"joint_measurement": True}} for key in report.SERIES}
    assert report.qualifies(trials, {"sequential": True})
    trials["events"] = {"failed_checks": ["joint_measurement"],
                        "checks": {"joint_measurement": False, "event_coverage": True}}
    assert not report.qualifies(trials, {"sequential": True})


def test_saved_trials_retain_every_artifact_and_the_original_failure(audit):
    import hashlib
    import json

    directory = SCRIPTS.parent/"benchmarks/results"
    total = 0
    for study in ("queue-changes", "queue-survey"):
        folder = directory / ("2026-12-27-http3-"+study)
        receipt = json.loads(folder.with_suffix(".json").read_text())
        assert receipt["release"] == "BLOCKED" and receipt["go_enabled_by_default"] is False
        if study == "queue-changes":
            assert receipt["experiment"] == "FAIL"
            rows = receipt["trials"]
        else:
            assert receipt["independent_survey"] == "PASS" and receipt["original_experiment"] == "FAIL"
            rows = {k: receipt[k] for k in ("smoke", "sustained")}
            extra = rows["sustained"]["survey"]
            assert not extra["failed_checks"] and min(extra["sensitivity"]["exclude_within_5ms"]["paired"]) > 0
        assert {r.name for r in folder.iterdir()} == rows.keys()
        for name, row in rows.items():
            assert row["failed_checks"] == ([] if "smoke" in name else ["joint_measurement"])
            hashes = row["raw_file_sha256"]
            artifacts = list((folder/name).iterdir())
            assert {p.name for p in artifacts} == hashes.keys()
            for artifact in artifacts:
                assert artifact.is_file() and not artifact.is_symlink()
                assert hashlib.sha256(artifact.read_bytes()).hexdigest() == hashes[artifact.name]
            total += len(artifacts)
    assert total == 264
