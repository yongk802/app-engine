"""A negative result, absent sample or partial replay cannot turn a profile green."""
import importlib
from pathlib import Path

import pytest


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("summarize_http3_backpressure")


def duplex():
    window = {"peak": 32768, "outstanding": 16419, "sent": 65571, "waits": 4, "state": "streaming"}
    return [
        dict(protocol=proto, action=action, outcome="ok", peer_ok=True, recovery_ok=True,
             paused_ms=801, peer_ms=31, producer_first=window.copy(), producer_last=window.copy(),
             upload_first_bytes=102400, upload_last_bytes=102400,
             **({"verified_upload_bytes": 6291456, "verified_sse_wire_bytes": 13114490}
                if action == "resume" else {"upload_cancel_ms": 3, "download_cancel_ms": 8}))
        for proto in (2, 3) for action in ("resume", "cancel")
    ]


@pytest.mark.parametrize("broken", [
    "advances", "peak", "peer", "waiting", "truncated", "upload", "repeat", "cancel", "empty",
])
def test_duplex_needs_all_four_integrity_and_liveness_results(proof, broken):
    rows = duplex()
    assert proof.duplex_ok(rows)
    if broken == "advances":
        rows[0]["producer_last"]["sent"] += 1
    elif broken == "peak":
        rows[2]["producer_last"]["peak"] += 1
    elif broken == "peer":
        rows[3]["peer_ok"] = False
    elif broken == "waiting":
        rows[1]["producer_first"]["waits"] = 0
    elif broken == "truncated":
        rows[0]["verified_sse_wire_bytes"] -= 1
    elif broken == "upload":
        rows[1]["upload_last_bytes"] += 1
    elif broken == "repeat":
        rows[-1] = rows[1]
    elif broken == "cancel":
        del rows[1]["upload_cancel_ms"]
    else:
        rows.clear()
    assert not proof.duplex_ok(rows)


def test_producer_accounting_checks_conservation_teardown_and_active_limit(proof):
    counters = {"active": 0, "peak_active": 64, "peak_waiting": 64, "waiting": 0,
                    "opened": 76, "closed": 76, "live_bytes": 0, "peak_bytes": 32768 * 64,
                    "peak_owner_bytes": 32768, "sent_bytes": 5406720, "returned_bytes": 5242880,
                    "retired_bytes": 163840}
    assert proof.producer_ok(counters)
    for key in ("active", "waiting", "peak_active", "opened", "closed", "peak_waiting", "live_bytes",
                "peak_bytes", "peak_owner_bytes", "returned_bytes", "sent_bytes", "retired_bytes"):
        assert not proof.producer_ok({**counters, key: counters[key] + 1}), key


def test_hold64_refusals_are_all_accounted_for(proof):
    record = {"held_h2": 32, "held_h3": 32, "refused_status": 503, "upstream_cancelled": 64,
                  "identities_recovered": 4, "producer_peak_bytes": 32768, "producer_waits": 256,
                  "drain_edge_busy": 2, "drain_identity_busy": 1, "drain_producer_busy": 1,
                  "batch_observed_ms": 2100, "outcome": "ok"}
    assert proof.saturation_ok([record], edge_refused=4, producer_refused=1)
    assert not proof.saturation_ok([], edge_refused=4, producer_refused=1)
    assert not proof.saturation_ok([record], edge_refused=5, producer_refused=1)
    assert not proof.saturation_ok([record], edge_refused=4, producer_refused=0)
    for key, wrong in (("held_h3", 31), ("identities_recovered", 3), ("upstream_cancelled", 63),
                       ("outcome", "failed"), ("drain_identity_busy", -1), ("refused_status", 429)):
        assert not proof.saturation_ok([{**record, key: wrong}], edge_refused=4, producer_refused=1)


def test_account_empty_preconfiguration_samples_without_hiding_payload(proof):
    socket = {"transmit_limit_bytes": 32768, "receive_limit_bytes": 32768,
                  "transmit_unsent_bytes": 3, "transmit_queue_bytes": 10, "receive_queue_bytes": 2}
    idle = {"transmit_limit_bytes": 2626560, "receive_limit_bytes": 131072,
                "transmit_unsent_bytes": 0, "transmit_queue_bytes": 0, "receive_queue_bytes": 0}
    rows = [{"socket_memory": {name: [socket, socket] for name in proof.SIDES}}]
    rows[0]["socket_memory"]["managed_app:engine"].append(idle)
    assert proof.sockets_ok(proof.socket_peaks(rows))
    actual = proof.socket_peaks(rows)["managed_app:engine"]
    assert actual["empty_outside_limits"] == 1
    assert actual["peak_unsent_total"] == 6 and actual["peak_unsent_single"] == 3
    idle["transmit_queue_bytes"] = 1
    assert not proof.sockets_ok(proof.socket_peaks(rows))
    idle["transmit_queue_bytes"] = 0
    socket["transmit_unsent_bytes"] = 262145
    assert not proof.sockets_ok(proof.socket_peaks(rows))
    assert not proof.sockets_ok(proof.socket_peaks([]))


