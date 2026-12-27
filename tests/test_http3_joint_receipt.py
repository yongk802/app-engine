"""A replay must not turn independent maxima, missing rows or idle work into a P04 pass."""
import copy
import gzip
import importlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks/results/2026-12-27-http3-joint-memory"


@pytest.fixture
def account(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("http3_joint_accounting")


def pressure(name):
    with gzip.open(RAW / "pressure" / f"pressure-{name}-joint.jsonl.gz", "rt") as f:
        return list(map(json.loads, f))


def at_stall():
    return next(r for r in pressure("pipe") if r["stable"]
                and r["first"]["adapter"]["unmatched"] == [0, 0] and len(r["first"]["adapter"]["slots"]) == 8
                and sum(s[4] for s in r["first"]["adapter"]["slots"]) == 8 * 16384)


def test_maximum_is_per_exchange_across_live_directions(account):
    s = at_stall()["first"]
    s["adapter"]["slots"] = [[2, 32768, 0, 0, 0, 0, 8192],
                              [2, 0, 16384, 32768, 0, 3145728, 0]]
    result = account.adapter(s)
    assert result["charged_bytes"] == 81920
    assert result["largest_exchange_bytes"] == 49152
    assert result["app_argument_bytes"] == 3145728
    assert result["upload_receiver_bytes"] == 8192


def test_pressure_witness_is_one_actual_reading(account):
    rows = pressure("pipe")
    phase = account.analyze(rows, "pressure-pipe")
    assert phase["coincident_samples"] > 0
    assert phase["valid"] and phase["stable_active"] < phase["observations"]
    sample = phase["witness"]
    assert sample["adapter"]["pipe_bytes"] == 131072
    assert sample["adapter"]["charged_bytes"] == 524288
    assert sample["adapter"]["largest_exchange_bytes"] == 65536
    source = next(r for r in rows if r["sequence"] == sample["sequence"])
    assert source["stable"]
    assert sample["kernel"] == account.kernel(source)
    assert sample["providers"] == account.providers(source["first"])


def test_ack_only_is_activity_but_cannot_explain_unread_pending_bytes(account):
    row = at_stall()
    assert account.simultaneous(row) and account.private_backlog(row)
    for group in account.PRIVATE:
        row["kernel"][group][1:5] = [0, 8192, 0, 0]
    assert account.simultaneous(row) and not account.private_backlog(row)
    assert not account.useful(row, "pressure-pipe")


def test_pairing_is_stricter_than_seeing_private_queues(account):
    row = at_stall()
    for snapshot in (row["first"], row["last"]):
        snapshot["adapter"]["unmatched"] = [1, 0]
        snapshot["adapter"]["slots"].append([3, 0, 0, 0, 0, 0, 0])
    report = account.analyze([row], "sustained")
    assert report["coincident_samples"] == report["private_backlog_samples"] == 1
    assert report["fully_paired_samples"] == 0 and report["fully_paired_witness"] is None


def test_no_coincident_witness_from_activity_at_different_times(account):
    a = at_stall()
    b = copy.deepcopy(a)
    b["sequence"] += 1
    b["time_ns"] = [t+50000000 for t in b["time_ns"]]
    b["elapsed_s"] += 0.05
    for group in a["kernel"].values():
        group[1:8] = [0]*7
    for p in (b["first"], b["last"]):
        p["adapter"]["slots"] = []
        p["adapter"]["workers"] = [0, 0, 0]
        p["adapter"]["versions"][0] += 1
        p["adapter"]["versions"][1] += 1
    phase = account.analyze([a, b], "pressure-pipe")
    assert not phase["coincident_samples"]
    assert phase["witness"] is None and not phase["valid"]


@pytest.mark.parametrize("damage", ("order", "seq", "version", "gauge", "claim", "packet", "kernel", "owner"))
def test_incomplete_samples_or_missing_counters_fail_closed(account, damage):
    rows = pressure("pipe")
    i = next(i for i,r in enumerate(rows) if r["stable"] and r["first"]["adapter"]["slots"])
    row = rows[i]
    if damage == "order":
        row["time_ns"][2] = row["time_ns"][0]
    elif damage == "seq":
        del rows[i]
    elif damage == "version":
        row["last"]["quic"]["version"] -= 1
    elif damage == "gauge":
        del row["first"]["tls"]["bytes"]["h2_data_scheduled"]
    elif damage == "claim":
        row["last"]["adapter"]["versions"][0] += 1
    elif damage == "packet":
        del row["stack"]["RcvbufErrors"]
    elif damage == "kernel":
        del row["kernel"]["public_udp:edge"]
    else:
        row["first"]["quic"]["bytes"]["stream_send_total"] = [0, 20]
    with pytest.raises(ValueError):
        account.analyze(rows, "pressure-pipe")


def test_no_credit_for_an_absent_or_changed_provider(account):
    sample = at_stall()
    assert account.coherent(sample)
    sample["last"]["engine"]["version"] += 1
    assert not account.coherent(sample)
    sample["last"] = copy.deepcopy(sample["first"])
    sample["last"]["adapter"]["slots"][0][2] = 0
    assert not account.coherent(sample)


def test_only_client_elapsed_time_restarts_at_each_phase(account):
    last = pressure("aggregate")[-1]
    first = pressure("duplex")[0]
    assert not account.successive(last, first)
    assert account.successive(last, first, new_phase=True)
    first["time_ns"][0] = last["time_ns"][-1]
    assert not account.successive(last, first, new_phase=True)


def test_counterexample_is_retained_even_in_a_moving_interval(account):
    rows = pressure("pipe")
    bad = next(r for r in rows if not r["stable"] and r["first"]["adapter"]["slots"])
    bad["first"]["adapter"]["slots"][0][1] = 32769
    phase = account.analyze(rows, "pressure-pipe")
    assert phase["counterexamples"] and not phase["valid"]


def test_tcp_allocation_and_borrowed_bytes_are_not_counted_as_private_payload(account):
    row = at_stall()
    before = account.adapter(row["first"])
    queues = account.kernel(row)
    for values in row["kernel"].values():
        values[5] += 1024
    assert account.adapter(row["first"]) == before
    assert queues != account.kernel(row)
    assert account.providers(row["first"])["h2_handler_bytes"] == 65536
    assert before["response_copy_bytes"] == 131072


def test_live_backhaul_residual_uses_only_unsent_and_unread_ranges(account):
    row = at_stall()
    ledger = account.private_response(row)
    assert ledger["credit_payload_bytes"] == 262144
    assert ledger["visible_bytes"] == 262976
    assert ledger["residual_bytes"] == 832
    row["kernel"]["browser_backhaul:engine"][2] += 27813  # already sent, unacknowledged
    row["kernel"]["browser_backhaul:edge"][5] += 67585   # skb allocation
    assert account.private_response(row) == ledger
    row["kernel"]["browser_backhaul:engine"][3] += 17
    assert account.private_response(row)["residual_bytes"] == 849


def test_moving_samples_do_not_support_a_wire_residual(account):
    row = at_stall()
    row["last"]["engine"]["version"] += 1
    with pytest.raises(ValueError):
        account.private_response(row)


def test_h11_overhead_calibration_uses_the_actual_server_encoding(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/http3-buffer-lab"))
    module = importlib.import_module("joint_framing")
    wire = module.response()
    assert len(wire(16384)) == 16392
    assert len(wire(1)) == 6


@pytest.fixture
def proof(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("summarize_http3_joint_memory")


def synthetic_resources():
    return [
        {"elapsed_s": t,
         "roles": {role: [{"rss_bytes": (40 + (20 if role == "edge" and t >= 1800 else 0)) << 20}]
                   for role in ("engine", "app", "nginx", "edge")}}
        for t in range(0, 2110, 5)
    ]


def test_one_growing_process_fails_even_when_sum_is_flat(proof):
    samples = synthetic_resources()
    for row in samples:
        if row["elapsed_s"] >= 1800:
            row["roles"]["app"][0]["rss_bytes"] -= 20 << 20
    memory = proof.plateau(samples)
    assert memory["roles"]["sum"]["growth"] == 0
    assert memory["roles"]["edge"]["growth"] == 20 << 20
    assert not memory["passed"]


def test_rss_floor_and_time_coverage(proof):
    data = synthetic_resources()
    for row in data:
        if row["elapsed_s"] >= 1800:
            row["roles"]["edge"][0]["rss_bytes"] -= 10 << 20
    memory = proof.plateau(data)
    assert memory["passed"] and memory["roles"]["edge"]["limit"] == 10 << 20
    assert not proof.plateau([r for r in data if not 655 <= r["elapsed_s"] <= 685])["passed"]
    assert not proof.plateau(data[:-70])["passed"]
    assert not proof.plateau(data[:90])["passed"]


def test_median_of_samples_keeps_simultaneous_rss(proof):
    samples = synthetic_resources()
    for row in samples:
        if row["elapsed_s"] < 600:
            role = ("engine", "edge", "app")[row["elapsed_s"]//5 % 3]
            row["roles"][role][0]["rss_bytes"] += 25 << 20
    assert proof.plateau(samples)["roles"]["sum"]["first"] == 185 << 20


def test_a_clean_rerun_cannot_erase_a_warmup_overload(proof):
    rows = [{"start_s": 57.2, "end_s": 57.7, "op": "short", "lane": "h3", "outcome": "client_queue_full"},
            {"start_s": 300.0, "end_s": 300.5, "op": "upload", "lane": "h2", "outcome": "ok"},
            {"start_s": 2100.0, "end_s": 2100.8, "op": "short", "lane": "h3", "outcome": "timeout"}]
    results = proof.outcome_windows(rows)
    assert results["warmup"]["failures"] == {"h3/short/client_queue_full": 1}
    assert results["measured"]["ok"] == results["measured"]["offered"] == 1
    assert results["drain"]["failures"] == {"h3/short/timeout": 1}


def test_framing_proof_requires_complete_series(proof):
    frame = {"python": "3.15.2", "openssl": "OpenSSL 3.5.10 1 Dec 2026"}
    evidence = {"python": frame["python"], "openssl": frame["openssl"], "verified_both_peers": True,
                "alpn": "http/1.1", "version": "TLSv1.3", "required_group": "X25519MLKEM768",
                "sizes": {"16384": {"h11_bytes": 16392, "tls_wire_bytes": [16436]*16}}}
    assert proof.calibration(evidence, frame) == 52
    evidence["sizes"]["16384"]["tls_wire_bytes"].pop()
    with pytest.raises(ValueError):
        proof.calibration(evidence, frame)


def test_pss_is_absent_for_control_and_never_zero_fills_missing_workers(proof):
    rows = synthetic_resources()
    assert proof.proportional(rows) == {"status": "not_collected"}
    for row in rows:
        row["resident"] = {role: [[102400, 81920, 40960]] for role in row["roles"]}
    rows[100]["resident"]["engine"] = [None]
    rows[101]["resident"]["app"] = []
    extra = proof.proportional(rows)
    assert extra["engine"]["incomplete_samples"] == extra["app"]["incomplete_samples"] == 1
    assert "pss" not in extra["app"] and "proc_rss" not in extra["engine"]
    assert extra["edge"]["pss"]["last"] == 81920


def test_occupancy_uses_one_snapshot_and_keeps_kernel_allocations_separate(account):
    row = at_stall()
    data = account.occupancy([row])
    assert data["adapter_bytes"]["maximum"] == 524288
    assert data["private_tcp_unread_bytes"]["median"] == row["kernel"]["browser_backhaul:edge"][1]
    assert data["private_tcp_unsent_bytes"]["median"] == row["kernel"]["browser_backhaul:engine"][3]
    assert data["private_tcp_receive_allocated_bytes"]["median"] > data["private_tcp_unread_bytes"]["median"]


def test_local_scheduling_and_dispatch_errors_are_distinct_but_all_fail(proof):
    def event(lane, start, end, result):
        return {"start_s": start, "end_s": end, "lane": lane, "op": "short", "outcome": result}
    rows = [
        event("h2", 299.9, 300.4, "ok"), event("h2", 300.0, 300.1, "client_queue_full"),
        event("h3", 300.0, 300.1, "client_queue_full"), event("h2", 300.2, 300.5, "schedule_miss"),
        event("h3", 300.6, 302.0, "timeout"), event("h3", 305, 305.1, "ok"),
    ]
    data = proof.dispatch(rows)
    assert data["offered"] == 5 and data["dispatched"] == 2
    assert data["dispatched_failures"] == {"timeout": 1}
    assert data["before_dispatch"] == {"client_queue_full": 2, "schedule_miss": 1}
    assert data["seconds_with_queue_full_both"] == data["seconds_with_queue_full_either"] == 1
    assert data["in_progress_during_queue_full"]["h2/short"] == {1: 1}
    assert data["in_progress_during_queue_full"]["h3/short"] == {0: 1}


def test_no_idle_samples_or_wait_counters_are_invented(proof):
    empty = proof.load_group([], [], [])
    assert empty == {"resource_samples": 0, "heartbeat_intervals": 0}
    samples = synthetic_resources()[60:62]
    first = {"vm_total_ticks": 111, "vm_idle_ticks": 50, "monotonic_s": 10, "engine_runnable_wait_ns": 100}
    last = {"vm_total_ticks": 911, "vm_idle_ticks": 450, "monotonic_s": 12, "engine_runnable_wait_ns": 80000100}
    data = proof.load_group(samples, [(first, last)], [at_stall()])
    assert data["engine_wait_ms_per_s"] == 40 and data["vm_idle_percent"] == 50
    assert data["peak_rss_bytes"] == 160 << 20
    assert data["stable_active"] == 1
    assert data["max_stable_charges"]["current_aggregate_charge_bytes"] >= 524288


def test_missing_control_cannot_qualify(proof, tmp_path):
    with pytest.raises(ValueError):
        proof.compare(tmp_path)
