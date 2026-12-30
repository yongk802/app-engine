"""Fail closed when a local policy observation is incomplete, unrelated or unsafe."""
import json
import socket
import ssl
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def policy(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_http3_private_policy

    return verify_http3_private_policy


@pytest.fixture
def lab(tmp_path, policy):
    from http3_private_fixture import Fixture

    (tmp_path / "state").mkdir()
    return Fixture(tmp_path, [12345, 12346, 12347, 12348], tmp_path / "ca", tmp_path, "synthetic-bearer",
                   {"APP_ENGINE_ADMIN_SECRET": "synthetic-admin", "APP_ENGINE_MCP_PROXY_SECRET": "synthetic-proxy"})


@pytest.fixture
def tls():
    return SimpleNamespace(
        context=SimpleNamespace(num_tickets=0, verify_mode=ssl.CERT_REQUIRED),
        version=lambda: "TLSv1.3", session_reused=False, selected_alpn_protocol=lambda: None,
        cipher=lambda: ("TLS_AES_128_GCM_SHA256",), group=lambda: "X25519MLKEM768",
        getpeercert=lambda binary_form: b"never publish certificate bytes",
        client_sigalg=lambda: "ecdsa_secp256r1_sha256", server_sigalg=lambda: "ecdsa_secp256r1_sha256",
    )


def test_private_alpn_is_observed_and_classical_is_explicit(policy, tls):
    from http3_private_observer import negotiated

    row = negotiated(tls, "edge", strict=True)
    assert row["alpn"] is None and "never publish" not in json.dumps(row)
    tls.group = lambda: "x25519"
    tls.selected_alpn_protocol = lambda: "http/1.1"
    with pytest.raises(ValueError):
        negotiated(tls, "edge", strict=True)
    row = negotiated(tls, "edge", strict=False)
    assert row["group"] == "X25519" and row["alpn"] == "http/1.1"


@pytest.mark.parametrize("field,value", [
    ("client_sigalg", "rsa_pss_rsae_sha256"), ("server_sigalg", "untrusted"), ("version", "TLSv1.2"),
    ("selected_alpn_protocol", "h2"), ("group", None), ("cipher", ("unexpected",)),
])
def test_unexpected_provider_values_never_reach_receipt(policy, tls, field, value):
    from http3_private_observer import negotiated

    setattr(tls, field, lambda: value)
    with pytest.raises(ValueError):
        negotiated(tls, "edge", strict=False)


@pytest.mark.parametrize("field,value", [("session_reused", True), ("verify_mode", ssl.CERT_NONE), ("num_tickets", 1)])
def test_private_mtls_is_required_on_fresh_connection(policy, tls, field, value):
    from http3_private_observer import negotiated

    setattr(tls if field == "session_reused" else tls.context, field, value)
    with pytest.raises(ValueError):
        negotiated(tls, "edge", strict=True)


def test_interrupted_observations_cannot_satisfy_negative_control(policy, lab):
    log = lab.root / "state/tls-events.jsonl"
    log.write_text('{"entered":"gateway"}\n')
    with pytest.raises(policy.Blocked):
        _ = lab.events
    log.write_text('{"entered":"gateway"}\n{"role":"edge","status":200}\n')
    with pytest.raises(policy.Blocked):
        _ = lab.events
    row = {"role": "gateway", "status": 200}
    for after in ([], [row, row], [dict(row, status=401)], [dict(row, role="edge")]):
        with pytest.raises(policy.Blocked):
            policy.dispatched([], after, "gateway", 200)


def test_diagnostics_exclude_canaries_and_are_bounded(policy, lab):
    for value in (lab.token, *lab.env.values(), "lab-invalid-bearer", "-----BEGIN EC PRIVATE KEY-----",
                  "CLIENT_HANDSHAKE_TRAFFIC_SECRET", "CLIENT_RANDOM ", "z" * 65537):
        with pytest.raises(policy.Blocked) as caught:
            policy.scan(value.encode(), lab)
        assert value not in str(caught.value)


def test_fallback_needs_actual_udp_attempt_and_real_tls_alert(policy, lab, monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sink:
        sink.bind(("127.0.0.1", 0))
        assert policy.attempted_udp(sink, "no_cache") == 0
        assert policy.attempted_udp(sink, "cached_http2_control") == 0
        with pytest.raises(policy.Blocked):
            policy.attempted_udp(sink, "cached")
    timeout = SimpleNamespace(returncode=28, stdout=b"000 0 1", stderr=b"timed out")
    monkeypatch.setattr(policy.subprocess, "run", lambda *_args, **_kwargs: timeout)
    with pytest.raises(policy.Blocked, match="handshake refusal"):
        policy.browser(lab, "curl", "--http3", group="X25519", expect="handshake")


def test_frontend_needs_exactly_one_negotiated_group_and_tcp_alpn(policy):
    trace = b"* SSL connection using TLSv1.3 / TLS_AES_128_GCM_SHA256 / X25519MLKEM768 / RSASSA-PSS\n"
    alpn = b"* ALPN: server accepted h2\n"
    assert policy.frontend(trace + alpn, "2", policy.HYBRID)["alpn"] == "h2"
    for sample in (trace, trace + trace + alpn, trace + alpn + alpn, trace.replace(b"MLKEM768", b"") + alpn):
        with pytest.raises(policy.Blocked):
            policy.frontend(sample, "2", policy.HYBRID)


def test_h3_requires_verified_retry_limits_and_no_unexpected_fields(policy):
    settings = {"retries": 1, "initial_packet_bytes": 1280, "retry_packet_bytes": 132,
                "retry_confirmed": True, "remote_settings": 1, "idle_ms": 30000, "request_streams": 16,
                "receive_bytes": 393216, "request_stream_receive_bytes": 131072}
    success = {"http": 3, "status": 200, "tls": "TLSv1.3", "alpn": "h3", "certificate_key": "RSA",
               "group": policy.HYBRID, "early_data": False, "resumed": False, "quic": settings,
               "cipher": "TLS_AES_128_GCM_SHA256"}
    assert policy.check_h3(success, policy.HYBRID, reject=False) == success
    for changes in ({"alpn": ""}, {"certificate_key": "unknown"}, {"early_data": 0}, {"resumed": True},
                    {"group": "X25519"}, {"raw": "must not persist"}, {"quic": dict(settings, retries=0)},
                    {"quic": dict(settings, request_streams=17)}, {"quic": dict(settings, retry_packet_bytes=3841)},
                    {"quic": dict(settings, retry_confirmed=False)}):
        with pytest.raises(policy.Blocked):
            policy.check_h3({**success, **changes}, policy.HYBRID, reject=False)
    with pytest.raises(policy.Blocked):
        policy.check_h3(success, "X25519", reject=True)
