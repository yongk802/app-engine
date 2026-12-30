"""Offline Q-R01 receipt checks. No network, service, or provider invocation."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def ack(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_execution_ack

    return verify_execution_ack


def result(value):
    return {"isError": False, "structuredContent": value,
            "content": [{"type": "text", "text": json.dumps(value)}]}


def refusal(reason):
    return {"isError": True, "content": [{"type": "text", "text": reason}]}


def committed(ack):
    return {"execution_id": "a" * 32, "execution_version": 1, "outcome": "committed",
            "saved": True, "revision": ack.SAVED}


def test_receipt_correlates_all_fields_including_json_types(ack):
    receipt = committed(ack)
    ok = result(receipt)
    ack.check_commit(ok, "a" * 32)
    for extra in ({"execution_id": "b" * 32}, {"execution_version": True}, {"saved": 1},
                  {"outcome": "unknown"}, {"revision": "c" * 64}, {"note": "untrusted"}):
        with pytest.raises(ack.CheckFailed):
            ack.check_commit(result(receipt | extra), "a" * 32)
    with pytest.raises(ack.CheckFailed):
        ack.check_commit(ok | {"content": []}, "a" * 32)


def test_only_two_consistent_terminal_pairs_are_allowed(ack):
    saved = result(committed(ack))
    cancelled = result({"execution_id": "a" * 32, "execution_version": 1, "outcome": "cancelled", "saved": False})
    denied = refusal(ack.CANCELLED)
    assert ack.resolve_race(saved, saved, "a" * 32) == "committed"
    assert ack.resolve_race(denied, cancelled, "a" * 32) == "cancelled"
    for write, cancel in ((saved, cancelled), (denied, saved), (cancelled, cancelled),
                          (refusal(ack.UNKNOWN), cancelled), (saved, refusal(ack.UNKNOWN))):
        with pytest.raises(ack.CheckFailed):
            ack.resolve_race(write, cancel, "a" * 32)


def test_same_bytes_do_not_hide_duplicate_replacement_or_scope_leak(ack, tmp_path):
    folder = tmp_path / "state/saves/owner"
    folder.mkdir(parents=True)
    path = folder / "notes.json"
    markers = tmp_path / "effects"
    markers.write_bytes(b"")
    ack.check_effects(tmp_path, 0)
    path.write_bytes(ack.RAW)
    markers.write_bytes(b"+")
    ack.check_effects(tmp_path, 1)
    markers.write_bytes(b"++")
    with pytest.raises(ack.CheckFailed):
        ack.check_effects(tmp_path, 1)
    ack.check_effects(tmp_path, 2)
    (folder / "other.json").write_bytes(ack.RAW)
    with pytest.raises(ack.CheckFailed):
        ack.check_effects(tmp_path, 2)


def test_private_overlap_requires_both_entries_before_any_reply(ack, tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    path = folder / "tls-events.jsonl"
    entered = {"entered": "gateway"}
    reply = {"role": "gateway", "tls": "TLSv1.3", "group": "X25519MLKEM768",
             "status": 200, "mtls": True, "resumed": False, "cipher": "TLS_AES_128_GCM_SHA256"}
    for alteration in ({"mtls": False}, {"resumed": True}, {"role": "edge"}, {"group": "X25519"}):
        path.write_text(json.dumps(reply | alteration) + "\n")
        with pytest.raises(ack.CheckFailed):
            ack.observations(tmp_path)
    path.write_text("".join(json.dumps(v) + "\n" for v in (entered, entered, reply, reply)))
    assert ack.observations(tmp_path) == ["in", "in", 200, 200]
    assert ack.EXPECTED[-6:] == ["in", "in", 200, 200, "in", 200]


@pytest.mark.parametrize("outcome", ["committed", "cancelled"])
def test_only_one_recorded_disposition_per_preparation(ack, outcome):
    first, second = "a" * 32, "b" * 32
    events = [("prepared", first), ("unknown", None), ("unknown", None), ("unknown", None),
              ("committed", first), ("reused", first), ("unknown", None), ("reused", first),
              ("prepared", second), (outcome, second), ("reused", second)]
    rows = [{"request_id": f"{i:032x}", "execution": identity, "event": "write_" + event}
            for i, (event, identity) in enumerate(events)]
    ack.check_ledger(rows, outcome)
    for index, bad in ((5, {"event": "write_committed"}), (10, {"execution": first}),
                       (6, {"execution": first}), (7, {"request_id": rows[5]["request_id"]})):
        with pytest.raises(ack.CheckFailed):
            ack.check_ledger(rows[:index] + [rows[index] | bad] + rows[index + 1:], outcome)


def test_bounds_and_order(ack):
    times = {name: i for i, name in enumerate(ack.STEPS, 1)}
    ack.check_time(times)
    for invalid in (dict.fromkeys(ack.STEPS, 0), times | {"publication": times["sent"]},
                    times | {"removed": times["shutdown"]}, times | {"recovered": times["dropped"]}):
        with pytest.raises(ack.CheckFailed):
            ack.check_time(invalid)
    for key, limit in (("recovered", 2), ("removed", 10)):
        delayed = {k: v + (limit * 10**9 if v >= times[key] else 0) for k, v in times.items()}
        with pytest.raises(ack.CheckFailed):
            ack.check_time(delayed)
    del times["overlap"]
    with pytest.raises(ack.CheckFailed):
        ack.check_time(times)


@pytest.mark.parametrize("exception", [RuntimeError("Bearer secret /tmp/name"), KeyboardInterrupt(), SystemExit(15)])
def test_interrupt_or_failure_redacts_payload_and_marks_unresolved(ack, monkeypatch, exception):
    def synthetic_run(_edge, receipt):
        receipt["stage"] = "write"
        raise exception

    monkeypatch.setattr(ack, "exercise", synthetic_run)
    report = ack.measure(SimpleNamespace())
    assert report["status"] == "FAIL" and report["release"] == "BLOCKED" and report["go_default"] is False
    assert report["lost_ack"] == "unknown" and report["race"] == "NOT TESTED"
    wire = json.dumps(report)
    assert "secret" not in wire and "/tmp/" not in wire and "Bearer" not in wire


def test_counter_observes_every_real_store_replacement_in_disposable_files(ack, tmp_path):
    from app_engine.app_saves import AppSaveStore

    store = AppSaveStore(tmp_path / "state")
    with ack.count_replacements(tmp_path):
        for count in (1, 2):
            store.write("notes", ack.RAW)
            ack.check_effects(tmp_path, count)


@pytest.mark.parametrize("winner", ["committed", "cancelled"])
def test_offline_schedule_withholds_first_reply_and_reuses_identical_bytes(ack, monkeypatch, winner):
    from contextlib import contextmanager

    calls, replies, effects, waits, order = [], [], [], [], []
    receipt = {}
    first = committed(ack)
    second = first | {"execution_id": "b" * 32}

    @contextmanager
    def send(lab, key, body, *, role="machine", hold=False):
        index = len(calls)
        calls.append((key, body, role, hold))
        sock = SimpleNamespace(getsockname=lambda: index)
        yield SimpleNamespace(sock=sock, index=index, send=lambda last: order.append(("tail", index, last)))
        order.append(("closed", index))

    def read(conn, number, status=200):
        replies.append(conn.index)
        if status != 200:
            return
        key, raw, _, _ = calls[conn.index]
        message = json.loads(raw)
        assert message["id"] == number
        if key == "peer" or number == 4:
            return refusal(ack.UNKNOWN)
        if number in (1, 5):
            return result({"execution_id": ("a" if number == 1 else "b") * 32, "execution_version": 1,
                           "revision": ack.ABSENT if number == 1 else ack.SAVED,
                           "state": {} if number == 1 else ack.VALUE, "expires_in_seconds": 300})
        if number in (2, 3):
            return result(first)
        if number in (6, 7):
            if winner == "committed":
                return result(second)
            if number == 6:
                return refusal(ack.CANCELLED)
            return result({"execution_id": "b" * 32, "execution_version": 1,
                           "outcome": "cancelled", "saved": False})
        assert number == 8
        return result({"state": ack.VALUE, "revision": ack.SAVED})

    monkeypatch.setattr(ack, "sent", send)
    monkeypatch.setattr(ack, "receive", read)
    monkeypatch.setattr(ack, "await_events", lambda root, size: waits.append(size))
    monkeypatch.setattr(ack, "check_effects", lambda root, count: effects.append(count))
    sizes = ack.requests(SimpleNamespace(root=None), "owner", "peer", [], receipt, order.append)
    assert len(calls) == 15 and sorted(set(range(15)) - set(replies)) == [7]
    assert calls[7] == calls[8] and calls[7][0] == "owner"
    assert order.index("publication") < order.index("drop_start") < order.index(("closed", 7)) < order.index("dropped")
    assert sizes == (len(calls[12][1]), len(calls[13][1]))
    assert order.index("overlap") < order.index(("tail", 12, b"}")) < order.index(("tail", 13, b"}"))
    assert [i for i, call in enumerate(calls) if call[-1]] == [12, 13]
    assert waits == [10, 12, 22, len(ack.EXPECTED)]
    assert [event for event in order if isinstance(event, str)] == list(ack.STEPS[:-2])
    total = 1 + int(winner == "committed")
    assert effects == [0, 0, 1, 1, 1, 1, total, total]
    assert receipt["race"] == winner and receipt["effects"] == total
    assert receipt["retries"] == 1 and receipt["retry_effects"] == 0


@pytest.mark.parametrize("winner", ["committed", "cancelled"])
def test_diagnostics_bind_writes_to_gateway_excluding_only_the_go_readiness_probe(ack, winner):
    ready = {"route": "/api/engine", "ingress": "edge", "status": 200, "request_id": "f" * 32}
    statuses = [item for item in ack.EXPECTED if type(item) is int]
    calls = [{"route": "/api/mcp", "ingress": "gateway", "status": code, "request_id": f"{i:032x}"}
             for i, code in enumerate(statuses)]
    first, second = "a" * 32, "b" * 32
    args = {"app_id": "notes", "revision": ack.SAVED, "execution_id": second,
            "execution_version": 1, "state": ack.VALUE}
    calls[-3]["request_bytes"] = len(ack.payload(6, ack.WRITE, args))
    calls[-2]["request_bytes"] = len(ack.payload(7, ack.WRITE, dict(args, cancel_execution=True)))
    issued = [call["request_id"] for call in calls if call["status"] == 200][:-1]
    if winner == "cancelled":
        issued[-2:] = reversed(issued[-2:])
    events = [("prepared", first), ("unknown", None), ("unknown", None), ("unknown", None),
              ("committed", first), ("reused", first), ("unknown", None), ("reused", first),
              ("prepared", second), (winner, second), ("reused", second)]
    rows = [{"request_id": request, "execution": handle, "event": "write_" + event}
            for request, (event, handle) in zip(issued, events, strict=True)]
    data = {"by_ingress": {"gateway": 13, "edge": 1}, "traces": [ready, *calls],
            "reports": {"active": 0, "failures": 0, "completed": 14, "peak": 2, "reaped": 0},
            "cleanup": {"recovery_attempts": 0, "incomplete_launches": 0},
            "executions": rows}
    sizes = calls[-3]["request_bytes"], calls[-2]["request_bytes"]
    ack.check_traces(data, winner, sizes)
    ack.check_traces(data | {"traces": [ready, *calls[:-3], calls[-2], calls[-3], calls[-1]]}, winner, sizes)
    swapped = rows[:-2] + [rows[-2] | {"request_id": issued[-1]}, rows[-1] | {"request_id": issued[-2]}]
    for change in ({"traces": calls}, {"traces": [ready, ready, *calls]},
                   {"traces": [ready | {"route": "/api/mcp"}, *calls]},
                   {"reports": data["reports"] | {"peak": 1}},
                   {"reports": data["reports"] | {"reaped": 1}},
                   {"cleanup": data["cleanup"] | {"recovery_attempts": 1}},
                   {"cleanup": data["cleanup"] | {"incomplete_launches": 1}},
                   {"executions": swapped},
                   {"executions": rows[:4] + [{"request_id": ready["request_id"]}] + rows[5:]},
                   {"executions": rows[:4] + rows[5:6] + rows[4:5] + rows[6:]}):
        with pytest.raises(ack.CheckFailed):
            ack.check_traces(data | change, winner, sizes)
    for bad in (sizes[::-1], (sizes[0], sizes[0]), (sizes[0], sizes[1] + 1)):
        with pytest.raises(ack.CheckFailed):
            ack.check_traces(data, winner, bad)


def test_output_cap_and_allowlist_cover_failure_paths(ack, monkeypatch):
    monkeypatch.setattr(ack, "inputs", lambda edge: (_ for _ in ()).throw(ValueError("Bearer test")))
    report = ack.measure(None)
    assert report["status"] == "BLOCKED" and len(ack.encode(report)) < 4096
    for extra in ({"raw": "untrusted"}, {"stage": "/private/secret"}, {"reason": "x" * 4096},
                  {"timeline_ns": {"execution_id": "abc"}}, {"inputs": {"key": "credential"}}):
        with pytest.raises(ack.CheckFailed):
            ack.encode(report | extra)


def test_pass_needs_consistent_counts_and_cleanup(ack):
    times = {name: i * 100 for i, name in enumerate(ack.STEPS, 1)}
    report = {**ack.FIXED, "status": "PASS", "stage": "complete", "timeline_ns": times,
              "inputs": {"os": "linux", "arch": "aarch64", "source": "a" * 40, "edge_sha256": "b" * 64,
                         "python": "3.15.2", "openssl": [3, 5, 0, 10, 0], "nginx": "1.28.0",
                         "go": "1.27.2", "quic_go": "0.67.0"},
              "authority_controls": [400, 403, 401], "foreign_credential_refusals": 3, "other_app_refusals": 1,
              "lost_ack": "committed", "late_cancel": "committed", "retries": 1, "retry_effects": 0,
              "race": "cancelled", "race_effects": 0, "effects": 1, "private_requests": 13,
              "outer_group": "X25519", "private_group": ack.HYBRID, "tls": "TLSv1.3",
              "edge_completed": 0, "edge_active_connections": 0, "edge_active_exchanges": 0,
              "busy_response_buffers": 0, "incomplete_launches": 0, "recovery_attempts": 0,
              "reconnect_ns": 200, "cleanup_ns": 100, "released_tcp": 4, "rebound_udp": 1}
    assert json.loads(ack.encode(report)) == report
    for change in ({"effects": 2}, {"race": "committed"}, {"retries": 2}, {"released_tcp": 3},
                   {"lost_ack": "unknown"}, {"authority_controls": [400, 403, 200]}, {"cleanup_ns": 1},
                   {"timeline_ns": dict.fromkeys(ack.STEPS, 0), "reconnect_ns": 0, "cleanup_ns": 0},
                   {"reconnect_ns": 100}, {"edge_completed": 1}, {"recovery_attempts": 1}):
        with pytest.raises(ack.CheckFailed):
            ack.encode(report | change)


def test_idle_edge_requires_one_clean_shutdown_report_and_matching_counters(ack):
    gate = {"limit": 32, "active": 0, "peak": 0, "refused": 0}
    counters = {"connections": gate, "exchanges": gate, "response_buffers_allocated": 0, "response_buffers_idle": 0}
    pressure = {"connections": gate, "exchanges": gate, "upload_waits": 0, "credit_invalid": 0}
    edge = {"schema": "app-engine.edge.diagnostics.v1", "completed": 0, "traces": [], "pressure": pressure,
            "protocols": {"http/1.1": 0, "h2": 0, "h3": 0, "unknown": 0},
            "outcomes": {"ok": 0, "rejected": 0, "busy": 0, "cancelled": 0, "error": 0}}

    def lines(diagnostic=edge, resources=counters):
        return [b"app-engine edge diagnostics " + json.dumps(diagnostic).encode(),
                b"app-engine edge resources " + json.dumps(resources).encode()]

    ack.check_edge(lines())
    for bad in ([], lines()[:1], lines()[1:], lines() * 2, lines(edge | {"completed": 1}),
                lines(edge | {"traces": [{}]}), lines(resources=counters | {"response_buffers_allocated": 1}),
                lines(resources=counters | {"exchanges": gate | {"active": 1}}),
                lines(edge | {"pressure": pressure | {"connections": gate | {"active": 1}}},
                      counters | {"connections": gate | {"active": 1}})):
        with pytest.raises(ack.CheckFailed):
            ack.check_edge(bad)


def test_tls_preflight_checks_both_apis_and_groups_without_a_handshake(ack, monkeypatch):
    groups = []
    types = SimpleNamespace(group=object, client_sigalg=object, server_sigalg=object)
    fake = SimpleNamespace(SSLObject=types, SSLSocket=types, HAS_TLSv1_3=True, PROTOCOL_TLS_CLIENT=0,
                           PROTOCOL_TLS_SERVER=1,
                           SSLContext=lambda kind: SimpleNamespace(set_groups=lambda group: groups.append((kind, group))))
    monkeypatch.setattr(ack, "ssl", fake)
    ack.check_tls()
    assert (0, "X25519") in groups and (1, ack.HYBRID) in groups
    for attr in ("SSLObject", "SSLSocket"):
        with monkeypatch.context() as patch:
            patch.setattr(fake, attr, SimpleNamespace(group=object))
            with pytest.raises(ack.CheckFailed):
                ack.check_tls()
    fake.SSLContext = lambda kind: SimpleNamespace()
    with pytest.raises(ack.CheckFailed):
        ack.check_tls()
