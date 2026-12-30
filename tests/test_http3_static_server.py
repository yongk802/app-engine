"""Reference and candidate must differ only at the intended boundary."""
from pathlib import Path

import pytest


@pytest.fixture
def server(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_static_server
    return http3_static_server


@pytest.mark.parametrize("arm,go,proxy", [
    ("direct_a", False, False), ("direct_b", False, False),
    ("nginx_a", False, True), ("nginx_b", False, True),
    ("default", False, False), ("tcp_only", True, False), ("hidden_h3", True, False),
])
def test_profiles_use_archived_source_and_private_fixture_only(server, arm, go, proxy, tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_NATIVE_HTTP3", "1")
    monkeypatch.setenv("APP_ENGINE_HTTP3_ADVERTISE", "1")
    monkeypatch.setenv("SSLKEYLOGFILE", "/nonexistent/keylog")
    monkeypatch.setenv("APP_ENGINE_HOST", "::")
    monkeypatch.setenv("PYTHONPATH", "do-not-import")
    env = server.profile(tmp_path, tmp_path / "edge", arm)
    assert server.source_revision(arm) == (server.CANDIDATE if go or arm == "default" else server.REFERENCE)
    assert env["APP_ENGINE_HOST"] == "127.0.0.1" and env["APP_ENGINE_PORT"] == "0"
    assert not ({"APP_ENGINE_TRANSPORT_DIAGNOSTICS", "SSLKEYLOGFILE", "PYTHONPATH",
                 "APP_ENGINE_HTTP3_ADVERTISE"} & env.keys())
    assert (env.get("APP_ENGINE_HTTP3_TLS_PROFILE") == "hybrid-required") == go
    assert (env.get("APP_ENGINE_NATIVE_HTTP3") == "1") == (arm == "hidden_h3")
    assert (env.get("APP_ENGINE_TRUST_PROXY") == "1") == proxy
    assert (env.get("APP_ENGINE_TRANSPORT_PROFILE") == "go-lab") == go


def test_invalid_arm_and_unmatched_tls_refused(server):
    with pytest.raises(ValueError):
        server.source_revision("advertised")
    with pytest.raises(ValueError):
        server.nginx_config(443, 8080)
    conf = server.nginx_config(41000, 50000)
    for text in ("http2 on;", "master_process off;", "listen 127.0.0.1:41000 ssl;",
                 "server 127.0.0.1:50000;", "ssl_protocols TLSv1.3;", "ssl_early_data off;",
                 "ssl_conf_command Groups X25519MLKEM768;",
                 "ssl_conf_command Ciphersuites TLS_AES_128_GCM_SHA256;",
                 "ssl_session_tickets off;", "proxy_buffering off;", "location = /api/mcp { return 404; }"):
        assert conf.count(text) == 1


def test_leaf_is_valid_only_for_the_test_origins(server, tmp_path):
    import ipaddress
    from cryptography import x509
    server.identity(tmp_path)
    leaf = x509.load_pem_x509_certificate((tmp_path / "server.pem").read_bytes())
    names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["localhost", "transport-benchmark.localhost"]
    assert names.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("127.0.0.1")]
    assert (tmp_path / "server.key").stat().st_mode & 0o077 == 0
