"""Check the saved synthetic lab evidence without rebuilding or opening a listener."""
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results"
HYBRID = "X25519MLKEM768"
REVISION = "ec370aa0318530db6ec5993c07a14b3bdb9be121"


def receipt(name):
    text = (RESULTS / f"2026-12-30-http3-{name}-policy.json").read_text()
    for value in ("PRIVATE KEY", "CLIENT_RANDOM", "BEGIN CERTIFICATE", "Cookie:", "Bearer ",
                  "APP_ENGINE_", "/Users/", "-----", "_SECRET", "https://", ".test"):
        assert value not in text
    report = json.loads(text)
    assert report["schema"] == f"http3-{name}-policy.v1"
    assert report["go_default"] is False and report["release"] == "BLOCKED"
    return report


def test_actual_private_hops_are_distinct_from_socket_pair_controls():
    report = receipt("private")
    versions = report["versions"]
    assert versions["edge"]["revision"] == versions["h3_probe"]["revision"] == REVISION
    groups = report["results"]
    for profile, observations in groups.items():
        for role, signature in (("edge", "ecdsa_secp256r1_sha256"), ("gateway", "rsa_pss_rsae_sha256")):
            controls = observations["socket_pair_controls"][role]
            assert controls[HYBRID]["alpn"] == "http/1.1" and controls[HYBRID]["group"] == HYBRID
            if profile == "compatibility":
                assert controls["X25519"]["group"] == "X25519"
            else:
                assert controls["X25519"]["rejected"] == "NO_SUITABLE_KEY_SHARE"
            responses = [item["private"] for item in observations.values()
                         if "private" in item and item["private"]["role"] == role]
            assert responses
            for row in responses:
                assert row["alpn"] is None and row["http"] == "1.1"
                assert row["tls"] == "TLSv1.3" and row["group"] == HYBRID
                assert row["mtls"] is True and row["resumed"] is False
                assert row["authentication"] == {"client": signature, "server": signature}
        assert observations["listing"]["machine"]["group"] == "X25519"
        assert observations["listing"]["private"]["status"] == 200
        assert observations["invalid_bearer"]["private"]["status"] == 401


def test_h3_fallback_and_retirement_outcomes():
    groups = receipt("private")["results"]
    strict, renewed = groups["hybrid_required"], groups["renewed_strict"]
    assert groups["compatibility"]["x25519_h3"]["front"]["group"] == "X25519"
    assert strict["h3"]["http"] == "3" and strict["h3"]["verified"]
    assert strict["go_h3"]["front"]["alpn"] == "h3"
    assert strict["go_h3"]["front"]["quic"]["retry_confirmed"] is True
    assert strict["x25519_h3"]["front"]["tls_alert"] == "handshake_failure"
    assert strict["x25519_h3"]["dispatches"] == strict["x25519_front"]["dispatches"] == 0
    cases = renewed["fallback"]
    assert cases["no_cache"]["udp_attempts"] == cases["cached_http2_control"]["udp_attempts"] == 0
    for mode in ("fresh", "cached"):
        assert cases[mode]["udp_attempts"] > 0 and cases[mode]["front"]["alpn"] == "h2"
        assert cases[mode]["front"]["group"] == cases[mode]["private"]["group"] == HYBRID
        assert cases[mode]["status"] == 200 and cases[mode]["verified"] is True
    for mode in ("classical", "cached_classical", "h3_only"):
        assert cases[mode]["udp_attempts"] > 0 and cases[mode]["dispatches"] == 0
        assert cases[mode]["observed"] == ("timeout" if mode == "h3_only" else "handshake")
    assert renewed["retired_browser_root"]["exit"] == 60
    assert renewed["retired_gateway"]["status"] == 502 and renewed["retired_machine"]["status"] == 400
    assert renewed["retired_gateway"]["dispatches"] == renewed["retired_machine"]["dispatches"] == 0
    assert renewed["retired_bearer"]["private"]["status"] == 401


def test_provider_receipt_keeps_simulation_and_live_results_separate():
    results = receipt("provider")["results"]
    counts = results["passed_tests_and_subtest_counts"]
    assert sum(map(len, counts.values())) == 22
    assert sum(sum(tests.values()) for tests in counts.values()) == 23
    for version in ("quic_v1", "quic_v2"):
        offered = results["simulated_early_data"][version]
        assert offered["sent_packets"] > 0 and offered["processed_packets"] == 0
    scope, idle = results["scope"], results["idle"]
    assert [scope[key] for key in ("tickets", "requests", "denials", "effects")] == [0, 8, 3, 1]
    assert idle["remote"] == "h3_no_error" and 29000 <= idle["elapsed_ms"] <= 35000 and idle["reconnect"] == 200
    for sample in (scope, idle):
        assert sample["active_connections"] == sample["active_exchanges"] == sample["busy_response_buffers"] == 0
