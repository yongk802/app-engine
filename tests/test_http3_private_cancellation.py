"""Preserve all private fixture evidence and keep per-guest clocks separate."""
import gzip
import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def receipt(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("summarize_http3_private_cancellation")


def test_pack_is_deterministic_and_restores_exact_files(ordinary_files, receipt, tmp_path):
    src = ordinary_files
    first, second = tmp_path/"one.gz", tmp_path/"two.gz"
    receipt.pack(src, first)
    receipt.pack(src, second)
    assert first.read_bytes() == second.read_bytes()
    with pytest.raises(FileExistsError):
        receipt.pack(src, first)
    with receipt.restore(first) as path:
        assert {f.name: f.read_bytes() for f in path.iterdir()} == {
            f.name: f.read_bytes() for f in src.iterdir()
        }
    assert not path.exists()
    (src/"alias.json").symlink_to(src/"run.json")
    with pytest.raises(ValueError):
        receipt.pack(src, tmp_path/"invalid.gz")


@pytest.fixture
def ordinary_files(tmp_path):
    src = tmp_path/"trial"
    src.mkdir()
    (src/"run.json").write_bytes(b'{"codes": [1]}\r\n')
    (src/"repeat-01-h3.jsonl").write_bytes(b'{}\n{}\n')
    return src


@pytest.mark.parametrize("names", [["../other.json"], ["host.log"], ["a.json", "a.json"], ["b.json", "a.json"]])
def test_archive_rejects_invalid_extra_or_repeated_records(receipt, names, tmp_path):
    data = tmp_path/"records.jsonl.gz"
    with gzip.open(data, "wt") as f:
        for name in names:
            print(json.dumps([name, "{}"]), file=f)
    with pytest.raises(ValueError), receipt.restore(data):
        pytest.fail("expected rejection")


def test_pool_independent_boot_durations_and_use_raw_p95(receipt):
    def block(value, count):
        return [{"edge": 1, "producer": 2, "poll": value-2, "confirmed": value,
                 "start": 1 + interval*300_000_000, "end": 1 + interval*300_000_000 + value, "polls": 1}
                for interval in range(count)]

    groups = [block(100_000_000, n) for n in (33, 57, 57, 57)]
    out = receipt.pool(groups)
    assert out["count"] == 204 and out["confirmed_ms"]["p95"] == 100
    assert out["within_100_ms_p95"] and out["confirmed_ms"]["p99"] is None
    assert not receipt.pool([block(100_000_001, n) for n in (33, 57, 57, 57)])["within_100_ms_p95"]
    with pytest.raises(ValueError):
        receipt.pool(groups[:3])
    with pytest.raises(ValueError):
        receipt.pool([groups[0][::-1], *groups[1:]])
