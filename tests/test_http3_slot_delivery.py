"""Synthetic scheduling receipts only. No guest or lab workload is started."""
from pathlib import Path
import gzip
import hashlib
import json

import pytest

NS = 10**9
PERIOD = NS // 10
EPOCH = 6 * NS
OLD, NEW = "dispatch_ns", "short_slot_wait_v1_ns"


@pytest.fixture
def delivery(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_slot_delivery
    return http3_slot_delivery


def event(lane, index, *, op="short", variant=True, wait=0, length=10_000_000):
    due = EPOCH + index * (5 * NS if op == "upload" else PERIOD)
    wake = due + (1000 if lane == "h2" else 2000) + (4000 if op == "upload" else 0)
    start = wake + 500 + wait
    trace = {"due": due, "wake": wake, "start": start, "send": start + 20,
             "span": list(range(start + 30, start + 39)), "receive": start + 50,
             "body": start + 70, "end": start + length}
    new = variant and op == "short"
    if new:
        trace["admission"] = start - 100
        if wait:
            trace["wait"] = wake + 400
    return {"lane": lane, "op": op, "start_s": (start-EPOCH)/NS, "end_s": (trace["end"]-EPOCH)/NS,
            "outcome": "ok", "protocol": int(lane[1]), "status": 200, "group": "X25519MLKEM768",
            "alpn": lane, "connection_reused": True, "connection_local_port": 59099, NEW if new else OLD: trace}


def miss(lane, index, kind, *, variant=True):
    due = EPOCH + index * PERIOD
    w = due + (PERIOD + 2000 if kind == "late_wake" else 1200)
    trace = {"due": due, "wake": w}
    cutoff = max(w, due+PERIOD) + 100
    if variant:
        trace.update(timeout=cutoff, end=cutoff + 100)
        if kind in ("wait_expired", "presend_expired"):
            trace["wait"] = w + 200
        if kind == "presend_expired":
            trace.update(admission=due+PERIOD-100, start=due+PERIOD)
    return {"lane": lane, "op": "short", "outcome": "client_queue_full" if kind == "wait_expired" else "schedule_miss",
            "start_s": (due-EPOCH)/NS, "end_s": (trace.get("end", w)-EPOCH)/NS, NEW if variant else OLD: trace}


def workload(variant=True):
    events = []
    for lane in ("h2", "h3"):
        events.extend(event(lane, i, variant=variant) for i in range(1, 221))
        events.extend(event(lane, i, op="upload") for i in range(1, 5))
        for second in range(22):
            for _ in range(8):
                events.append({"lane": lane, "op": "sse", "start_s": second, "first_event_s": second+.01,
                               "end_s": second+.999, "outcome": "ok", "protocol": int(lane[1]),
                               "status": 200, "group": "X25519MLKEM768", "alpn": lane})
    return events


def replay(module, rows, variant=True):
    engine, edge = [], []
    for row in rows:
        d = row.get(NEW, row.get(OLD))
        if not d or row["outcome"] != "ok":
            continue
        s = d["span"]
        engine.append([s[4], s[6], s[7], s[8], s[8]+1, 0, 1])
        edge.append([s[0], s[8]+2, s[8]+3])
    timers = {k: [(EPOCH, 0), (EPOCH+2*NS, 99), (EPOCH+23*NS, 0)] for k in ("guest", "engine_loop", "host")}
    return module.analyze(rows, "wait" if variant else "control", 2, 20, engine, edge, timers)


def test_wait_data_preserves_all_original_due_times(delivery):
    rows = workload()
    for i in range(6):
        rows[19+i] = event("h2", 20+i, length=650_000_000)
    rows[25] = event("h2", 26, wait=58_000_000)
    rows[39] = miss("h2", 40, "wait_expired")
    rows[49] = miss("h2", 50, "presend_expired")
    rows[59] = miss("h2", 60, "late_wake")
    late = rows[60][NEW]
    late["wake"] = late["admission"] = rows[59][NEW]["end"] + 1
    late["start"] = late["send"] = late["wake"] + 1
    late["span"] = [late["send"]+n for n in range(9)]
    late["receive"], late["body"] = late["send"]+30, late["send"]+50
    rows[60]["start_s"] = (late["start"]-EPOCH)/NS
    result = replay(delivery, list(reversed(rows)))
    lane = result["lanes"]["h2"]
    assert lane["all"]["offered"] == 220
    assert lane["measured"]["offered"] == 200
    assert lane["measured"]["delivered"] == 197
    assert lane["measured"]["waited"] == 3
    assert lane["measured"]["full_at_or_after_cutoff"] == 0
    assert lane["measured"]["admitted_on_wait"] == 2
    assert lane["measured"]["delivered_on_wait"] == 1
    assert lane["measured"]["expired_waits"] == 1
    assert lane["measured"]["presend_expiries"] == 1
    assert lane["measured"]["peak_visible_slots"] == 6
    assert lane["measured"]["due_to_end_ms"]["p95"] is None
    assert lane["upload"]["latency_ms"]["p95"] is None
    assert [r["cause"] for r in lane["misses"]] == ["wait_expired", "presend_expired", "late_wake"]
    assert all(not r["attempted"] for r in lane["misses"])
    assert [r[0] for r in lane["short_rows"]] == [EPOCH+i*PERIOD for i in range(1, 221)]
    for r in lane["short_rows"]:
        short = dict(zip(result["short_fields"], r, strict=True))
        assert short["elapsed_ns"] == short["end"] - short["due"]
    assert result["outcomes"]["all_unexpected"] == 3
    assert "59099" not in json.dumps(result)


def test_control_and_variant_cannot_be_mixed(delivery):
    rows = workload(False)
    rows[19] = miss("h2", 20, "wait_expired", variant=False)
    data = replay(delivery, rows, False)
    lane = data["lanes"]["h2"]
    assert lane["measured"]["waited"] == 0
    assert lane["measured"]["observed_full"] == 1
    assert lane["misses"][0]["cause"] == "full_immediate"
    assert lane["misses"][0]["due_ns"] == EPOCH+2*NS
    assert lane["misses"][0]["max_lateness_ns"]["engine_loop"] == 99
    assert lane["short_rows"][19][data["short_fields"].index("elapsed_ns")] is None
    with pytest.raises(ValueError):
        replay(delivery, rows, True)
    rows[50][NEW] = rows[50][OLD]
    with pytest.raises(ValueError):
        replay(delivery, rows, False)


def test_full_lane_first_observed_at_cutoff(delivery):
    rows = workload()
    rows[19] = miss("h2", 20, "wait_expired")
    t = rows[19][NEW]
    t["wait"] = t["due"] + PERIOD
    counters = replay(delivery, rows)["lanes"]["h2"]["measured"]
    assert counters["full_at_or_after_cutoff"] == counters["expired_waits"] == 1
    assert counters["waited"] == counters["admitted_on_wait"] == 0


@pytest.mark.parametrize("issue", ["send", "admission", "reorder", "duplicate", "missing", "tls", "bool",
                                   "slot_overflow", "wait_without_cutoff", "malformed_timeout", "hold_overlap"])
def test_inconsistent_evidence_is_refused(delivery, issue):
    rows = workload()
    t = rows[0][NEW]
    if issue == "send":
        rows[0] = event("h2", 1, wait=PERIOD-1520)
        assert rows[0][NEW]["send"] == t["due"] + PERIOD
    elif issue == "admission":
        rows[0] = miss("h2", 1, "presend_expired")
        rows[0][NEW]["admission"] = t["due"] + PERIOD
    elif issue == "reorder":
        t["wait"] = t["admission"]+1
    elif issue == "duplicate":
        rows[0] = rows[1]
    elif issue == "missing":
        rows.pop()
        rows.pop(219)
    elif issue == "tls":
        rows[0]["alpn"] = "h3"
    elif issue == "bool":
        t["admission"] = True
    elif issue == "slot_overflow":
        rows[:7] = [event("h2", i, length=800_000_000) for i in range(1, 8)]
    elif issue == "wait_without_cutoff":
        rows[0] = miss("h2", 1, "wait_expired")
        rows[0][NEW]["timeout"] = t["wake"]+1200
    elif issue == "malformed_timeout":
        t["timeout"] = t["send"]
    elif issue == "hold_overlap":
        rows[220] = event("h2", 1, op="upload", length=6*NS)
    with pytest.raises(ValueError):
        replay(delivery, rows)


def test_attempted_network_timeout_cannot_count_as_delivered_on_wait(delivery):
    rows = workload()
    row = rows[20] = event("h2", 21, wait=4_000_000)
    for k in ("body", "span"):
        del row[NEW][k]
    for k in ("alpn", "status", "group", "protocol"):
        del row[k]
    row["outcome"] = "timeout"
    result = replay(delivery, rows)
    lane = result["lanes"]["h2"]
    assert lane["measured"]["delivered_on_wait"] == 0
    assert lane["measured"]["admitted_on_wait"] == 1
    assert lane["misses"][0]["attempted"] and lane["misses"][0]["cause"] == "timeout"


def test_upload_p95_requires_supported_sample_count(delivery):
    rows = [event("h2", i, op="upload") for i in range(1, 301)]
    assert delivery.upload_summary(rows, 300, 1500)["latency_ms"]["p95"] == 10
    assert delivery.upload_summary(rows[:258], 300, 1500)["latency_ms"]["p95"] is None


def test_build_provenance_and_private_masks(delivery):
    receipts = Path(__file__).resolve().parents[1]/"benchmarks/results/2026-12-30-readiness"
    for arm in ("wait", "control"):
        expected = json.loads((receipts/f"slot-{arm}-9589f65.json").read_text())
        assert delivery.build(arm) == expected
    assert delivery.build("wait")["edge"] == delivery.build("control")["edge"]
    settings = dispatch(delivery)
    delivery.placement(settings)
    settings["client_start_masks"]["pressure-h2"] = [1]
    with pytest.raises(ValueError):
        delivery.placement(settings)


def dispatch(module):
    return {"engine": [3], "edge": [1], "app": [2], "other": [0], "client": [4],
            "timing_header": True, "placement": "private", "period_ns": 20_000_000,
            "client_start_masks": {k: [16, 16] for k in module.PHASES},
            "clock_start": [[i-3, i, i+3] for i in range(NS, NS+600, 100)],
            "clock_stop": [[i-3, i, i+3] for i in range(30*NS, 30*NS+600, 100)]}


def test_sampler_checks_the_entire_run(delivery):
    vm = [[i*NS, 0, i, 0, i, 0, {k: [v] for k, v in delivery.MASKS.items()}] for i in range(6, 30)]
    pulses = [(i*NS, 90) for i in range(6, 30)]
    def check():
        return delivery.timer_evidence(dispatch(delivery), vm, pulses, pulses, EPOCH+2*NS, EPOCH+22*NS)
    assert check()[1]["audits"] == 24
    vm[0][-1]["client"] = [1]
    with pytest.raises(ValueError):
        check()
    vm[0][-1]["client"] = [16]
    for i in range(5, 8):
        vm[i].pop()
    with pytest.raises(ValueError):
        check()


def test_loss_counters_and_queue_drain(delivery):
    counters = {"kind": "impairment", "drop_every": 200,
                "client_to_server_datagrams": 420, "client_to_server_drops": 2,
                "server_to_client_datagrams": 201, "server_to_client_drops": 1}
    providers = [{"kind": "buffer", "provider": name, "gauges": {"measure": {"live_bytes": 0}}}
                 for name in ("tls", "quic")]
    delivery.loss([*providers, counters])
    for invalid in ({"drop_every": 100}, {"client_to_server_drops": 1}):
        with pytest.raises(ValueError):
            delivery.loss([*providers, {**counters, **invalid}])
    providers[0]["gauges"]["measure"]["live_bytes"] = 1
    with pytest.raises(ValueError):
        delivery.loss([*providers, counters])


def test_cli_refuses_unknown_inputs_without_printing_or_writing(delivery, tmp_path, capsys):
    record = tmp_path/"run.json"
    data = '{"secret":"hidden-identity","edge":1,"edge":2}'
    record.write_text(data)
    assert delivery.main([str(tmp_path), "--arm", "wait", "--smoke"]) == 1
    out = capsys.readouterr()
    assert str(tmp_path) not in out.out and not out.err and "hidden-identity" not in out.out
    verdict = json.loads(out.out)
    assert verdict["release"] == "BLOCKED" and verdict["managed_p04"] == "INELIGIBLE"
    assert verdict["status"] == "INVALID" and verdict["go_default"] is False
    assert list(tmp_path.iterdir()) == [record] and record.read_text() == data
    alias = tmp_path/"guest.json"
    alias.symlink_to(record)
    with pytest.raises(ValueError):
        delivery.read(tmp_path, "guest.json")
    with pytest.raises(ValueError):
        delivery.read(tmp_path, "run.json")


def queue_receipt(delivery):
    q = delivery.ledger.q
    final = {"steps": 6, "versions": [2, 32770, 0, 0, 0], "managed": 2, "app_steps": 2,
             "opens": [1, 1, 1, 1], "peak": [16384, 16384], "unmatched": [0, 0],
             "gauges": [[0]*7 for _ in q.NAMES], "slots": []}
    for name, n in (("upload_credit", 8192), ("response_credit", 16384), ("managed_read_queue", 100)):
        final["gauges"][q.INDEX[name]] = [0, 0, 2, n, n, n, n]
    probe = {"connections": 2, "received": 100, "remainder": 0, "removed": 100, "retired": 0, "live_owners": 0,
             "callbacks": 1, "events": 1, "capped": 0, "period_ns": PERIOD, "max_unread": 100, "failures": {},
             "conservation": {"before": {"ok": 1}, "after": {"ok": 1}}}
    exact = {"edge": [[1, 1, 1, 0, 0, 0]]*3, "client": [[1, 0, 0, 1, 1, 1]]*3}
    full = {"public_tcp:"+k: [{"receive_queue_bytes": v[0][2], "transmit_unsent_bytes": v[0][3],
                                "transmit_queue_bytes": v[0][4]}] for k, v in exact.items()}
    full["public_udp:edge"] = [{"receive_allocated_bytes": 1}]
    return {"version": 1, "size": q.SIZE, "fast": True, "gauges": list(q.NAMES), "probe": probe,
            "calibration": {"full": full, "exact": exact}, "final": final}


def setup_run(module, survey_size):
    fixture = Path(module.__file__).with_name("transport_benchmark_app.py")
    return {
        "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "edge_sha256": module.EDGE, "client_sha256": module.CLIENT["wait"],
        "elapsed": dict.fromkeys(module.PHASES, 22), "status": "collected",
        "upload_diagnostic": "fixed", "profile": "go-h3-h2-lab",
        "environment": {"logical_cpus_in_affinity": 5, "declared_vm": {
            "LAB_REVISION": module.REVISION, "LAB_IMAGE": module.IMAGE,
            "LAB_GO_VERSION": "go version go1.27.5 darwin/arm64"}},
        "authentication": {"approval": {"approved_status": 204, "unapproved_status": 409},
                           "authorized_leases": 2, "player_using_owner_lease_status": 404, "shared_execution": True},
        "mcp_gateway_preflight": {"expected_role_and_bearer": True,
                                  "protocol_versions": ["2025-03-26", "2025-06-18", "2025-11-25"]},
        "capacity_verdicts": dict.fromkeys(module.CAPACITY_MODES, "PASS"),
        "alternate_lease_release_status": [[204, 404], [204, 404]],
        "release": {"release_status": [204, 204], "lease_after_release_status": [404, 404],
                    "active_launches": 0, "child_exited": True, "elapsed_ms": 1},
        "processes_remaining_after_stop": 0, "service_exit_codes": {"engine": 0, "nginx": 0},
        "joint": {"remaining_endpoints": 0}, "remaining_credit_sockets": 0,
        "workload": {"warmup_s": 2, "measure_s": 20, "sample_s": .5, "injected_packet_loss": .5,
                     "lanes": {"h3": "owner", "h2": "player"}, "shorts_per_lane_per_second": 10,
                     "sse_per_lane": 8, "sse_events": 24, "sse_event_bytes": 8192,
                     "sse_interval_ms": 40, "upload_bytes": 1048576, "upload_interval_s": 5},
        "edge_resources": {
            "connections": {"active": 0, "peak": 1, "limit": 32, "refused": 0},
            "exchanges": {"active": 0, "peak": 1, "limit": 64}, "max_request_streams_per_connection": 16,
            "response_buffers_idle": 1, "response_buffers_allocated": 1,
            "upload_chunk_bytes": 16384, "response_copy_chunk_bytes": 16384,
            "receive_window_per_stream_bytes": 65536, "receive_window_per_connection_bytes": 131072,
            "credits": {"peak": 1, "quantum_bytes": 16384, "private_window_bytes": 32768,
                        "provider_headroom_bytes": 98304, "peak_upload_outstanding_bytes": 8192,
                        "upload_waits": 1, "upload_acknowledgements": 1, "download_acknowledgements": 1,
                        "opened": 1, "closed": 1, "active": 0, "invalid": 0}},
        "producer_credits": {"active": 0, "waiting": 0, "live_bytes": 0, "peak_waiting": 1, "peak_active": 1,
                             "opened": 1, "closed": 1, "peak_owner_bytes": 16384, "peak_bytes": 16384,
                             "sent_bytes": 16384, "returned_bytes": 16384, "retired_bytes": 0},
        "tcp_nodelay": {"app": {"managed_listener": [1, 1], "managed_server": [3, 3]},
                        "edge": {"probe": [1, 1], "browser_client": [2, 2]},
                        "engine": {"managed_client": [2, 2], "health_client": [1, 1],
                                   "browser_listener": [1, 1], "browser_server": [3, 3],
                                   "mcp_listener": [1, 1], "mcp_server": [1, 1]}},
        "queue_changes": queue_receipt(module), "dispatch": dispatch(module),
        "queue_survey": {"profile": "periodic", "step_ns": 20_291_667, "stride": 1, "pad_ns": 3_000_000,
                         "ticks": 2, "dumps": 1, "bytes": survey_size},
    }


def synthetic_folder(module, folder):
    def save(name, rows):
        (folder/(name+".jsonl")).write_text("".join(json.dumps(r)+"\n" for r in rows))

    data = gzip.compress(b'{"tick":0,"skip":"contended"}\n{"tick":1}\n')
    (folder/"queue-survey.jsonl.gz").write_bytes(data)
    run = setup_run(module, len(data))
    for key, record in {
        "run": run, "guest": {"status": 0}, "queue-build": module.build("wait"),
        "isolation": {**module.PINNED, "profile": "private", "vcpus": 5, "root": "1"*64},
    }.items():
        (folder/(key+".json")).write_text(json.dumps(record))
    for name in module.CAPACITY_MODES:
        versions = [2, 3] if name.endswith("mixed") else [int(name[-1])]
        holds = [{"op": "capacity_hold", "first_event_s": 1, "end_s": 5, "outcome": "ok",
                  "protocol": versions[i % len(versions)]} for i in range(16)]
        extra = [{"op": "capacity_extra", "start_s": 2, "end_s": 3, "protocol": v, "status": 429,
                  "outcome": "refused", "refusal_code": "identity_concurrency_limit"} for v in versions]
        save(name, [*holds, *extra,
                    {"op": "capacity_other", "start_s": 3, "end_s": 4, "outcome": "ok", "protocol": max(versions)},
                    {"op": "capacity_recovery", "start_s": 7, "end_s": 8, "outcome": "ok", "protocol": max(versions)}])
    save("sustained-provider", [
        {"kind": "buffer", "provider": "tls", "gauges": {"a": {"live_bytes": 0}}},
        {"kind": "buffer", "provider": "quic", "gauges": {"b": {"live_bytes": 0}}},
        {"kind": "impairment", "drop_every": 200, "client_to_server_datagrams": 420,
         "client_to_server_drops": 2, "server_to_client_datagrams": 201, "server_to_client_drops": 1}])
    save("queue-kernel", [{"sequence": 1, "time_ns": [1, 2, 3, 4], "state": None, "end": None,
                           "same": False, "delivered": 0, "kernel": [[1, 0, 0, 0, 0, 0]]*3}])
    save("dispatch-vm", [[i*NS, 0, i, 0, i, 0, {k: [v] for k, v in module.MASKS.items()}] for i in range(6, 30)])
    for role in ("loop", "host"):
        save("dispatch-"+role, [[i*NS, 99] for i in range(6, 30)])
    events = workload()
    events[12] = miss("h2", 13, "wait_expired")
    save("sustained", events)
    spans = [r.get(NEW, r.get(OLD, {}))["span"] for r in events if r["op"] != "sse" and r["outcome"] == "ok"]
    save("dispatch-engine", [[s[4], s[6], s[7], s[8], s[8]+1, 0, 1] for s in spans])
    save("dispatch-edge", [[s[0], s[8]+2, s[8]+3] for s in spans])


def test_one_synthetic_guest_round_trip(delivery, tmp_path, capsys):
    synthetic_folder(delivery, tmp_path)
    analysis = delivery.guest(tmp_path, arm="wait", smoke=True)
    assert analysis["status"] == "ANALYZED" and analysis["outcomes"]["all_unexpected"] == 1
    assert len(analysis["lanes"]["h2"]["misses"]) == 1
    with pytest.raises(ValueError):
        delivery.guest(tmp_path, arm="control", smoke=True)
    with pytest.raises(ValueError):
        delivery.guest(tmp_path, arm="wait", smoke=False)
    assert delivery.main([str(tmp_path), "--arm", "wait", "--smoke"]) == 0
    output = capsys.readouterr().out
    assert str(tmp_path) not in output and json.loads(output) == analysis
    run = json.loads((tmp_path/"run.json").read_text())
    run["release"]["child_exited"] = False
    (tmp_path/"run.json").write_text(json.dumps(run))
    with pytest.raises(ValueError):
        delivery.guest(tmp_path, arm="wait", smoke=True)
