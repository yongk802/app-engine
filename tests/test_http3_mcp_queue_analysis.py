"""Fences, per-callback attribution, and bounded MCP queue evidence."""
from copy import deepcopy
from pathlib import Path
import json

import pytest


@pytest.fixture
def analysis(monkeypatch):
    scripts = Path(__file__).resolve().parents[1]/"scripts"
    for folder in scripts, scripts/"http3-buffer-lab", scripts/"http3-buffer-lab/isolated":
        monkeypatch.syspath_prepend(str(folder))
    import http3_mcp_queue_analysis as analysis
    return analysis


def leg(*, unread=16, unsent=0, ack=0, pending=4, staged=0):
    tcp = [1, 100, unread, unsent, unsent+ack, unsent, 1024, 0, 0]
    tls = [staged, pending, int(bool(pending)), 0, 0]
    return [tcp, tls, tcp.copy()]


def event(phase=1, mem=64, front=None, back=None):
    return [1, 1, phase, 200, 64, 100, 102, [mem, 0, 0], front or [], back or []]


def test_overlap_needs_same_leg_same_hook_and_established_tcp(analysis):
    assert analysis.classify(event(front=leg())) == "overlap"
    assert analysis.classify(event(2, front=leg())) == "absent"
    assert analysis.classify(event(2, back=leg())) == "overlap"
    assert analysis.classify(event(3, front=leg(unread=0, unsent=3, pending=0, staged=1))) == "overlap"
    assert analysis.classify(event(4, mem=0, front=leg())) == "no_memory"
    assert analysis.classify(event(front=leg(unread=0, ack=7))) == "no_backlog"
    row = event(front=leg(pending=0))
    row[8][1][2:] = [1, 100, 100]
    assert analysis.classify(row) == "no_tls"
    row = event(front=leg())
    row[8][0][1] += 1
    assert analysis.classify(row) == "moving"
    row[8][2][1] += 1
    row[8][0][0] = row[8][2][0] = 8
    assert analysis.classify(row) == "moving"
    row = event(front=leg())
    row[8][0][5] = row[8][2][5] = 4
    assert analysis.classify(row) == "disagree"
    row = event(mem=0, front=leg())
    row[7][1:] = [128, 8192]
    assert analysis.classify(row) == "no_memory"


def test_no_mixing_or_weakening_engine_readings(analysis):
    tcp = leg()[0]
    ledger = [20, 4, 16, 1, 1, 0, 3]
    e = [1, 94, 95, [1, 2, 0, 0, 3, 0], ledger, [tcp, tcp[:6], tcp.copy()], ledger.copy()]
    assert analysis.engine_class(e) == "paired_overlap"
    e[6][0] += 1
    assert analysis.engine_class(e) == "ledger_changed"
    e[4][0] += 1
    e[6][5] = e[4][5] = 1
    assert analysis.engine_class(e) == "overlap"
    e[5][1][2] = 0
    assert analysis.engine_class(e) == "disagree"
    e[5][2][2] = 0
    assert analysis.engine_class(e) == "moving"
    e[5] = []
    assert analysis.engine_class(e) == "absent"


def test_stats_reject_damaged_or_additional_rows(analysis):
    good = [event(front=leg()), [0, 1, 1, 0]]
    assert len(analysis.unseal(good, gateway=True)) == 1
    for bad in [good[:-1], good + [[0, 0, 0, 0]], [good[0], [0, 1, 1, 1]],
                [good[0], [0, 2, 1, 0]], [good[0], [0, 1, 2, 0]]]:
        with pytest.raises(ValueError):
            analysis.unseal(bad, gateway=True)
    for fault in [True, -2, "secret", 0.5, None]:
        wrong = deepcopy(good)
        wrong[0][8][1][0] = fault
        with pytest.raises(ValueError):
            analysis.unseal(wrong, gateway=True)


def test_phase_order_and_byte_conservation(analysis):
    request = event(front=leg())
    request[3] = 0
    header = event(2, mem=20, front=leg(), back=leg())
    response = event(3, mem=38, front=leg())
    done = event(4, mem=0, front=leg())
    case = [request, header, response, done]
    assert analysis.exchange_ok(case, 64, 38)
    assert not analysis.exchange_ok(case, 64, 58)  # never add the preread header measurement
    assert not analysis.exchange_ok(case[:-1], 64, 38)
    assert not analysis.exchange_ok([header, request, response, done], 64, 38)
    assert not analysis.exchange_ok([request, request, header, response, done], 64, 38)
    assert not analysis.exchange_ok([request, header, response, done, done], 64, 38)
    assert not analysis.exchange_ok(case, 65, 38)
    done[3] = 500
    assert not analysis.exchange_ok(case, 64, 38)


