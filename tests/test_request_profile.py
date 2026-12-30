"""Deterministic fixture and receipt checks only. No timings or real service."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import profile_request_cost

    return profile_request_cost


def test_fixed_offer_counts_and_alternating_order(profile):
    assert profile.schedule(20, 1) == ("accounts", "plain", "limited")
    assert profile.schedule(20, 2) == ("accounts", "limited", "plain")
    assert profile.COUNTS == {"accounts": 102, "plain": 2, "limited": 2}
    for invalid in ((0, 1), (101, 1), (2, 0), (2, 11), (True, 2)):
        with pytest.raises(ValueError):
            profile.schedule(*invalid)


def test_synthetic_holders_have_stable_shape_and_verified_lookup(profile):
    old, current = (profile.fixture(epoch) for epoch in (1_700_000_000, 1_800_000_000))
    assert old.replace(b"1700000000", b"1800000000") == current
    assert all(token.encode() not in current for token in profile.TOKENS)
    assert len(json.loads(current)["players"]) == 1
    accounts = Mock()
    accounts.resolve.side_effect = [profile.expected(i) for i in (0, 1, 1, 0)]
    profile.lookups(accounts, 2)
    with pytest.raises(ValueError):
        profile.lookups(accounts, 2)
    assert [call.args[0] for call in accounts.resolve.call_args_list] == [*profile.TOKENS, profile.TOKENS[0]]


@pytest.mark.asyncio
async def test_receive_fixture_uses_every_budgeted_chunk_and_rejects_short_read(profile):
    calls = []

    async def sink(scope, receive, send):
        assert dict(scope["headers"])[b"content-length"] == b"1048576"
        for i in range(64):
            message = await receive()
            assert message["more_body"] == (i != 63)
            assert message["body"] == b"\xa5" * 16384
        calls.append(scope["path"])

    await profile.uploads(sink, 2)
    assert len(calls) == 2 and all(path.endswith("/proxy/upload") for path in calls)

    async def incomplete(scope, receive, send):
        await receive()

    with pytest.raises(ValueError):
        await profile.uploads(incomplete, 1)


def test_receipt_uses_thread_cost_and_rejects_clock_regression(profile):
    assert profile.elapsed((20, 30), (32, 90), 2) == {
        "operations": 2, "cpu_ns": 12, "elapsed_ns": 60, "cpu_ns_per_op": 6,
    }
    with pytest.raises(ValueError):
        profile.elapsed((1, 20), (10, 10), 1)


@pytest.mark.asyncio
async def test_changed_inputs_never_publish_a_success(profile, monkeypatch):
    monkeypatch.setattr(profile, "inputs", Mock(side_effect=[{"revision": "first"}, {"revision": "second"}]))
    result = {"private": "never export this"}
    async def fake(cycles, order):
        return result

    monkeypatch.setattr(profile, "run", fake)
    with pytest.raises(ValueError):
        await profile.measure(4, 2)


@pytest.mark.asyncio
async def test_count_only_observation_restores_callback_on_failure(profile, monkeypatch):
    setter = Mock()
    monkeypatch.setattr(profile.sys, "getprofile", lambda: None)
    monkeypatch.setattr(profile.sys, "setprofile", setter)
    monkeypatch.setattr(profile, "lookups", Mock(side_effect=ValueError("fixture mismatch")))
    with pytest.raises(ValueError, match="fixture mismatch"):
        await profile.observations(None, None)
    assert setter.call_count == 2
    assert setter.call_args.args == (None,)


@pytest.mark.asyncio
async def test_fixed_scope_matching_inputs_and_no_credential_output(profile, monkeypatch):
    inputs = {"source": "b" * 40, "fixture_sha256": "c" * 64}
    monkeypatch.setattr(profile, "inputs", Mock(return_value=inputs))

    async def fake(cycles, order):
        assert cycles == 20 and order == ("accounts", "limited", "plain")
        return {"cold": {}, "warm": {}, "calls_per_cycle": {}}

    monkeypatch.setattr(profile, "run", fake)
    receipt = await profile.measure(20, 2)
    assert receipt["source_inputs"] == inputs and receipt["chunks"] * receipt["chunk_bytes"] == 1 << 20
    assert all(token not in json.dumps(receipt) for token in profile.TOKENS)
