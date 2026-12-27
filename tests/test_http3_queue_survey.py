"""Independent whole-socket collection tests, with synthetic multipart kernel messages."""
import importlib
import socket
import struct
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"


@pytest.fixture
def survey(monkeypatch):
    for path in (SCRIPTS, SCRIPTS/"http3-buffer-lab", SCRIPTS/"http3-buffer-lab/isolated"):
        monkeypatch.syspath_prepend(str(path))
    return importlib.import_module("queue_survey")


class Socket:
    def __init__(self, series):
        self.parts = iter(series)
        self.sent = 0

    def sendto(self, msg, address):
        assert address == (0, 0) and len(msg) == 72
        self.sent += 1

    def recvmsg(self, size):
        return next(self.parts)


def packet(kind, data, *, seq=31, flags=2):
    return struct.pack("=IHHII", 16+len(data), kind, flags, seq, 0) + data


def test_captures_all_datagrams_before_decoding_and_checks_completion(survey):
    one = packet(20, bytes(72))
    end = packet(3, bytes(4))
    sock = Socket([(one, [], 0, (0, 0)), (one+end, [], 0, (0, 0))])
    parts = survey.dump(sock, 31, True)
    assert sock.sent == 1 and parts == [one, one+end]
    assert list(survey.messages(parts, 31)) == [bytes(72)]*2
    for bad in ([one], [end, end], [packet(3, bytes(4), seq=999)], [one+packet(3, bytes(4), flags=16)]):
        with pytest.raises(ValueError):
            list(survey.messages(bad, 31))


@pytest.mark.parametrize(("pid", "flag"), [(7, 0), (0, socket.MSG_TRUNC)])
def test_never_accepts_a_foreign_or_truncated_packet(survey, pid, flag):
    sock = Socket([(packet(3, b""), [], flag, (pid, 0))])
    with pytest.raises(ValueError):
        survey.dump(sock, 31, False)


def test_mandatory_snapshots_and_activity_triggers_use_only_the_first_image(survey, tmp_path):
    q = survey.q
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as table:
        assert survey.trigger(table.capture()) == (0, 0)
        table.app("open", b"a"*16, 0, 0, 1)
        table.app("move", b"a"*16, 567, 0, 568)
        assert survey.trigger(table.capture()) == (567, 0)
        table.engine("browser_tls_total", 0, 127, 127, 127, 1)
        image = table.capture()
        assert survey.trigger(image) == (567, 127)
        row = survey.packed(image)
        assert "a"*16 not in str(row) and (b"a"*16).hex() not in str(row)
        assert row["versions"] == [0, 568, 0, 0, 1]
        assert row["steps"] == 3
        assert row["slots"] == [[0, 0, 0, 567, 0, 0, 0]]


def test_kernel_read_and_decoding_never_lock_a_publisher(survey, tmp_path):
    q = survey.q
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as writer, q.Table(tmp_path) as reader:
        class Fake:
            def capture(self):
                writer.engine("browser_tls_total", 0, 10, 10, 10, 1)
                writer.engine("browser_tls_total", 10, 0, 0, 0, 2)
                return ()

            def decode(self, data, hops):
                writer.engine("browser_tls_total", 0, 14, 14, 14, 3)
                return {}, {}, 0

        result = survey.attempt(reader, Fake(), {}, 0, 1, regular=True)
        assert result["first"]["steps"] == 0 and result["last"]["steps"] == 2
        assert not result["same"] and result["regular"]
        with writer.write():
            skipped = survey.attempt(reader, Fake(), {}, 1, 2, regular=True)
            assert skipped["skip"] == "contended"


def test_independent_reader_needs_the_queue_ledger(survey):
    import argparse

    run = importlib.import_module("verify_http3_resource_policy")
    missing = argparse.Namespace(queue_survey=True, queue_changes=False, direct_scan=False, cancel_repetitions=0)
    with pytest.raises(SystemExit):
        run.validate_dedicated_options(missing, argparse.ArgumentParser())


def test_inactive_ticks_and_reader_contention_remain_countable(survey, tmp_path):
    q = survey.q
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as writer, q.Table(tmp_path) as reader:
        row = survey.attempt(reader, None, {}, 11, 12, regular=False)
        assert row == {"skip": "inactive", "time": 12, "levels": (0, 0), "tick": 11}
        with writer.write():
            row = survey.attempt(reader, None, {}, 12, 13, regular=False)
        assert row == {"skip": "contended", "time": 13, "tick": 12}
        assert survey.advance(11, row) == 11
        row = {"last": None, "tick": 12*survey.STRIDE, "raced": 0}
        assert survey.advance(11, row) == 11
        assert survey.advance(11, row | {"last": {}, "raced": 1}) == 11
        assert survey.advance(11, row | {"last": {}}) == 12