def test_call_and_window_fences_exclude_partial_samples(analysis):
    calls = [[0, 0, 105, 160, "ok", 12], [1, 1, 195, 220, "ok", 11], [2, 2, 225, 280, "invalid", 0]]
    spans = analysis.Spans(calls, 100, 300, width=100)
    assert spans.find(105, 160) == (0, 0)
    assert spans.find(104, 130) is None
    assert spans.find(130, 161) is None
    assert spans.find(198, 205) is None
    assert spans.find(202, 212) == (1, 1)
    assert spans.find(235, 240) is None
    assert spans.find(98, 100) is None


def test_unpaired_pressure_or_ack_only_is_ineligible(analysis):
    tcp = leg(unread=0, ack=450)[0]
    ledger = [25, 6, 12, 4, 3, 0, 3]
    row = [1, 100, 102, [3, 0, 0, 0, 3, 0], ledger, [tcp, tcp[:6], tcp.copy()], ledger.copy()]
    assert analysis.engine_class(row) == "no_backlog"
    bad = deepcopy(row)
    bad[5][1] = []
    with pytest.raises(ValueError):
        analysis.validate_engine(bad)
    bad[5][2][0] = 7
    analysis.validate_engine(bad)
    assert analysis.engine_class(bad) == "moving"
    bad[3][0] = 12
    with pytest.raises(ValueError):
        analysis.validate_engine(bad)


@pytest.mark.parametrize("arm,observed,padded", [
    ("ordinary", False, False), ("observed", True, False),
    ("padded-observed", True, True), ("padded", False, True),
])
def test_profile_cannot_opt_in_by_label_only(analysis, arm, observed, padded):
    import mcp_gateway
    cfg = {"version": 2, "observed": observed, "padded": padded}
    if observed:
        cfg["module_sha256"] = mcp_gateway.MODULE_SHA256
    if padded:
        cfg["spool"] = {k: True for k in ["directory", "private", "unprivileged", "empty", "root_private"]}
    assert analysis.profile_ok(cfg, arm, pilot=False)
    for k in cfg:
        assert not analysis.profile_ok({n: v for n, v in cfg.items() if n != k}, arm, pilot=False)
    if padded:
        cfg["spool"]["empty"] = False
        assert not analysis.profile_ok(cfg, arm, pilot=False)


@pytest.mark.parametrize("slot", [0, 1, 2, 3, 4, 7, 10, 999, 2099])
def test_expected_input_lengths_are_independent_of_response_size(analysis, slot):
    rpc = {"id": slot+1, "jsonrpc": "2.0", "method": "tools/list", "params": {}}
    original = len(json.dumps(rpc, separators=(",", ":")).encode())
    assert analysis.request_size(slot, False) == original
    assert analysis.request_size(slot, True) == (147456 if slot % 4 == 0 else original)


def test_instrumented_pilot_does_not_credit_failed_calls(analysis):
    import gzip
    src = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-queues/pilot"
    guest = src/"padded-observed/fixed-smoke"
    run = json.loads((guest/"run.json").read_bytes())
    with gzip.open(guest/"mcp-nginx.jsonl.gz") as f:
        rows = list(map(json.loads, f))
    events = analysis.unseal(rows, gateway=True)
    assert sum(analysis.classify(r) == "overlap" for r in events) > 0
    report = analysis.gateway_report(run, events)
    assert report["http_status"] == {"500": 6, "200": 16}
    assert report["overlaps"] == [0] and report["eligible_calls"] == 15
    assert report["exchanges_ok"] is False


def test_instrumented_guest_reconciles_transitions_and_completed_requests(analysis):
    import gzip
    src = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-queues"
    guest = src/"observed/fixed-smoke"
    run = json.loads((guest/"run.json").read_bytes())
    with gzip.open(guest/"mcp-nginx.jsonl.gz") as f:
        raw = list(map(json.loads, f))
    report = analysis.gateway_report(run, analysis.unseal(raw, gateway=True))
    assert report["exchanges_ok"] and report["eligible_calls"] == 20
    with gzip.open(guest/"mcp-engine.jsonl.gz") as f:
        engine = list(map(json.loads, f))
    report = analysis.engine_report(run, analysis.unseal(engine, gateway=False))
    assert report["transitions_ok"] and report["exact_agreement"]
    assert not analysis.engine_report(run, engine[:-2])["transitions_ok"]


