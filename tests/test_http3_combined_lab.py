"""Configuration and trust boundaries for the combined standalone Go lab."""

import pytest

from app_engine.http3_lab_settings import resolve_http3_lab


def _resolve(env, *, public=True, mcp=True, trust_proxy=False):
    return resolve_http3_lab(
        env, listen_host="127.0.0.1", asgi_mode="0",
        public_origin=public, mcp_proxy=mcp, trust_proxy=trust_proxy,
    )


@pytest.fixture
def combined():
    return {
        "APP_ENGINE_TRANSPORT_PROFILE": "go-lab",
        "APP_ENGINE_PORT": "18443",
        "APP_ENGINE_HTTP3_EDGE_BINARY": "/lab/edge",
        "APP_ENGINE_HTTP3_CERT_FILE": "/lab/browser.crt",
        "APP_ENGINE_HTTP3_KEY_FILE": "/lab/browser.key",
        "APP_ENGINE_MCP_URL": "https://mcp.localhost:19443/api/mcp",
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT": "18771",
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE": "/lab/backend.crt",
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE": "/lab/backend.key",
        "APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE": "/lab/gateway.crt",
    }


def test_combined_requires_explicit_lab_profile(combined):
    assert _resolve({}) is None
    with pytest.raises(SystemExit, match="require.*go-lab"):
        _resolve({**combined, "APP_ENGINE_TRANSPORT_PROFILE": "conventional"})
    lab = _resolve(combined)
    assert lab["mcp_backhaul"].port == 18771
    assert lab["mcp_backhaul"].host == "mcp.localhost"


@pytest.mark.parametrize("ingress", [{"public": False}, {"mcp": False}, {"trust_proxy": True}])
def test_combined_requires_public_mcp_without_generic_forwarding(combined, ingress):
    with pytest.raises(SystemExit, match="public MCP.*trusted proxy"):
        _resolve(combined, **ingress)


@pytest.mark.parametrize("port", ["", "0", "18443", "65536", "invalid"])
def test_combined_requires_a_distinct_fixed_private_port(combined, port):
    with pytest.raises(SystemExit, match="backhaul port"):
        _resolve({**combined, "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT": port})


def test_existing_go_lab_still_requires_explicit_combined_configuration(combined):
    ordinary = {name: value for name, value in combined.items() if "_MCP_BACKHAUL_" not in name}
    assert _resolve(ordinary, public=False, mcp=False)["mcp_backhaul"] is None
    with pytest.raises(SystemExit, match="without public or proxy ingress"):
        _resolve(ordinary)
    del combined["APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE"]
    with pytest.raises(SystemExit, match="APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE"):
        _resolve(combined)


def test_file_study_settings_cannot_replace_public_mcp(combined):
    # Exercise the actual pair of flags used in the CPU comparisons.
    gateway = combined | {"APP_ENGINE_NATIVE_HTTP3": "1", "APP_ENGINE_HTTP3_TLS_PROFILE": "hybrid-required"}
    assert _resolve(gateway)["mcp_backhaul"].port == 18771
    measured = gateway | {"APP_ENGINE_HTTP3_STATIC_LAB": "1", "APP_ENGINE_HTTP3_STATIC_WORKER": "1"}
    with pytest.raises(SystemExit, match="static lab requires standalone"):
        _resolve(measured)
    standalone = {k: v for k, v in measured.items() if "MCP" not in k}
    assert _resolve(standalone, public=False, mcp=False)["file_worker"] is True
    with pytest.raises(SystemExit, match="without public or proxy ingress"):
        _resolve(standalone)
    with pytest.raises(SystemExit, match="127[.]0[.]0[.]1"):
        resolve_http3_lab(standalone, listen_host="192.0.2.1", asgi_mode="0",
                          public_origin=False, mcp_proxy=False, trust_proxy=False)