def test_event_clock_retains_lost_ticks_and_only_moves_after_complete_reads(survey, monkeypatch, tmp_path):
    import gzip
    import json

    class Stop:
        rounds = 0

        def is_set(self):
            return self.rounds >= 4

        def wait(self, _):
            return False

    class FakeSource:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    stop = Stop()
    clock = iter([i*survey.STEP_NS for i in (0, 0, 1, 1, 2, 4, 5, 5)])

    def fake(reader, source, hops, tick, t0, *, regular):
        stop.rounds += 1
        if tick == 0:
            return {"tick": tick, "time": t0, "skip": "contended"}
        return {"tick": tick, "regular": regular, "last": {}, "raced": 0}

    monkeypatch.setattr(survey, "attempt", fake)
    monkeypatch.setattr(survey, "Source", FakeSource)
    monkeypatch.setattr(survey.os, "sched_getaffinity", lambda _: {0}, raising=False)
    monkeypatch.setattr(survey.time, "monotonic_ns", lambda: next(clock))
    path = tmp_path / survey.FILE
    result = survey.collect(None, {}, 0, stop, path)
    assert result["bytes"] == path.stat().st_size and result["skipped"] == 2
    assert result["dumps"] == 3 and result["ticks"] == 4
    with gzip.open(path, "rt") as source:
        rows = [json.loads(line) for line in source]
    assert [r["tick"] for r in rows] == [0, 1, 4, 5]
    assert [r["regular"] for r in rows[1:]] == [True, False, False]


@pytest.fixture
def analysis(survey):
    return importlib.import_module("http3_queue_survey_analysis")


def snapshot(survey):
    q = survey.q
    levels = [0] * (len(q.NAMES)*2)
    levels[4:6] = [22, 22]
    i = 2*q.INDEX["stream_send_total"]
    levels[i:i+2] = [11, 11]
    return {"steps": 4, "versions": [1, 23, 0, 1, 0], "managed": 0,
            "unmatched": [0, 0], "slots": [[3, 0, 0, 22, 0, 0, 0]], "levels": levels}


def reading(survey, analysis):
    states = [snapshot(survey) for _ in range(2)]
    queues = {k: [1]+[0]*8 for k in analysis.REQUIRED}
    queues["managed_app:engine"][1] = 22
    return {"tick": 0, "time_ns": [1, 2, 3, 4], "first": states[0], "last": states[1],
            "regular": True, "same": True, "raced": 0, "kernel": queues, "stack": dict.fromkeys(analysis.account.NETWORK, 0)}


def test_original_witness_is_stricter_with_new_bridge_revisions(survey, analysis):
    captured = reading(survey, analysis)
    row = analysis.observation(captured, 1, 0)
    assert row["stable"] and analysis.account.private_backlog(row)
    captured["last"]["managed"] = 2
    captured["last"]["steps"] += 2
    with pytest.raises(ValueError):
        analysis.observation(captured, 1, 0)
    captured["same"] = False
    row = analysis.observation(captured, 1, 0)
    assert not row["stable"] and not analysis.account.private_backlog(row)


def test_absent_endpoint_or_ack_alone_never_qualifies(survey, analysis):
    captured = reading(survey, analysis)
    captured["kernel"]["managed_app:engine"][1:3] = [0, 500]
    assert not analysis.account.private_backlog(analysis.observation(captured, 1, 0))
    del captured["kernel"]["public_udp:edge"]
    with pytest.raises(ValueError):
        analysis.observation(captured, 1, 0)


def test_missing_registry_entry_or_wrong_trigger_must_fail(survey, analysis):
    captured = reading(survey, analysis)
    captured["first"]["levels"][4] = 0
    with pytest.raises(ValueError):
        analysis.observation(captured, 1, 0)
    captured = reading(survey, analysis)
    captured["regular"] = False
    for item in ("first", "last"):
        captured[item]["levels"][2*survey.q.INDEX["stream_send_total"]:] = [0]*(
            2*(len(survey.q.NAMES)-survey.q.INDEX["stream_send_total"]))
    with pytest.raises(ValueError):
        analysis.observation(captured, 1, 0)


def test_profiler_overlap_is_disclosed(survey, analysis):
    times = [(10, 11), (19, 27)]
    assert analysis.overlaps(times, 6, 10)
    assert analysis.overlaps(times, 12, 21)
    assert analysis.overlaps(times, 23, 25)
    assert not analysis.overlaps(times, 12, 18)


