"""The Q-S07 application fixture uses only in-process ASGI callables."""
import asyncio
import hashlib
import json

import pytest

from scripts import verify_asgi_request_contract as contract


def test_fixed_manifest_and_valid_request_lengths():
    manifest = contract.manifest()
    assert manifest["test_id"] == "Q-S07"
    assert manifest["profiles"] == ["direct", "context", "observed"]
    assert manifest["bounds"]["iterations"] == 96
    assert manifest["seed"] == 20261230
    assert len(manifest["cases"]) == len(contract.CASES) == 32
    limits = [64, 8192, 16384, 65536, 102400, 262144, 64]
    for i, limit in enumerate(limits):
        group = contract.CASES[i * 4:i * 4 + 4]
        assert [case.limit for case in group] == [limit] * 4
        assert [case.size for case in group] == [limit - 1, limit, limit + 1, 16]
        assert [case.expect for case in group] == [200, 200, 413, 200]
        assert len({case.path for case in group}) == 1
        assert all(case.streamed == (i == 6) for case in group)
    for case in contract.CASES:
        scope = contract.scope_for(case)
        messages = [contract.chunk(case, n) for n in range(3)]
        body = b"".join(m["body"] for m in messages)
        assert [m["more_body"] for m in messages] == [True, True, False]
        assert messages[1]["body"] == b""
        assert len(body) == case.size <= manifest["bounds"]["max_body_bytes"]
        assert json.loads(body) == {"n": 20261230}
        lengths = [int(value) for name, value in scope["headers"] if name == b"content-length"]
        assert lengths == ([] if case.streamed else [len(body)])


def test_expected_deadline_has_both_a_floor_and_ceiling():
    bounds = contract.manifest()["bounds"]
    assert bounds["deadline_ceiling_ms"] == 500
    assert bounds["deadline_clock_slack_ms"] == 1
    assert not contract.deadline_in_range(0.005)
    assert contract.deadline_in_range(0.020)
    assert not contract.deadline_in_range(0.500)


@pytest.mark.asyncio
async def test_receipt_repeats_and_checks_effects_cleanup_and_scope():
    before = asyncio.all_tasks()
    cancelling = getattr(asyncio.current_task(), "cancelling", lambda: 0)
    pending_cancels = cancelling()
    receipt = await contract.verify()
    assert receipt == await contract.verify()
    assert before == asyncio.all_tasks()
    assert cancelling() == pending_cancels
    assert receipt["result"] == "PASS"
    assert receipt["gate"] == receipt["release"] == "BLOCKED"
    assert receipt["go_default"] is receipt["provider_conformance"] is receipt["production"] is False
    assert receipt["manifest"] == contract.manifest()
    assert receipt["manifest_sha256"] == hashlib.sha256(contract.encode(receipt["manifest"])).hexdigest()
    assert receipt["totals"] == {
        "allowed": 69, "refused": 24, "cancelled": 3, "deadline_refusals": 3, "effects": 69,
        "refused_effects": 0, "cancelled_effects": 0, "not_tested": 0, "mismatches": 0,
        "unexpected_exceptions": 0, "watchdog_timeouts": 0,
    }
    assert len(receipt["rows"]) == 96
    for profile in receipt["manifest"]["profiles"]:
        rows = [r for r in receipt["rows"] if r["profile"] == profile]
        for case, row in zip(contract.CASES, rows, strict=True):
            assert row["case"] == case.name and row["result"] == "PASS" and row["cleanups"] == 1
            assert row["status"] == case.expect and row["effects"] == int(case.expect == 200)
            assert row["cancelled"] == (case.name == "cancel")
            assert row["reads"] == (0 if case.expect == 413 and not case.streamed else 3)
        assert [r["case"] for r in rows[-4:]] == ["cancel", "after_cancel", "deadline", "after_deadline"]
        assert [r["status"] for r in rows[-4:]] == [None, 200, 408, 200]
    output = contract.encode(receipt)
    assert len(output) < 32768
    for value in (b"request_id", b"query_string", b"x-sample", b"127.0.0.1", b"fixture.invalid"):
        assert value not in output


@pytest.mark.asyncio
async def test_metadata_change_cannot_pass(monkeypatch):
    original = contract.transport.wrap_asgi

    def changed(app, **kwargs):
        async def reordered(scope, receive, send):
            await app({**scope, "headers": scope["headers"][::-1]}, receive, send)
        return original(reordered, **kwargs)

    monkeypatch.setattr(contract.transport, "wrap_asgi", changed)
    report = await contract.verify()
    assert report["result"] == "FAIL"
    assert report["totals"]["mismatches"] == 1
    assert report["totals"]["not_tested"] == 63
    assert report["rows"][-1]["profile"] == "context"


@pytest.mark.asyncio
async def test_missed_refusal_counts_the_actual_effect(monkeypatch):
    monkeypatch.setattr(contract.request_limits, "body_limit", lambda *_: 262145)
    report = await contract.verify()
    assert report["result"] == "FAIL"
    assert report["rows"][-1]["status"] == 200
    assert report["totals"]["refused_effects"] == 1
    assert report["totals"]["mismatches"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,key", [(RuntimeError, "unexpected_exceptions"),
                                         (asyncio.TimeoutError, "watchdog_timeouts")])
async def test_stops_and_redacts_faults(monkeypatch, failure, key, caplog):
    async def broken(*args):
        raise failure("PRIVATE FIXTURE MESSAGE")
    monkeypatch.setattr(contract.request_limits.RequestLimits, "__call__", broken)
    receipt = await contract.verify()
    assert receipt["result"] == "FAIL"
    assert receipt["totals"][key] == 1
    assert receipt["totals"]["not_tested"] == 95
    assert b"PRIVATE" not in contract.encode(receipt)
    assert "PRIVATE" not in caplog.text
    if key == "unexpected_exceptions":
        assert "ASGI fixture stopped" in caplog.text


def test_cli_emits_bounded_manifest_or_matching_receipt(capsys):
    assert contract.main(["--manifest"]) == 0
    manifest = capsys.readouterr().out
    assert manifest == contract.encode(contract.manifest()).decode() + "\n"
    assert contract.main([]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["manifest"] == json.loads(manifest)
    assert receipt["result"] == "PASS"


@pytest.mark.asyncio
async def test_observer_must_report_the_cancelled_exchange_once(monkeypatch):
    original = contract.transport.wrap_asgi

    def drop_cancelled(app, *, observe):
        if observe is None:
            return original(app)

        def filtered(event):
            if event.outcome != "cancelled":
                observe(event)

        return original(app, observe=filtered)

    monkeypatch.setattr(contract.transport, "wrap_asgi", drop_cancelled)
    report = await contract.verify()
    assert report["result"] == "FAIL"
    row = report["rows"][-1]
    assert row["case"] == "cancel" and row["profile"] == "observed"
    assert row["cleanups"] == 1 and row["cancelled"] and row["effects"] == 0
    assert report["totals"]["mismatches"] == 1


@pytest.mark.asyncio
async def test_case_watchdog_cancels_and_joins_a_pending_exchange(monkeypatch):
    before = asyncio.all_tasks()
    exited = asyncio.Event()

    async def stall(*args):
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    monkeypatch.setattr(contract.request_limits.RequestLimits, "__call__", stall)
    monkeypatch.setattr(contract, "CASE_SECONDS", 0.02)
    receipt = await contract.verify()
    assert receipt["result"] == "FAIL" and receipt["totals"]["watchdog_timeouts"] == 1
    assert exited.is_set() and asyncio.all_tasks() == before
