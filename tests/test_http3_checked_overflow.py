"""Check that overflow measurements cannot count incomplete work."""
from collections import Counter
from pathlib import Path

import pytest


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_checked_overflow
    return run_http3_checked_overflow


def test_schedule(trial):
    probe, *blocks = trial.schedule()
    assert probe["number"] == 0 and probe["n"] == 32
    assert len(blocks) == 12
    assert Counter(s["order"][0] for s in blocks) == {"checked": 6, "ordinary": 6}
    for i, spec in enumerate([probe, *blocks]):
        assert set(spec["order"]) == {"checked", "ordinary"} and len(spec["order"]) == 2
        assert spec["number"] == i and spec["n"] == (256 if i else 32)
        assert len(spec["cells"]) == len({trial.screen.cell_key(c) for c in spec["cells"]}) == 6
        assert all(c["mode"] == "warm" and c["workers"] == 16 for c in spec["cells"])
        assert Counter(c["protocol"] for c in spec["cells"]) == {"h2": 3, "h3": 3}
    assert sum(b["n"] * len(b["cells"]) * 2 for b in blocks) == 36864
    assert sum(sum(c["workers"] for c in b["cells"]) * 2 for b in blocks) == 2304


def test_archive_must_change_only_worker(trial, monkeypatch, tmp_path):
    earlier = {trial.WORKER: "a" * 64, "foo": "c" * 64}
    now = earlier | {trial.WORKER: "b" * 64}
    for variant in [now, earlier, {"foo": "z" * 64}, now | {"foo": "d" * 64}]:
        def collect(path, _, snapshot=variant):
            return earlier if path.name == trial.EARLIER else snapshot
        monkeypatch.setattr(trial.stage, "collect", collect)
        if variant == now:
            assert set(trial.archives(tmp_path, "new")) == set(trial.TREATMENTS)
        else:
            with pytest.raises(ValueError):
                trial.archives(tmp_path, "new")


def test_partial_or_failed_shared_receipts_rejected(trial):
    base = dict(limit=8, active=0, peak=8, admitted=15, completed=15, failed=0,
                fallback=5, chunk=65536, failed_before_eof=0, failed_at_terminal=0)
    shared = dict(shared_active=0, shared_peak=3, shared_completed=5, shared_failed=0, shared_refused=0)
    check = trial.trial.saturated_workers
    check(base, 20)
    check(base | shared, 20)
    for field in shared:
        partial = base | shared
        del partial[field]
        with pytest.raises(ValueError):
            check(partial, 20)
    for patch in (dict(shared_active=1), dict(shared_peak=True), dict(shared_peak=0), dict(shared_peak=6),
                  dict(shared_peak=57, fallback=60, shared_completed=60), dict(shared_failed=1),
                  dict(shared_refused=1), dict(shared_completed=6), dict(shared_completed=4),
                  dict(fallback="5"), dict(active=1), dict(failed=1), dict(peak=7), dict(spare=0)):
        with pytest.raises(ValueError):
            check(base | shared | patch, 75 if "shared_peak" in patch and patch["shared_peak"] == 57 else 20)
    with pytest.raises(ValueError):
        trial.study.checked_workers(base | shared | {"fallback": 0, "shared_refused": 1})


def test_three_reader_design_balances_all_orders(trial):
    probe, *timed = trial.schedule(trial.QUEUE_SCHEMA)
    assert probe["n"] == 32 and len(timed) == 12 and len(probe["order"]) == 3
    orders = Counter(tuple(spec["order"]) for spec in timed)
    assert len(orders) == 6 and set(orders.values()) == {2}
    assert all(set(s["order"]) == {"ordinary", "per_pull", "checked"} for s in timed)
    assert sum(s["n"] * len(s["cells"]) * 3 for s in timed) == 55296
    assert sum(c["workers"] * 3 for s in timed for c in s["cells"]) == 3456


