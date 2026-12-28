"""Cross-check the original and optimized periodic P04 measurements."""
import importlib
import io
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
LAB = SCRIPTS/"http3-buffer-lab"


@pytest.fixture
def q(monkeypatch):
    for folder in (SCRIPTS, LAB, LAB/"isolated"):
        monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "7777")
    return importlib.import_module("queue_changes")


def test_profile_measures_every_transition_and_drains(q):
    profile = importlib.import_module("profile_queue_changes")
    result = profile.trial(fast=False, cycles=32)
    assert result["steps"] == 32*(4+2+2) + 32
    assert result["changes"] == 32*(4+2+2)
    assert result["peak"] == [32768, 32768]
    assert set(result["cpu_ns"]) == {"engine", "managed", "app"}
    assert min(result["cpu_ns"].values()) > 0


def test_equivalent_microprofile(q):
    result = importlib.import_module("profile_queue_changes").compare(20, 2, False)
    assert [row["fast"] for row in result["trials"]] == [False, True, True, False]
    assert len({row["state_sha256"] for row in result["trials"]}) == 1


def new_table(q, tmp_path, fast):
    folder = tmp_path/str(fast)
    folder.mkdir(mode=0o700)
    return q.Table(folder, create=True, fast=fast)


def test_fast_publication_matches_every_original_observation_and_reporting_window(q, tmp_path):
    import random

    staging = importlib.import_module("observe_engine").Staging
    providers = [staging(io.StringIO()) for _ in range(2)]
    owners = [object() for _ in range(16)]
    rng = random.Random(4857)
    with new_table(q, tmp_path, False) as ref, new_table(q, tmp_path, True) as opt:
        with q.Table(tmp_path/"True") as follower:
            assert follower.fast and not ref.fast
        for obj, table in zip(providers, (ref, opt), strict=True):
            obj.changes = table
            obj.next_report = 2**63
        for tick in range(512):
            person = rng.randrange(len(owners))
            names = q.ENGINE[:6] if person % 2 else q.ENGINE[6:]
            levels = {name: rng.choice([0, 0, 10, 15, 1000]) for name in names}
            for obj in providers:
                obj.update(owners[person], levels)
                obj.update(owners[person], dict(levels))
                if tick % 7 == 0:
                    obj.clear(owners[person])
            assert q.describe(ref.capture()) == q.describe(opt.capture())
            assert providers[0].gauges == providers[1].gauges
            if tick % 19 == 0:
                for obj in providers:
                    obj.report()
                    obj.next_report = 2**63
        for person in owners:
            for obj in providers:
                obj.clear(person)
            assert q.describe(ref.capture()) == q.describe(opt.capture())
        assert all(not v[0] for v in q.describe(opt.capture())["gauges"])


def test_fast_charge_screen_matches_each_slot_change_including_competing_owners(q, tmp_path):
    with new_table(q, tmp_path, False) as ref, new_table(q, tmp_path, True) as opt:
        version = 0
        for action, size in [("open", 0), ("move", 32768), ("move", 8192), ("move", 0), ("close", 0)]:
            for i in range(1, 18):
                version += 1
                for obj in (ref, opt):
                    obj.app(action, i.to_bytes(16, "little"), size*i, size, version)
                assert q.describe(ref.capture()) == q.describe(opt.capture())
        assert q.describe(opt.capture())["peak"] == [32768*153, 32768*17]


