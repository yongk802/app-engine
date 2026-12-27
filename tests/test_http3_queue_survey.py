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
