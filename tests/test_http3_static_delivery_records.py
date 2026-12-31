"""Check observed patterns against the pinned, byte-verified private lab records."""
import hashlib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/http3-static-delivery"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_delivery_profile
    return run_http3_delivery_profile


def load(lab, file, digest, source, treatment, tags):
    path = RESULTS / file
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    data = lab.ref.load(path)
    assert data["schema"] == lab.SCHEMA and data["study"] == "profile"
    assert data["environment"]["source"] == source and data["environment"]["gates"] == lab.ref.GATES
    assert data["status"] == "complete" and data["release"] == "BLOCKED"
    assert data["environment"]["go_default"] is False and data["build"]["tags"] == [*tags, lab.PROFILE]
    for arm, spec in zip(data["arms"], lab.specs(), strict=True):
        assert arm["name"] == treatment and arm["source"] == source
        assert arm["released"] and arm["tcp_released"] == 2 and arm["stack"] == ["engine", "edge"]
        result, = arm["cells"]
        assert spec.items() <= result.items()
        assert result["n"] == 32 and len(result["primes"]) == (4 if spec["mode"] == "warm" else 0)
        assert result["expected_sha256"] == lab.cells.PAYLOADS[spec["workload"]][1]
        assert arm["accounted"] and lab.accounted(arm["counters"], result, treatment)
        assert result["tls"]["group"] == "X25519MLKEM768" and result["alpn"] == lab.cells.WIRE[spec["protocol"]][1]
        assert (result["reused"], result["handshakes"]) == ((32, 0) if spec["mode"] == "warm" else (0, 32))
    return data["arms"]


def total(arms, static):
    rows = [a["counters"]["delivery"] for a in arms if (a["cells"][0]["workload"] != "small_json") == static]
    return {k: sum(row[k] for row in rows) for k in rows[0]}


def test_stock_profile(lab):
    arms = load(lab, "meter-stock-01.json.gz", "1112f9a02173b536453f080eff7c707172aa3e5c29ef155c670e955e7dedd14a",
                "ce2add450ad04d41c326eb209d27bf5a4693fb04", "stock", ())
    m = total(arms, True)
    assert m["transfers"] == m["tls_ok"] == 272
    assert m["reads"] == m["writes"] == 64 * 272 and m["flushes"] == 65 * 272
    assert m["writes_le_4096"] == 0 and round(m["tls_ns"] / m["tls_ok"] / 1e6, 3) == 2.020
    small = total(arms, False)
    assert small["transfers"] == 136 and small["tls_ok"] == 16 and small["transport_reuse"] == 120
    assert small["reads"] == small["writes"] == 136 and small["flushes"] == 271


def test_batch_profile(lab):
    arms = load(lab, "meter-batch-01.json.gz", "c7c04501b43fc9119b2fe0151f44c734ca4e8c7fc782171475dde93cd3c8ddfc",
                "8273467bc64a6b7ebe042c65784629221119edcd", "batch", (lab.BATCH,))
    m = total(arms, True)
    assert m["transfers"] == m["tls_ok"] == m["static_batched"] == 272
    assert m["reads"] == 64 * 272 and m["writes"] == 33 * 272 and m["flushes"] == 34 * 272
    small = total(arms, False)
    assert small["static_probes"] == 0 and small["transfers"] == small["writes"] == 136
