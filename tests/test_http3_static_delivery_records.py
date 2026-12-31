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


@pytest.mark.parametrize("treatment,tags,pin", [
    ("lease", ("appengine_staticlease",), "ad7e0ca3f85cf263fd56f1faa0df6dc9049a3e84efc782be0e1b8072e56243b4"),
    ("both", ("appengine_staticbatch", "appengine_staticlease"), "c4618118f80369d4007bbec9b9afe00cc7bd25588365ddf2c1f4964d5cf63df1"),
])
def test_preliminary_lease_profiles(lab, treatment, tags, pin):
    arms = load(lab, f"meter-{treatment}-01.json.gz", pin, "817699bd9074a1366f8f8bc8e9f28d0b9a8c632c",
                treatment, tags)
    check_leases(arms, treatment == "both")


def check_leases(arms, batch):
    for mode, requests, dials in [("warm", 144, 16), ("fresh", 128, 128)]:
        group = [a for a in arms if a["cells"][0]["mode"] == mode]
        m = total(group, True)
        assert m["transfers"] == requests and m["tls_ok"] == dials
        assert sum(a["counters"]["private_reads"]["hits"] for a in group) == requests - dials
        assert m["writes"] == (33 if batch else 64) * requests
        assert m["flushes"] == (34 if batch else 65) * requests
    assert total(arms, False)["static_probes"] == 0


@pytest.mark.parametrize("file,pin", [
    ("meter-both-02.json.gz", "881ed4d54a3fe0a92a06571246cef925b24bc54c31902904388481b813c97cfb"),
    ("meter-stock-02.json.gz", "10b6c26a12f2f150c369d477c660f4793a7080821431aec6312f1639d914c519"),
    ("meter-lease-02.json.gz", "e0ceff92dad9f3aaaeac3b1f53530dcbfa87facbd138ec0c792320e49e1e5cdf"),
    ("meter-batch-02.json.gz", "93178991091c36769c0a9a88d481213b1171f3765be59e92ab7ad8804990de7e"),
])
def test_keep_original_assignment_discrepancies(lab, file, pin):
    path = RESULTS / file
    assert hashlib.sha256(path.read_bytes()).hexdigest() == pin
    data = lab.ref.load(path)
    assert data["environment"]["source"] == "f0d6bd3e41bb68760333d279601a334e7ed36bd4"
    name = file.split("-")[1]
    bad = []
    for arm in data["arms"]:
        cell, = arm["cells"]
        assert lab.complete(cell)
        if not lab.accounted(arm["counters"], cell, name):
            bad.append((cell["protocol"], cell["mode"], cell["workload"]))
            m = arm["counters"]["delivery"]
            assert m["dials"] + m["transport_reuse"] == m["transfers"] + 1
            assert not arm["accounted"] and not m.keys() & lab.ATTEMPTS
    assert bad == {"stock": [("h2", "fresh", "small_json")],
                   "batch": [("h1", "warm", "small_json")]}.get(name, [])
    assert data["status"] == ("failed" if bad else "complete")


@pytest.mark.parametrize("file,pin", [
    ("meter-stock-03.json.gz", "27247ee56671a6e4e99b7ce193c9ae4909e16246155f84e52e0295c8a44542cb"),
    ("meter-batch-03.json.gz", "689593fbafbfd7e35215546935db05457f4e535013d0c64993c90c2b15185694"),
    ("meter-lease-03.json.gz", "a4f495a6762457c69bf900a505e507e27009a6524f0cf968e3be2b7e523cb53e"),
    ("meter-both-03.json.gz", "d4f7bbcef87786819eecfe2bb8ac1aeaef7884d27a13d9d8f0677ffceade1315"),
])
def test_corrected_all_profiles(lab, file, pin):
    name = file.split("-")[1]
    arms = load(lab, file, pin, "f52f75a0b760b8e55d2ea0b00a331845dfd76de6", name, lab.BUILDS[name])
    small = total(arms, False)
    assert small["tls_ok"] == 16 and small["writes"] == small["request_writes"] == 136
    assert small["dial_with_reuse"] == int(name in ("stock", "batch"))
    files = total(arms, True)
    assert files["verified_hybrid"] == files["request_writes"] == 272
    assert files["dial_with_reuse"] == files["transport_reuse"] == 0
    assert files["writes"] == 272 * (33 if name in ("batch", "both") else 64)
    assert files["flushes"] == files["writes"] + 272
    if name in ("lease", "both"):
        check_leases(arms, name == "both")
    else:
        assert files["tls_ok"] == 272
