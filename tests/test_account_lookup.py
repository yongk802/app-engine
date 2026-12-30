"""Offline account transactions in a synthetic private directory."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app_engine import account_lock, public_origin
from app_engine.account_lock import account_transaction
from app_engine.public_origin import Accounts

NOW = 1_700_000_000


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(public_origin, "time", SimpleNamespace(time=lambda: NOW))
    state = Accounts.load(tmp_path)

    def session(label):
        return {"hash": hashlib.sha256(label.encode()).hexdigest(), "last_seen": NOW}

    state.data["admin"]["sessions"] = [session("owner")]
    state.data["players"] = [{"id": "p_demo", "name": "demo", "apps": ["demo"], "sessions": [session("player")]}]
    state.save()
    return state


def test_outer_lookups_force_one_read_and_one_lock_each(accounts, monkeypatch):
    refresh = Mock(wraps=accounts.refresh)
    lock = Mock(wraps=account_lock.account_file_lock)
    monkeypatch.setattr(accounts, "refresh", refresh)
    monkeypatch.setattr(account_lock, "account_file_lock", lock)
    assert accounts.resolve("owner").owner
    assert accounts.resolve("player").may_open("demo")
    assert refresh.call_args_list == [call(force=True)] * 2
    assert lock.call_args_list == [call(accounts.path)] * 2
    assert accounts._transaction_depth == 0


def test_only_missing_parent_needs_mkdir(tmp_path, monkeypatch):
    parent = tmp_path / "fresh"
    state = Accounts.load(parent)
    calls = []
    mkdir = Path.mkdir

    def observe(path, *args, **kwargs):
        if path == parent:
            calls.append(kwargs)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", observe)
    assert state.resolve("absent") is None
    assert state.resolve("absent") is None
    assert calls == [{"parents": True, "exist_ok": True, "mode": 0o700}]
    lock = parent / ".players.lock"
    assert lock.is_file()
    if os.name == "posix":
        assert not lock.stat().st_mode & 0o077


def test_same_timestamp_replacement_cannot_preserve_access(accounts):
    stamp = accounts.path.stat().st_mtime_ns
    data = json.loads(accounts.path.read_bytes())
    data["players"][0]["disabled"] = True
    data["admin"]["sessions"] = []
    path = accounts.path.with_suffix(".replacement")
    path.write_text(json.dumps(data))
    os.utime(path, ns=(stamp, stamp))
    path.replace(accounts.path)
    assert accounts.path.stat().st_mtime_ns == accounts.stamp
    assert accounts.resolve("owner") is None
    assert accounts.resolve("player") is None


@pytest.mark.parametrize("outer_refresh", [True, False])
def test_nested_lookup_preserves_outer_changes_and_conditional_refresh(accounts, monkeypatch, outer_refresh):
    lock = Mock(wraps=account_lock.account_file_lock)
    monkeypatch.setattr(account_lock, "account_file_lock", lock)
    if not outer_refresh:
        # The outer operation may intentionally skip its own file refresh.
        accounts.data["players"][0]["apps"] = []
        accounts.stamp = -1

    @account_transaction(refresh=outer_refresh)
    def outer(state):
        if outer_refresh:
            state.data["players"][0]["apps"] = []
        assert state.resolve("player").may_open("demo") == (not outer_refresh)
        raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        outer(accounts)
    assert accounts._transaction_depth == 0
    lock.assert_called_once_with(accounts.path)
    assert accounts.resolve("player").may_open("demo")


def test_malformed_enabled_holder_still_rejected_before_owner_match(accounts):
    accounts.data["players"][0].pop("name")
    accounts.save()
    with pytest.raises(KeyError, match="name"):
        accounts.resolve("owner")
    assert accounts._transaction_depth == 0
    accounts.data["players"][0]["disabled"] = True
    accounts.save()
    assert accounts.resolve("owner").owner


def test_non_missing_lock_errors_do_not_trigger_retry(accounts, monkeypatch):
    opened = Mock(side_effect=PermissionError("denied"))
    monkeypatch.setattr(account_lock, "os", SimpleNamespace(open=opened, O_CREAT=os.O_CREAT, O_RDWR=os.O_RDWR))
    with pytest.raises(PermissionError):
        accounts.resolve("owner")
    opened.assert_called_once()
    assert accounts._transaction_depth == 0


@pytest.mark.parametrize("age", [3600, 3601, public_origin.SESSION_LIFETIME])
def test_lookup_preserves_renewal_and_expiry(accounts, age):
    accounts.data["admin"]["sessions"][0]["last_seen"] = NOW - age
    accounts.save()
    resolved = accounts.resolve("owner")
    if age >= public_origin.SESSION_LIFETIME:
        assert resolved is None
    else:
        assert resolved.owner
    entry, = json.loads(accounts.path.read_bytes())["admin"]["sessions"]
    assert entry["last_seen"] == (NOW if age == 3601 else NOW - age)
    assert accounts._transaction_depth == 0


def test_bad_input_and_unreadable_records_do_not_reuse_state(accounts):
    for token in (None, 1, "", "x" * 257):
        assert accounts.resolve(token) is None
    assert accounts.resolve("owner").owner
    accounts.path.write_bytes(b"{")
    assert accounts.resolve("owner") is None
    accounts.path.unlink()
    assert accounts.resolve("player") is None
