"""Offline Q-R03 evidence and orchestration checks. No live process or network."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_execution_restart

    return verify_execution_restart


def test_frozen_timing_and_independent_clocks(trial):
    timing = json.loads((trial.drain.ROOT / "docs/transport/acceptance-gates.v1.json").read_text())["timing"]
    assert trial.RECONNECT == timing["fresh_client_reconnect_after_link_restoration_ms_max"] * 1_000_000
    assert trial.drain.CLEANUP == timing["owned_resource_cleanup_seconds_max"] * trial.SECOND
    assert trial.drain.DRAIN == timing["ready_to_drain_finite_stream_seconds_max"] * trial.SECOND
    assert trial.timeline(7, 7 + 10**10, 7 + 11 * 10**9, 7 + 13 * 10**9) == {
        "retired_ns": 10**10, "ready_ns": 11 * 10**9, "reconnect_ns": 2 * 10**9,
        "recovered_ns": 13 * 10**9,
    }


@pytest.mark.parametrize("times", [(1, 1, 2, 2_000_000_003), (0, 10_000_000_001, 11_000_000_000, 12_000_000_000),
                                   (3, 2, 4, 5), (0, 1, 2, 1), (0, 0, 1, True), (0, 0, 1, 2.0)])
def test_missing_or_late_observation_cannot_pass(trial, times):
    with pytest.raises(trial.CheckFailed):
        trial.timeline(*times)


@pytest.mark.parametrize("record", [b"", b"C", b"CCE", b"CEE", b"EC", b"CE"])
def test_both_lost_requests_must_have_exactly_one_effect(trial, tmp_path, record):
    (tmp_path / "effects").write_bytes(record)
    if record == b"CE":
        trial.effects(tmp_path, b"CE")
    else:
        with pytest.raises(trial.CheckFailed):
            trial.effects(tmp_path, b"CE")


@pytest.mark.parametrize("failure", ["none", "rewritten", "changed", "wrong-error", "success", "wrong-revision"])
def test_same_identifier_once_and_no_rewrite_after_restart(trial, monkeypatch, tmp_path, failure):
    path = tmp_path / "save"
    write = {"app_id": trial.managed.APP, "execution_id": "a" * 32, "revision": "before",
             "execution_version": 1, "state": {"name": "synthetic"}}
    path.write_text(json.dumps(write["state"]))
    stamp = trial.snapshot(path, write["state"])

    def retry(wire, token, request, version):
        assert token == "synthetic-token" and version == trial.diagnostics.VERSION
        assert request["params"] == {"name": trial.diagnostics.WRITE, "arguments": write}
        if failure == "rewritten":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
        if failure == "changed":
            path.write_text("{}")
        message = "Access denied" if failure == "wrong-error" else trial.UNKNOWN
        return {"result": {"isError": failure != "success", "content": [{"type": "text", "text": message}]}}

    rpc = Mock(side_effect=retry)
    monkeypatch.setattr(trial.diagnostics, "exchange_rpc", rpc)
    read = Mock(return_value={"state": write["state"], "revision": "x" if failure == "wrong-revision" else "after"})
    monkeypatch.setattr(trial.diagnostics, "invoke", read)
    args = (object(), "synthetic-token", write, path, stamp, "after")
    if failure == "none":
        trial.retry_once(*args)
    else:
        with pytest.raises(trial.CheckFailed):
            trial.retry_once(*args)
    rpc.assert_called_once()


def test_preflight_and_failed_attempt_disclose_no_raw_data(trial, monkeypatch):
    private = "sensitive path and input"
    monkeypatch.setattr(trial, "preflight", Mock(side_effect=trial.CheckFailed(private)))
    exercise = Mock(side_effect=RuntimeError(private))
    monkeypatch.setattr(trial, "exercise", exercise)
    blocked = trial.measure(None)
    exercise.assert_not_called()
    monkeypatch.setattr(trial, "preflight", Mock(return_value={"edge": {"sha256": "a" * 64}, "secret": private}))
    failed = trial.measure(None)
    exercise.assert_called_once()
    assert blocked["status"] == "BLOCKED" and failed["status"] == "FAIL"
    for report in (blocked, failed):
        assert report["release"] == "BLOCKED" and report["go_default"] is False
        assert private not in json.dumps(report)


@pytest.mark.parametrize("state", ["running", "exited", "wrong-exit"])
def test_launcher_observes_its_own_child_only(trial, monkeypatch, tmp_path, state):
    monkeypatch.setattr(trial, "signal", SimpleNamespace(SIGKILL=9))
    (tmp_path / "effects").write_bytes(b"CE")
    edge = Mock()
    edge.poll.side_effect = [1, 1] if state == "exited" else [None, -9]
    edge.wait.return_value = -trial.signal.SIGKILL if state == "running" else 0
    popen = Mock(return_value=edge)
    monkeypatch.setattr(trial.subprocess, "Popen", popen)
    status = trial.watch_edge(tmp_path)
    popen.assert_called_once_with([str(tmp_path / "edge")], cwd=tmp_path)
    if state == "exited":
        edge.kill.assert_not_called()
        edge.wait.assert_not_called()
    else:
        edge.kill.assert_called_once_with()
        edge.wait.assert_called_once_with(timeout=2)
    assert (status == 73) == (state == "running")
    assert (tmp_path / "exit").exists() == (state == "running")


def test_setup_failure_reaps_owned_handle_and_cannot_claim_listener_release(trial, monkeypatch, tmp_path):
    from contextlib import nullcontext

    instance = object.__new__(trial.Trial)
    instance.root, instance.env, instance.port = tmp_path, {}, 8000
    process = Mock(pid=8001)
    emergency = Mock()
    monkeypatch.setattr(trial.drain, "defer_interrupts", nullcontext)
    monkeypatch.setattr(trial.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(trial.drain, "ready", Mock(side_effect=trial.CheckFailed("startup")))
    monkeypatch.setattr(trial.drain, "emergency_stop", emergency)
    progress = {}
    with pytest.raises(trial.CheckFailed, match="startup"):
        instance.generation(0, progress)
    emergency.assert_called_once_with(process, tmp_path, [process.pid], {"recovery_attempted": False})
    assert progress["cleanup"] == "unconfirmed"


def test_empty_listener_inventory_cannot_confirm_failure_cleanup(trial, monkeypatch):
    instance = object.__new__(trial.Trial)
    instance.groups = [101, 102]
    monkeypatch.setattr(instance, "app_ports", Mock(return_value=[]))
    released = Mock()
    monkeypatch.setattr(trial.drain, "released", released)
    with pytest.raises(trial.CheckFailed):
        instance.released([8000, 8001])
    released.assert_not_called()


def test_all_child_ports_retired_including_first_failed_group(trial, monkeypatch, tmp_path):
    instance = object.__new__(trial.Trial)
    instance.root, instance.groups = tmp_path, [501, 502, 503]
    monkeypatch.setattr(instance, "app_ports", Mock(return_value=[8002, 8003]))
    released = Mock()
    monkeypatch.setattr(trial.drain, "released", released)
    instance.released([8000, 8001])
    assert [call.args for call in released.call_args_list] == [
        (tmp_path, 501, [8000, 8001, 8002], True), (tmp_path, 501, [8000, 8001, 8003], True),
    ]


@pytest.mark.parametrize("reason", ["input", "cleanup", "unfinished"])
def test_only_complete_matching_trial_can_pass(trial, monkeypatch, reason):
    inputs = {"edge": {"sha256": "a" * 64}}
    monkeypatch.setattr(trial, "preflight", Mock(side_effect=[inputs, {} if reason == "input" else inputs]))

    def incomplete(options, digest, progress):
        progress["cleanup"] = "unconfirmed" if reason == "cleanup" else "verified"
        return {}

    monkeypatch.setattr(trial, "exercise", incomplete)
    report = trial.measure(None)
    assert report["status"] == "FAIL" and "evidence" not in report


def test_received_durations_only_and_fixed_claims(trial, monkeypatch):
    private = "opaque-source-input"
    inputs = {"edge": {"sha256": "a" * 64}, "source": private}
    monkeypatch.setattr(trial, "preflight", Mock(return_value=inputs))

    def completed(options, digest, progress):
        progress.update(cleanup="verified", debug=private)
        return (10, 20, 15, 17), (21, 25, 29, 33), (34, 44, 47, 48), 9, 7, 12

    monkeypatch.setattr(trial, "exercise", completed)
    result = trial.measure(None)
    assert result["status"] == "PASS" and result["phase"] == "complete"
    assert result["release"] == "BLOCKED" and result["go_default"] is False
    assert private not in json.dumps(result)
    evidence = result["evidence"]
    assert evidence["managed_child"]["retired_ns"] == 10 and evidence["managed_child"]["http"] == 502
    assert evidence["go_edge"]["outcome"] == "lost" and evidence["go_edge"]["reconnect_ns"] == 4
    assert evidence["execution"]["outcome"] == "unknown" and evidence["execution"]["recovered_ns"] == 14
    assert evidence["final"]["cleanup_ns"] == 12 and evidence["final"]["live_groups"] == 0


@pytest.mark.parametrize("change", ["overlap", "late", "fabricated", "cleanup", "uncounted", "fraction"])
def test_timing_and_order_are_checked_again_at_publication(trial, change):
    times = [(10, 20, 15, 17), (21, 25, 29, 33), (34, 44, 47, 48), 9, 7, 12]
    index, value = {
        "overlap": (1, (18, 25, 29, 33)), "late": (3, trial.drain.DRAIN + 1), "fabricated": (3, 11),
        "cleanup": (5, 5), "uncounted": (4, True), "fraction": (5, 12.5),
    }[change]
    times[index] = value
    with pytest.raises(trial.CheckFailed):
        trial.evidence(*times)


def test_private_fixture_build_is_syntactic_and_pinned(trial, tmp_path):
    import ast

    root = tmp_path / "lab"
    root.mkdir()
    binary = tmp_path / "synthetic"
    binary.write_bytes(b"offline placeholder")
    trial.seed(root, binary, hashlib.sha256(binary.read_bytes()).hexdigest())
    source = (root / "apps" / trial.managed.APP / "server.py").read_text()
    assert source.index(trial.HOOK) < source.index('if __name__ == "__main__":')
    ast.parse(source)
    ast.parse((root / "watch.py").read_text())
    assert (root / "effects").read_bytes() == b""
    assert (root / "edge").read_bytes() == binary.read_bytes()
    assert "interrupt/{kind}" not in trial.managed.FIXTURE.read_text()
    changed = tmp_path / "changed"
    changed.mkdir()
    with pytest.raises(trial.CheckFailed):
        trial.seed(changed, binary, "0" * 64)
    assert not (changed / "supervise").exists()


@pytest.mark.parametrize("consistent_but_wrong", [True, False])
def test_commit_revision_must_identify_exact_saved_bytes(trial, monkeypatch, tmp_path, consistent_but_wrong):
    instance = object.__new__(trial.Trial)
    instance.wire, instance.grant = object(), {"key": "synthetic"}
    instance.path, instance.hidden, instance.saved = tmp_path / "save", [], {"revision": "before"}
    prepared = {"execution_version": 1, "execution_id": "b" * 32, "revision": "before"}
    raw = b'{"name": "synthetic-restart"}\n'
    revision = "f" * 64 if consistent_but_wrong else hashlib.sha256(raw).hexdigest()

    def invoke(wire, key, method, args, nonce):
        if method == trial.diagnostics.READ:
            return prepared if args.get("prepare_write") else {"revision": revision, "state": json.loads(raw)}
        instance.path.write_bytes(raw)
        return {**prepared, "saved": True, "outcome": "committed", "revision": revision}

    monkeypatch.setattr(trial.diagnostics, "invoke", invoke)
    if consistent_but_wrong:
        with pytest.raises(trial.CheckFailed):
            instance.commit()
    else:
        instance.commit()
        assert instance.saved["revision"] == hashlib.sha256(instance.path.read_bytes()).hexdigest()


def test_later_cleanup_failure_retains_only_bounded_partial_observations(trial, monkeypatch, tmp_path):
    from contextlib import nullcontext

    instance = object.__new__(trial.Trial)
    instance.root, instance.env, instance.port = tmp_path, {}, 8000
    private = "sensitive input"
    ownership = {"owner_reaped": True, "groups_gone": False, "recovery_attempted": True, "ledger_preserved": True}

    def emergency(engine, root, groups, receipt):
        receipt.update(ownership, path=private)
        raise trial.CheckFailed(private)

    def exercise(options, digest, progress):
        progress["phase"] = "execution_reconnect"
        trial.remember(progress, "managed_child", **trial.timeline(10, 12, 13, 14))
        trial.remember(progress, "go_edge", **trial.timeline(20, 26, 30, 32))
        trial.remember(progress, "execution", drain_ns=3, retired_ns=6, path=private, ready_ns=True)
        instance.generation(2, progress)

    monkeypatch.setattr(trial, "preflight", Mock(return_value={"edge": {"sha256": "a" * 64}}))
    monkeypatch.setattr(trial, "exercise", exercise)
    monkeypatch.setattr(trial.drain, "defer_interrupts", nullcontext)
    monkeypatch.setattr(trial.subprocess, "Popen", Mock(return_value=Mock(pid=8001)))
    monkeypatch.setattr(trial.drain, "ready", Mock(side_effect=trial.CheckFailed("startup")))
    monkeypatch.setattr(trial.drain, "emergency_stop", emergency)
    report = trial.measure(None)
    assert report["status"] == "FAIL" and report["release"] == "BLOCKED"
    assert report["phase"] == "execution_reconnect" and report["cleanup"] == "unconfirmed"
    assert "evidence" not in report and private not in json.dumps(report)
    assert report["partial"] == {
        "managed_child": trial.timeline(10, 12, 13, 14), "go_edge": trial.timeline(20, 26, 30, 32),
        "execution": {"drain_ns": 3, "retired_ns": 6}, "emergency_stop": ownership,
    }


def test_postflight_failure_retains_completed_cleanup_without_success_claims(trial, monkeypatch):
    def exercise(options, digest, progress):
        progress["cleanup"] = "verified"
        trial.remember(progress, "final", drain_ns=4, cleanup_ns=8)
        return (10, 20, 15, 17), (21, 25, 29, 33), (34, 44, 47, 48), 9, 4, 8

    monkeypatch.setattr(trial, "preflight", Mock(side_effect=[{"edge": {"sha256": "a" * 64}}, {}]))
    monkeypatch.setattr(trial, "exercise", exercise)
    report = trial.measure(None)
    assert report["status"] == "FAIL" and "evidence" not in report
    assert report["partial"] == {"final": {"drain_ns": 4, "cleanup_ns": 8}}