def test_incomplete_read_still_exposes_a_counterexample(survey, analysis):
    captured = reading(survey, analysis)
    captured.update(same=False, last=None)
    captured["kernel"]["managed_app:engine"][4] = 300000
    row = analysis.observation(captured, 1, 0)
    assert analysis.exposure(row)
    assert not analysis.complete(captured)


def test_replay_accounts_for_every_tick_and_excludes_overlapping_private_probes(survey, analysis, tmp_path):
    import gzip
    import json

    source = tmp_path / survey.FILE
    first = reading(survey, analysis)
    no_read = {"tick": 1, "time": survey.STEP_NS, "skip": "inactive", "levels": [0, 0]}
    last = reading(survey, analysis)
    last.update(tick=4, regular=False, time_ns=[4*survey.STEP_NS+t for t in range(4)])
    with gzip.open(source, "wt") as out:
        for row in (first, no_read, last):
            out.write(json.dumps(row)+"\n")
    receipt = {"origin_ns": 0, "step_ns": survey.STEP_NS, "stride": survey.STRIDE, "ticks": 3, "skipped": 2,
               "dumps": 2, "bytes": source.stat().st_size}
    rows, stats = analysis.decode(source, receipt)
    assert len(rows) == 2 and stats["inactive"] == 1 and stats["complete"] == 2
    bins = analysis.independent(rows, [(1, 7)], 0, 1)
    assert bins["paired"] == bins["witnesses"] == [1]
    assert bins["overlapping"] == 1
    for k in ("ticks", "skipped", "dumps", "bytes"):
        with pytest.raises(ValueError):
            analysis.decode(source, receipt | {k: receipt[k]+1})


def test_regularity_is_decided_without_reading_the_socket(survey, analysis):
    row = reading(survey, analysis)
    assert analysis.counts(row, 0, -1, -1) == (0, 0)
    with pytest.raises(ValueError):
        analysis.counts(row | {"regular": False}, 0, -1, -1)
    with pytest.raises(ValueError):
        analysis.counts({"skip": "inactive", "levels": [32, 0], "time": 1, "tick": 0}, 0, -1, -1)


def test_full_survey_is_not_a_substitute_for_the_matched_result(analysis):
    module = importlib.import_module("summarize_http3_queue_survey")
    full = {"covered": True, "valid": True, "private_backlog_per_bin": [1]*6, "fully_paired_samples": 2}
    independent = {"witnesses": [1]*6, "paired": [0, 0, 1, 0, 1, 0]}
    assert module.coverage(full, independent)
    assert not module.coverage(full, independent | {"witnesses": [1, 1, 0, 1, 1, 1]})
    assert not module.coverage(full | {"valid": False}, independent)
    assert not module.coverage(full | {"covered": False}, independent)
    assert not module.coverage(full | {"fully_paired_samples": 0}, independent)
    assert not module.coverage(full, independent | {"paired": [0]*6})
    assert not module.coverage(full | {"private_backlog_per_bin": [1]*5}, independent)


def test_linux_raw_and_full_sockets_follow_each_consumed_slice(survey):
    import sys

    if sys.platform != "linux" or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}:
        pytest.skip("live counters require the networkless Linux verifier")
    wire = importlib.import_module("queue_kernel")
    with socket.socket() as listener, socket.socket() as writer, wire.netlink() as exact, wire.netlink() as full:
        full.settimeout(2)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        writer.connect(listener.getsockname())
        with listener.accept()[0] as reader:
            writer.sendall(bytes(12345))
            key = wire.key_for(reader)
            for i in range(3):
                seq = i+1
                a = wire.direct(reader)
                b = wire.exact(exact, key, seq)
                batch = survey.dump(full, seq, True)
                msg, = [m for m in survey.messages(batch, seq) if m[4:40] == key]
                assert wire.exact_data(msg, key) == b
                assert wire.status([a, b, wire.direct(reader)], i*2048) == "ok"
                assert a[2] == 12345-i*2048
                assert len(reader.recv(2048)) == 2048


def test_overlap_sensitivity_uses_both_sides_of_the_original_probe(survey, analysis):
    captured = reading(survey, analysis)
    rows = [analysis.observation(captured, 1, 0)]
    rows[0]["regular"] = False
    probes = [(1_000_003, 1_000_011)]
    assert analysis.independent(rows, probes, 0, 1)["witnesses"] == [1]
    assert analysis.independent(rows, probes, 0, 1, guard_ns=1_000_000)["witnesses"] == [0]
    rows[0]["time_ns"] = [4_000_000+n for n in (0, 1, 2, 3)]
    assert analysis.independent(rows, probes, 0, 1, guard_ns=1_000_000)["witnesses"] == [1]
    assert analysis.independent(rows, probes, 0, 1, guard_ns=5_000_000)["witnesses"] == [0]