def test_fast_charges_include_all_and_only_credited_columns(q):
    import random

    rng = random.Random(54)
    for _ in range(256):
        data = [rng.getrandbits(19) for _ in range(q.SIZE//8)]
        assert q.costs(data) == q.fast_costs(data)


def test_fast_errors_poison_the_entire_provider_sample(q, tmp_path):
    with new_table(q, tmp_path, True) as opt:
        with pytest.raises(ValueError, match="sequence"):
            opt.engine_batch([("browser_bio_input", 0, 3, 3, 3, 1), ("browser_tls_total", 0, 3, 3, 3, 3)])
        with pytest.raises(ValueError, match="incomplete"):
            opt.capture()


def test_fast_rejects_unknown_publishers(q, tmp_path):
    with new_table(q, tmp_path, True) as opt:
        opt.words[15] = 2
        with pytest.raises(ValueError, match="format"):
            q.Table(tmp_path/"True")


@pytest.mark.parametrize("options", [
    {"queue_fast": True, "queue_changes": False}, {"queue_periodic": True, "queue_changes": False},
    {"queue_periodic": True, "queue_survey": True}, {"queue_fast": True, "dispatch": "private-control"},
    {"queue_periodic": True, "loss_every": 100}, {"queue_periodic": True, "direct_scan": True},
])
def test_extra_measurements_only_run_in_the_dedicated_private_profile(q, options):
    import argparse

    module = importlib.import_module("verify_http3_resource_policy")
    base = {"queue_changes": True, "dispatch": "private", "direct_scan": False, "cancel_repetitions": 0,
            "joint": True, "backpressure": True, "live_buffers": True, "tcp_unsent": True, "loss_every": 200}
    parser = argparse.ArgumentParser()
    module.validate_dedicated_options(argparse.Namespace(**base, queue_fast=True, queue_periodic=True), parser)
    with pytest.raises(SystemExit):
        module.validate_dedicated_options(argparse.Namespace(**(base | options)), parser)


def test_fixed_cadence_has_no_trigger_and_records_real_surrounding_revisions(q, tmp_path, monkeypatch):
    import time

    survey = importlib.import_module("queue_survey")
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as writer, q.Table(tmp_path) as reader:
        class Fake:
            def capture(self):
                return ()

            def decode(self, raw, hops):
                writer.engine("browser_tls_total", 0, 12, 12, 12, 1)
                return {}, {}, 0

        def unexpected(_):
            pytest.fail("fixed clock used activity information")

        monkeypatch.setattr(survey, "trigger", unexpected)
        result = survey.periodic_attempt(reader, Fake(), {}, 0, time.monotonic_ns())
        assert result["regular"] and result["same"]
        assert result["outer"] == [[0]*8, [0]*8]
        at = result["outer_ns"]
        assert result["time_ns"][0] - at[1] >= survey.PAD_NS
        assert at[2] - result["time_ns"][3] >= survey.PAD_NS
        assert q.describe(writer.capture())["steps"] == 1
        with writer.write():
            skipped = survey.periodic_attempt(reader, Fake(), {}, 1, time.monotonic_ns())
        assert skipped["skip"] == "contended" and skipped["outer"] == [None, None]


def test_fixed_reader_observes_motion_during_both_pads_even_if_levels_return(q, tmp_path, monkeypatch):
    import time

    survey = importlib.import_module("queue_survey")
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as writer, q.Table(tmp_path) as reader:
        class Fake:
            def capture(self):
                return ()

            def decode(self, raw, hops):
                return {}, {}, 0

        sleep = time.sleep

        def wait(seconds):
            writer.managed("managed_read_queue", 0, 27, 27, 27)
            writer.managed("managed_read_queue", 27, 0, 0, 0)
            sleep(seconds)

        monkeypatch.setattr(survey.time, "sleep", wait)
        result = survey.periodic_attempt(reader, Fake(), {}, 1, time.monotonic_ns())
        assert result["first"] == result["last"] and result["same"]
        assert result["outer"][0][0] == 0 and result["outer"][1][0] == 4
        assert result["first"]["steps"] == result["first"]["managed"] == 2


def test_fixed_periods_are_independent_of_data_and_missing_ticks_are_retained(q, tmp_path, monkeypatch):
    import gzip
    import json

    survey = importlib.import_module("queue_survey")

    class Stop:
        rounds = 0

        def is_set(self):
            return self.rounds >= 3

        def wait(self, _):
            return False

    class FakeSource:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    stop = Stop()

    def fixed(reader, source, hops, tick, t0):
        stop.rounds += 1
        if tick == 1:
            return {"tick": tick, "time": t0, "skip": "contended"}
        return {"tick": tick, "regular": True, "last": {}, "raced": 0}

    times = iter(survey.PERIOD_NS*tick for tick in [0, 0, 1, 1, 2, 4])
    monkeypatch.setattr(survey, "periodic_attempt", fixed)
    monkeypatch.setattr(survey, "Source", FakeSource)
    monkeypatch.setattr(survey.os, "sched_getaffinity", lambda _: {0}, raising=False)
    monkeypatch.setattr(survey.time, "monotonic_ns", lambda: next(times))
    path = tmp_path/survey.FILE
    receipt = survey.collect(None, {}, 0, stop, path, periodic=True)
    assert (receipt["ticks"], receipt["dumps"], receipt["skipped"]) == (3, 2, 2)
    assert receipt["pad_ns"] == 3_000_000 and receipt["stride"] == 1 and receipt["step_ns"] == 20_291_667
    with gzip.open(path, "rt") as source:
        assert [json.loads(line)["tick"] for line in source] == [0, 1, 4]


def test_optimized_and_original_ssl_samples_are_identical_even_on_empty_updates(q, tmp_path):
    from types import SimpleNamespace

    observer = importlib.import_module("observe_engine")

    class Protocol:
        _incoming = SimpleNamespace(pending=0)
        _outgoing = SimpleNamespace(pending=0)
        _write_buffer_size = 0
        _sslobj = SimpleNamespace(pending=lambda: 0)

    with new_table(q, tmp_path, False) as ref, new_table(q, tmp_path, True) as opt:
        a, b = observer.Staging(io.StringIO()), observer.Staging(io.StringIO())
        a.changes, b.changes = ref, opt
        for port in (observer.MCP, observer.MCP + 1):
            protocol = Protocol()
            for n in (0, 0, 0, 10, 20, 20, 8192, 0, 0):
                protocol._transport = SimpleNamespace(
                    get_extra_info=lambda _, port=port: ("localhost", port),
                    get_write_buffer_size=lambda n=n: n+1 if n else 0,
                )
                protocol._write_buffer_size = n
                protocol._incoming.pending = n*2
                for stage in (a, b):
                    observer.sample(protocol, staging=stage)
                assert a.gauges == b.gauges and a.live == b.live
                assert q.describe(ref.capture()) == q.describe(opt.capture())
        assert len(a.gauges) == len(q.ENGINE) and not a.live