def test_reader_tracks_exact_handoffs_without_combining_incompatible_records(analysis):
    first = event(mem=8, front=leg(pending=6))
    second = event(mem=4, front=leg(pending=2))
    third = event(mem=2, front=leg(pending=0))
    rows = [first, second, third]
    summary = analysis.ingress(rows)
    assert summary["accounted"] == 14 and summary["handoffs"] == 2 and summary["verified"] == 6
    assert not summary["changed"] and not summary["disagree"]
    second[8][1][1] = 4
    assert analysis.ingress(rows)["disagree"]
    second[8][0][1] += 1
    second[8][1][1] = 2
    revised = analysis.ingress(rows)
    assert revised["changed"] == 2 and not revised["handoffs"]
    first[4] = 8
    assert analysis.ingress(rows)["disagree"]


def test_large_socket_memory_is_separate_from_unread_payload(analysis):
    row = event(front=leg(unread=16, pending=4))
    row[8][0][6] = row[8][2][6] = 400000
    assert analysis.classify(row) == "overlap"
    row[8][2][6] = 1
    assert analysis.classify(row) == "moving"


def short_records(role):
    import gzip
    doc = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-queues/observed/fixed-smoke"
    run = json.loads((doc/"run.json").read_bytes())
    with gzip.open(doc/f"mcp-{role}.jsonl.gz") as f:
        return run, list(map(json.loads, f))[:-1]


@pytest.mark.parametrize("readings", [[], [[8, 1, 0, 0, 0, 0, 0, 0, 0]]])
def test_absent_or_entirely_closing_engine_records_cannot_pass(analysis, readings):
    run, events = short_records("engine")
    for row in events:
        row[5] = readings
    result = analysis.engine_report(run, events)
    assert result["transitions_ok"] and not result["exact_agreement"] and not result["call_coverage"]
    assert result["missing_exact_calls"] == [20]


def test_a_missing_call_is_visible_even_with_otherwise_good_exact_reads(analysis):
    run, events = short_records("engine")
    call = run["mcp_discovery"]["rows"][11]
    for row in events:
        if call[2] <= row[1] < call[3]:
            row[5] = []
    result = analysis.engine_report(run, events)
    assert result["exact_agreement"] and not result["call_coverage"]
    assert result["missing_exact_calls"] == [1]
    assert result["compared_calls"] == [19]


def test_only_log_callback_can_finish_after_local_completion(analysis):
    run, events = short_records("nginx")
    calls = run["mcp_discovery"]["rows"]
    group = [r for r in events if calls[4][2] <= r[5] < calls[5][2]]
    final, log = group[-2:]
    assert final[2] == 3 and log[2] == 4
    log[5:7] = [calls[4][3]+5, calls[4][3]+6]
    assert analysis.gateway_report(run, events)["exchanges_ok"]
    final[5:7] = [calls[4][3]-1, calls[4][3]+1]
    report = analysis.gateway_report(run, events)
    assert not report["exchanges_ok"] and report["eligible_calls"] == 19


@pytest.mark.parametrize("role", ["nginx", "engine"])
def test_adverse_screen_keeps_notsent_on_moving_preflight_reads(analysis, role):
    run, events = short_records(role)
    if role == "nginx":
        report = analysis.gateway_report
        row = next(r for r in events if r[8])
        row[8][0][5] = analysis.LIMIT + 1
        assert report(run, events)["over_limit"] == 1
    else:
        row = next(r for r in events if len(r[5]) == 3)
        row[5][0][5] = analysis.LIMIT + 1
        assert analysis.engine_report(run, events)["all_events"]["over_limit"] == 1


def test_serial_turnover_matches_short_profile_and_preserves_failed_pilot_gap(analysis):
    import gzip
    run, events = short_records("engine")
    clean = analysis.engine_report(run, events)
    assert clean["serial_deltas"]["added_residual"] == clean["serial_deltas"]["removed_residual"] == 0
    doc = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-29-http3-mcp-queues/pilot"
    guest = doc/"padded-observed/fixed-smoke"
    run = json.loads((guest/"run.json").read_bytes())
    with gzip.open(guest/"mcp-engine.jsonl.gz") as f:
        failed = analysis.engine_report(run, list(map(json.loads, f))[:-1])
    assert failed["serial_deltas"]["added_residual"] == failed["serial_deltas"]["removed_residual"] == 24
    assert not failed["transitions_ok"]