def test_short_or_partial_workload_is_insufficient_for_a_long_run(proof):
    short = {"measure_s": 30, "warmup_s": 2, "sample_s": 0.5}
    assert not proof.full_duration_ok(short, {"status": "insufficient_duration"}, {})
    full = {"measure_s": 1800, "warmup_s": 300, "sample_s": 5}
    lanes = {lane: {"short": {"offered": 18000}, "upload": {"offered": 360},
                    "sse": {"offered": 14400}, "observed_sse": {"peak": 8}}
             for lane in ("h2", "h3")}
    resources = {"first_samples": 60, "last_samples": 60, "measure_samples": 359,
                 "roles": {role: {"rss_gate_pass": True} for role in proof.ROLES}}
    assert proof.full_duration_ok(full, resources, lanes)
    assert not proof.full_duration_ok(short, resources, lanes)
    resources["roles"]["sum"]["rss_gate_pass"] = False
    assert not proof.full_duration_ok(full, resources, lanes)
    resources["roles"]["sum"]["rss_gate_pass"] = True
    lanes["h2"]["upload"]["offered"] -= 1
    assert not proof.full_duration_ok(full, resources, lanes)


def test_missing_runs_cannot_be_a_successful_comparison(proof, tmp_path):
    with pytest.raises(ValueError):
        proof.compare(tmp_path)


def test_one_missed_work_or_invalid_tls_session_survives_replay(proof):
    base = {"lane": "h3", "protocol": 3, "alpn": "h3", "group": "X25519MLKEM768", "op": "short",
            "start_s": 305.001, "status": 200, "outcome": "ok"}
    rows = [base, {**base, "outcome": "status", "status": 502, "start_s": 300.005},
            {**base, "outcome": "status", "status": 502, "start_s": 45},
            {**base, "outcome": "schedule_miss", "start_s": 306}]
    stats = proof.outcomes(rows, 300, 1800)
    assert stats["measured_ok"] == 1 and stats["measured_offered"] == 3
    assert stats["all_unexpected"] == 3 and stats["all_502"] == 2
    assert stats["all_502_within_10ms_of_boundary"] == 2
    assert stats["invalid_successes"] == 0
    for field in ("alpn", "protocol", "group", "status"):
        assert proof.outcomes([{**base, field: 0}], 300, 1800)["invalid_successes"] == 1


def test_unsupported_or_missing_drop_evidence_is_distinct_from_low_loss(proof):
    dropped = {"datagrams": 201, "injected_drops": 1, "injected_loss_percent": 100 / 201}
    quiet = {"datagrams": 83, "injected_drops": 0, "injected_loss_percent": 0}
    phase = {name: dropped for name in proof.DIRECTIONS}
    assert proof.loss_ok(phase, sustained=True)
    assert not proof.loss_ok({}, sustained=True)
    assert not proof.loss_ok({"client_to_server": dropped}, sustained=True)
    assert not proof.loss_ok(dict.fromkeys(proof.DIRECTIONS, quiet), sustained=True)
    assert proof.loss_ok(dict.fromkeys(proof.DIRECTIONS, quiet), sustained=False)
    assert not proof.loss_ok({k: {**dropped, "injected_drops": 2} for k in proof.DIRECTIONS}, sustained=True)


def test_no_silent_omission_of_control_failures_or_incomplete_drain(proof):
    assert not proof.all_drained({}, {"tls", "quic"})
    assert not proof.all_drained({"tls": {"one": 0}}, {"tls", "quic"})
    assert not proof.all_drained({"tls": {"one": 0}, "quic": {"one": 1}}, {"tls", "quic"})
    assert proof.all_drained({"tls": {}, "quic": {"one": 0}}, {"tls", "quic"})


def test_same_code_and_full_window_required_for_comparison(proof):
    receipt = {"edge_sha256": "A", "client_sha256": "B", "fixture_sha256": "D",
               "credit_fixture_sha256": {"credited_app.py": "E", "http3_backpressure.py": "F"},
               "environment": {"declared_vm": {"LAB_REVISION": "C"}},
               "checks": {**dict.fromkeys(proof.BASE_CHECKS, True), "edge_credits": True, "producer_bytes": True, "managed_duplex": True,
                          "no_private_failures": True, "early_expiry": True, "no_refusals": True,
                          "sustained_rss_and_offered_work": True}}
    assert proof.same_code([receipt, receipt])
    for key in ("client_sha256", "edge_sha256", "fixture_sha256"):
        assert not proof.same_code([receipt, {**receipt, key: "different"}])
    assert not proof.same_code([receipt, {**receipt, "credit_fixture_sha256": {"credited_app.py": "other"}}])
    plain = {k: v for k, v in receipt.items() if k != "credit_fixture_sha256"}
    assert not proof.same_code([receipt, plain])
    assert proof.same_code([receipt, receipt], rollback=plain)
    assert not proof.same_code([receipt, receipt], rollback={**plain, "fixture_sha256": "other"})
    assert not proof.same_code([receipt, receipt], rollback=receipt)
    assert proof.selected_trial_ok(receipt, full=True)
    assert not proof.selected_trial_ok(receipt, full=False)
    for key in tuple(receipt["checks"]):
        partial = {"checks": {n: v for n, v in receipt["checks"].items() if n != key}}
        assert not proof.selected_trial_ok(partial, full=True)
    receipt["checks"]["completed_with_verified_tls"] = False
    assert not proof.selected_trial_ok(receipt, full=True)


