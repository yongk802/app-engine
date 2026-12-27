"""Conservation and cross-checks for the opt-in private queue observer."""
import importlib
import os
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"
LAB = SCRIPTS/"http3-buffer-lab"


@pytest.fixture
def q(monkeypatch):
    for folder in (SCRIPTS, LAB, LAB/"isolated"):
        monkeypatch.syspath_prepend(str(folder))
    return importlib.import_module("queue_changes")


@pytest.fixture
def table(q, tmp_path):
    tmp_path.chmod(0o700)
    with q.Table(tmp_path, create=True) as table:
        yield table


def test_fixed_private_table_never_exports_association_tags(q, table, tmp_path):
    token = b"0123456789abcdef"
    with q.Table(tmp_path) as other:
        other.app("open", token, 0, 0, 1)
        other.app("move", token, 100, 0, 101)
        snapshot = q.describe(table.capture())
        assert snapshot["unmatched"] == [0, 1]
        assert snapshot["slots"] == [[0, 0, 0, 100, 0, 0, 0]]
        assert token.decode() not in str(snapshot) and token.hex() not in str(snapshot)
        other.app("move", token, 100, 160, 102)
        other.app("move", token, 100, 0, 103)
        other.app("close", token, 0, 0, 104)
    row = q.describe(table.capture())
    assert row["steps"] == 5 and row["versions"] == [0, 104, 0, 0, 0]
    assert row["peak"] == [100, 100]
    assert row["gauges"][2] == [0, 0, 2, 100, 100, 100, 100]
    assert row["gauges"][3] == [0, 0, 2, 160, 160, 160, 160]
    assert row["opens"] == [0, 0, 1, 1]
    assert row["slots"] == []
    assert (tmp_path/q.FILE).stat().st_size == q.SIZE


def test_a_return_to_the_same_level_between_samples_is_a_change(q, table):
    before = table.capture()
    table.engine("browser_bio_input", 0, 51, 51, 51, 1)
    table.engine("browser_bio_input", 51, 0, 0, 0, 2)
    after = table.capture()
    assert q.describe(before)["versions"] != q.describe(after)["versions"]
    assert q.describe(after)["gauges"][q.INDEX["browser_bio_input"]] == [0, 0, 2, 51, 51, 51, 51]


def test_readers_never_block_or_relabel_a_partial_update(q, table, tmp_path):
    with q.Table(tmp_path) as reader:
        with table.write():
            assert reader.capture() is None
        with pytest.raises(ValueError):
            table.engine("browser_tls_total", 0, 1, 2, 1, 1)
        with pytest.raises(ValueError):
            reader.capture()


def test_no_unbounded_slots_unmatched_removals_or_invalid_queue_sizes(q, table):
    def tag(n):
        return n.to_bytes(16, "little")
    for n in range(1, 65):
        table.app("open", tag(n), 0, 0, n)
    assert len(q.describe(table.capture())["slots"]) == 64
    with pytest.raises(ValueError):
        table.app("open", tag(65), 0, 0, 65)


@pytest.mark.parametrize("action", ["close", "move", "other"])
def test_missing_owner_fails_closed(table, action):
    with pytest.raises(ValueError):
        table.app(action, bytes(range(16)), 0, 0, 1)


def test_symlink_or_world_readable_table_cannot_join(q, table, tmp_path):
    path = tmp_path/q.FILE
    path.chmod(0o644)
    with pytest.raises(ValueError):
        q.Table(tmp_path)
    saved = path.with_suffix(".bak")
    path.rename(saved)
    saved.chmod(0o600)
    path.symlink_to(saved)
    with pytest.raises(OSError):
        q.Table(tmp_path)
    if os.name == "posix":
        tmp_path.chmod(0o755)
        with pytest.raises(ValueError):
            q.Table(tmp_path)


def test_overlay_needs_a_complete_preexisting_joint_measurement(q):
    overlay = importlib.import_module("changes_overlay")
    with pytest.raises(ValueError):
        overlay.meter("unrecognized version")
    with pytest.raises(ValueError):
        overlay.edge("no credit slots")
    builder = importlib.import_module("build_overlay")
    with pytest.raises(ValueError):
        builder.create_overlay(Path("."), changes=True)


def test_engine_update_accounts_for_owner_reduction_without_an_export(q, table, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT", "7777")
    wrapper = importlib.import_module("observe_engine")
    staging = wrapper.Staging()
    staging.changes = table
    one, two = object(), object()
    field = "browser_tls_total"
    staging.update(one, {field: 500})
    staging.update(two, {field: 400})
    staging.clear(one)
    row = q.describe(table.capture())
    assert row["gauges"][q.INDEX[field]] == [400, 400, 3, 900, 500, 900, 500]
    staging.clear(two)
    assert q.describe(table.capture())["versions"][4] == staging.version == 4


def test_credit_shifts_and_release_do_not_leave_a_live_slot(q, table):
    import asyncio

    credit = importlib.import_module("credited_app")
    joint = importlib.import_module("joint_probe")
    monitor = joint.Producer.__new__(joint.Producer)
    monitor.live, monitor.queues, monitor.changes = {}, None, table
    meter = monitor.meter = credit.ProducerMeter()

    async def exercise():
        reader = asyncio.StreamReader()
        window = meter.open(reader)
        upload = credit.UploadReceiver(None, None, meter)
        monitor.attach(window, b"a"*32, upload)
        window.charge(16384)
        reader.feed_data(credit.ACK.pack(16384))
        await window.finish()
        window.charge(9)
        monitor.detach(window)
        window.close()

    asyncio.run(exercise())
    row = q.describe(table.capture())
    assert row["gauges"][2] == [0, 0, 4, 16393, 16393, 16384, 16384]
    assert row["versions"][1] == 2+16393+16384
    assert not row["slots"]