def test_three_identifiable_readers_and_only_worker_changes(trial, monkeypatch, tmp_path):
    trees = {rev: {trial.WORKER: char * 64, "bar": "a" * 64}
             for rev, char in zip([trial.EARLIER, trial.FIRST_CHECKED, "new"], "abc", strict=True)}
    monkeypatch.setattr(trial.stage, "collect", lambda p, _: trees[p.name])
    report = trial.archives(tmp_path, "new", schema=trial.QUEUE_SCHEMA)
    assert set(report) == set(trial.THREE)
    assert report["per_pull"]["worker"] == "b" * 64
    trees["new"]["bar"] = "c" * 64
    with pytest.raises(ValueError):
        trial.archives(tmp_path, "new", schema=trial.QUEUE_SCHEMA)
    trees["new"] = trees[trial.FIRST_CHECKED]
    with pytest.raises(ValueError):
        trial.archives(tmp_path, "new", schema=trial.QUEUE_SCHEMA)


def test_completion_ticket_design_uses_previous_queue_as_control(trial):
    probe, *blocks = trial.schedule(trial.HANDOFF_SCHEMA)
    assert probe["order"] == ["ordinary", "shielded", "checked"]
    assert all(set(s["order"]) == set(probe["order"]) for s in blocks)
    orders = Counter(tuple(s["order"]) for s in blocks)
    assert len(orders) == 6 and set(orders.values()) == {2}
    assert trial.revisions("current", trial.HANDOFF_SCHEMA) == {
        "ordinary": trial.EARLIER, "shielded": "133a5d6bbc1bc7a4455ab6a62cc4ebd3f667b38c", "checked": "current",
    }
    with pytest.raises(ValueError):
        trial.schedule("unknown")


def test_retained_descriptor_uses_reopen_control(trial):
    pre, *blocks = trial.schedule(trial.HANDLE_SCHEMA)
    assert pre["order"] == ["ordinary", "reopen", "checked"]
    assert all(set(s["order"]) == set(pre["order"]) for s in blocks)
    assert len(blocks) == 12 and len({tuple(s["order"]) for s in blocks}) == 6
    assert trial.revisions("new", trial.HANDLE_SCHEMA)["reopen"] == "5548a4aeae6cc8841cd0958ff0c41c45b08f9e40"


def test_ready_trial_uses_delayed_control(trial):
    pre, *blocks = trial.schedule(trial.READY_SCHEMA)
    assert pre["order"] == ["ordinary", "delayed", "checked"]
    assert len(blocks) == 12 and len({tuple(s["order"]) for s in blocks}) == 6
    assert trial.revisions("new", trial.READY_SCHEMA)["delayed"] == "92d85575b0d00b34d6fc3f04ff69aba4dcca9606"


def test_sustained_admission_control(trial):
    pre, *blocks = trial.schedule(trial.FAIR_SCHEMA)
    assert pre["order"] == ["ordinary", "immediate", "checked"]
    assert len(blocks) == 12 and len({tuple(s["order"]) for s in blocks}) == 6
    assert trial.revisions("new", trial.FAIR_SCHEMA)["immediate"] == "84ab90d7282ced4bcf244adb2ecb2209c95f053d"


def test_conditional_worker_compares_same_admission(trial):
    pre, *blocks = trial.schedule(trial.BURST_SCHEMA)
    assert pre["order"] == ["ordinary", "parallel", "checked"]
    assert len(blocks) == 12 and len({tuple(s["order"]) for s in blocks}) == 6
    assert trial.revisions("new", trial.BURST_SCHEMA)["parallel"] == "f79c0f1de8f13d52d922a2658b324b748de47667"


def test_confirmation_schedule_and_unchanged_archives(trial):
    pre, *blocks = trial.schedule(trial.CONFIRM_SCHEMA)
    assert pre["order"] == ["ordinary", "checked"] and pre["n"] == 32
    assert len(blocks) == 20 and all(spec["n"] == 1024 for spec in blocks)
    assert all(s["order"] == (pre["order"] if i % 2 == 0 else pre["order"][::-1]) for i, s in enumerate(blocks))
    assert sum(s["n"] * len(s["cells"]) * 2 for s in blocks) == 245760
    assert sum(c["workers"] * 2 for s in blocks for c in s["cells"]) == 3840
    assert {"p99", "first_p99"} <= set(trial.CONFIRM_METRICS)
    folder = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery/mac-overflow-burst"
    screen = trial.ref.load(folder / "plan.json.gz")
    assert trial.CONFIRM_ARCHIVES == {k: screen["archives"][k]["archive"] for k in pre["order"]}