@pytest.mark.parametrize("trial", ["", "api", "../escape", "auto"])
def test_runner_refuses_unselected_profiles_before_any_external_work(monkeypatch, trial):
    import shutil
    import subprocess

    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("POSIX lab wrapper")
    runner = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab" / "run_pressure.sh"
    monkeypatch.setenv("PATH", "")
    result = subprocess.run([shell, str(runner), trial], capture_output=True, text=True, check=False)
    assert result.returncode == 2 and "select" in result.stderr


def test_lab_heartbeat_records_only_numeric_pressure_counters(tmp_path, monkeypatch):
    lab = Path(__file__).resolve().parents[1] / "scripts" / "http3-buffer-lab"
    monkeypatch.syspath_prepend(str(lab))
    observer = importlib.import_module("pressure_heartbeat")
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "stat").write_text("cpu  5 1 4 90 3 0 2 0 0 0\ncpu0 4 9 8\n")
    (proc / "meminfo").write_text("MemTotal: 5555 kB\nMemAvailable: 4096 kB\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 888\nthrottled_usec 33\n")
    (tmp_path / "memory.current").write_text("4321\n")
    (tmp_path / "memory.events").write_text("oom_kill 0\n")
    (tmp_path / "io.stat").write_text("1:2 rbytes=10 wbytes=20 ios=2\n2:3 rbytes=3 wbytes=15\n")
    (proc / "50").mkdir()
    (proc / "50" / "comm").write_text("edge\n")
    (proc / "50" / "status").write_text("PPid:\t37\n")
    (proc / "37").mkdir()
    (proc / "37" / "schedstat").write_text("777 32 20\n")
    sample = observer.sample(proc, tmp_path)
    assert (sample["usage_us"], sample["throttled_us"]) == (888, 33)
    assert (sample["vm_total_ticks"], sample["vm_idle_ticks"], sample["vm_iowait_ticks"]) == (105, 90, 3)
    assert sample["vm_available_bytes"] == 4096 * 1024
    assert (sample["read_bytes"], sample["written_bytes"]) == (13, 35)
    assert sample["engine_run_ns"] == 777 and sample["engine_runnable_wait_ns"] == 32
    assert all(type(v) in (float, int) for v in sample.values())
    (proc / "37" / "schedstat").unlink()
    assert "engine_run_ns" not in observer.sample(proc, tmp_path)


def test_provider_coverage_needs_both_ends_of_each_sustained_trace(proof):
    values = {name: {"first_s": 0.1, "last_s": 2100.1, "rows": 8300, "max_gap_s": 0.5}
              for name in ("quic", "tls", "asyncio_ssl")}
    assert proof.coverage_ok(values, 2100)
    values["tls"]["max_gap_s"] = 5.01
    assert not proof.coverage_ok(values, 2100)
    values["tls"]["max_gap_s"] = 0.5
    values["tls"]["last_s"] = 185.5
    assert not proof.coverage_ok(values, 2100)
    del values["tls"]
    assert not proof.coverage_ok(values, 2100)


def test_interrupted_experiment_is_always_diagnostic(proof):
    with pytest.raises(ValueError):
        proof.interrupted(None, {"status": "collected"})
    assert not proof.selected_trial_ok({"checks": {"provider_coverage": False}}, full=True)


def test_cancellation_requires_per_request_context_and_preserves_other_failures(proof):
    c = {"engine_502": 0, "backhaul_timeout": 0, "backhaul_other": 0, "backhaul_eof": 0,
         "backhaul_no_address": 0, "backhaul_reset": 0, "backhaul_cancel": 0,
         "backhaul_cancelled_uploads": 2, "backhaul_cancelled_uploads_wrapped": 1}
    assert proof.private_hop_ok(c)
    for key in ("backhaul_timeout", "backhaul_cancel", "backhaul_cancelled_uploads", "backhaul_other"):
        assert not proof.private_hop_ok({**c, key: c[key] + 1})
    del c["backhaul_cancelled_uploads"]
    assert not proof.private_hop_ok(c)
