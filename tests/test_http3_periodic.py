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
