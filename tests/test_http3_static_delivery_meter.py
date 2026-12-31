"""Constrain the diagnostic runner before loading an instrumented edge."""
import json
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_delivery_profile
    return run_http3_delivery_profile


def _valid(lab):
    cell = dict(issued=32, successes=32, n=32, prime_errors=0, errors=0, exit=0,
                cpu={"valid": True}, expected_bytes=1024, primes=[{}] * 4)
    row = {**lab.SIZES, **dict.fromkeys(lab.LOANS, 4)}
    for key, limit in lab.LIMITS.items():
        row[key] = {"peak": 4, "active": 0, "limit": limit, "refused": 0}
    row["delivery"] = dict.fromkeys(lab.METER, 0)
    row["delivery"].update(assigned_new=4, request_writes=36, request_errors=0, dial_with_reuse=0)
    row["delivery"].update(transfers=36, responses=36, verified_hybrid=36, dials=4, tls_starts=4,
                           tls_ok=4, tls_ns=50, transport_reuse=32, reads=36, writes=36, flushes=36,
                           read_bytes=36864, write_bytes=36864)
    cell["workload"] = "small_json"
    return cell, row


def test_account_for_all_primes_private_handshakes_and_writes(lab):
    assert len(lab.specs()) == 12
    for key in ("transfers", "verified_hybrid", "read_bytes", "write_bytes", "flushes", "tls_starts",
                "transport_reuse", "response_errors", "write_errors", "flush_errors"):
        cell, row = _valid(lab)
        assert lab.accounted(row, cell)
        row["delivery"][key] += -1 if row["delivery"][key] else 1
        assert not lab.accounted(row, cell)
    cell, row = _valid(lab)
    row["exchanges"]["active"] = 1
    assert not lab.accounted(row, cell)
    row["exchanges"]["active"] = 0
    cell.update(issued=31)
    assert not lab.accounted(row, cell)


def test_shutdown_schema_only_and_no_unexpected_observation(lab, tmp_path):
    path = tmp_path / "private"
    _, row = _valid(lab)

    def line():
        return "app-engine edge resources " + json.dumps(row) + "\n"

    path.write_text("other message\n" + line())
    assert lab.counters(path, True) == row
    with pytest.raises(ValueError):
        lab.counters(path, False)
    path.write_text(line() * 2)
    with pytest.raises(ValueError):
        lab.counters(path, True)
    for key, val in [("leak", 8), ("writes", True), ("writes", "arbitrary"), ("writes", -1)]:
        _, row = _valid(lab)
        row["delivery"][key] = val
        path.write_text(line())
        with pytest.raises(ValueError):
            lab.counters(path, True)


def test_require_engagement_only_on_large_responses(lab):
    cell, row = _valid(lab)
    cell["workload"] = "file_download"
    row["delivery"].update(dict.fromkeys(lab.STATIC, 36))
    row["delivery"].update(assigned_new=36, transport_reuse=0, dials=36, tls_starts=36, tls_ok=36)
    assert lab.accounted(row, cell, "batch")
    row["delivery"]["static_confirmed"] -= 1
    assert not lab.accounted(row, cell, "batch")
    cell["workload"] = "small_json"
    assert not lab.accounted(row, cell, "batch")
    row["delivery"].update(dict.fromkeys(lab.STATIC, 0))
    assert lab.accounted(row, cell, "batch")


def test_preserve_failed_attempt(lab, tmp_path, monkeypatch):
    def stop(root, client, record, name):
        record["arms"].append({"accounted": False})
        raise ValueError("private value")

    monkeypatch.setattr(lab, "environment", lambda _: {"go_default": False})
    folder = tmp_path.resolve() / "attempt"
    with pytest.raises(ValueError):
        lab.capture(folder, None, "stock", stop)
    record = lab.ref.load(folder / "result.json.gz")
    assert record["status"] == "stopped" and record["arms"] == [{"accounted": False}]
    assert record["error"] == "ValueError" and "private value" not in str(record)
    with pytest.raises(FileExistsError):
        lab.capture(folder, None, "stock", stop)


def test_lease_counts_use_explicit_attempts_and_frontend_lifetime(lab):
    cell, row = _valid(lab)
    cell.update(workload="file_download", mode="warm")
    row["delivery"].update(static_probes=36, static_confirmed=36, static_batched=0, transport_reuse=0, assigned_new=0)
    reads = dict.fromkeys(lab.PRIVATE, 0)
    reads.update(dials=4, hits=32, peak_idle=4, idle_limit=16)
    row["private_reads"] = reads
    assert lab.accounted(row, cell, "lease")
    for key in ("hits", "dials", "active", "idle", "remaining_sockets", "idle_limit"):
        reads[key] += 1
        assert not lab.accounted(row, cell, "lease")
        reads[key] -= 1
    cell.update(mode="fresh")
    assert not lab.accounted(row, cell, "lease")


def test_only_the_exact_pooled_overlap_can_explain_an_extra_dial(lab):
    cell, row = _valid(lab)
    m = row["delivery"]
    m.update(assigned_new=3, transport_reuse=33)
    assert not lab.accounted(row, cell)
    m.update(dial_with_reuse=1)
    assert lab.accounted(row, cell)
    for key in lab.ATTEMPTS | {"dials", "tls_ok", "transport_reuse"}:
        m[key] += 1
        assert not lab.accounted(row, cell)
        m[key] -= 1
    cell["workload"] = "file_download"
    assert not lab.accounted(row, cell)
