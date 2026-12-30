import runpy

import pytest
import uvicorn


def _capture(monkeypatch):
    called = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, **options: called.update(host=host, port=port, **options))
    return called


def test_executable_startup_uses_local_ai_configuration(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("APP_ENGINE_TRUST_PROXY", raising=False)
    called = _capture(monkeypatch)
    runpy.run_path("engine.py", run_name="__main__")
    output = capsys.readouterr().out
    assert "Local AI" in output
    assert "http://127.0.0.1:11434" in output
    from app_engine.transport_logging import AccessFilter, access_log_config

    log_config = called.pop("log_config")
    assert log_config == access_log_config()
    assert "safe_access" in log_config["loggers"]["uvicorn.access"]["filters"]
    assert log_config["filters"]["safe_access"]["()"] is AccessFilter
    assert called == {"host": "127.0.0.1", "port": 8770, "proxy_headers": False, "forwarded_allow_ips": None, "timeout_graceful_shutdown": 3}


def test_public_bind_is_refused_without_public_origin_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("APP_ENGINE_HOST", "0.0.0.0")
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    called = _capture(monkeypatch)
    with pytest.raises(SystemExit, match="administrator"):
        runpy.run_path("engine.py", run_name="__main__")
    assert called == {}, "uvicorn never started"


def test_public_bind_is_refused_even_with_public_origin_and_admin_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("APP_ENGINE_HOST", "0.0.0.0")
    monkeypatch.setenv("APP_ENGINE_PUBLIC_ORIGIN", "https://play.example.com")
    monkeypatch.setenv("APP_ENGINE_ADMIN_SECRET", "hunter2-but-longer")
    called = _capture(monkeypatch)
    with pytest.raises(SystemExit, match="loopback"):
        runpy.run_path("engine.py", run_name="__main__")
    assert called == {}


def test_public_origin_mode_binds_behind_a_trusted_proxy(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("APP_ENGINE_HOST", "127.0.0.1")
    monkeypatch.setenv("APP_ENGINE_PUBLIC_ORIGIN", "https://play.example.com")
    monkeypatch.setenv("APP_ENGINE_TRUST_PROXY", "1")
    monkeypatch.delenv("APP_ENGINE_ADMIN_SECRET", raising=False)
    called = _capture(monkeypatch)
    runpy.run_path("engine.py", run_name="__main__")
    assert called["host"] == "127.0.0.1" and called["proxy_headers"] is True and called["forwarded_allow_ips"] == "127.0.0.1,::1"
    assert (tmp_path / "players.json").is_file(), "the minted admin secret is stored as a hash before the engine listens"


@pytest.mark.parametrize(("setting", "adapted"), [(None, False), ("0", False), ("1", True)])
def test_entrypoint_selects_the_asgi_adapter_explicitly(monkeypatch, tmp_path, capsys, setting, adapted):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("APP_ENGINE_ASGI_ADAPTER", raising=False)
    if setting is not None:
        monkeypatch.setenv("APP_ENGINE_ASGI_ADAPTER", setting)
    apps = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: apps.append(app))
    namespace = runpy.run_path("engine.py", run_name="__main__")
    assert len(apps) == 1
    assert (apps[0] is not namespace["app"]) == adapted
    assert ("app-engine -> ASGI adapter enabled" in capsys.readouterr().out) == adapted


def test_unrecognized_asgi_adapter_setting_refuses_to_listen(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setenv("APP_ENGINE_ASGI_ADAPTER", "unknown")
    called = _capture(monkeypatch)
    with pytest.raises(SystemExit, match="APP_ENGINE_ASGI_ADAPTER"):
        runpy.run_path("engine.py", run_name="__main__")
    assert called == {}


@pytest.mark.parametrize(
    ("profile", "expected"),
    [(None, None), ("conventional", None), ("go-lab", 16)],
)
def test_transport_profile_selects_the_managed_execution_limit(
    monkeypatch, tmp_path, profile, expected
):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    if profile is None:
        monkeypatch.delenv("APP_ENGINE_TRANSPORT_PROFILE", raising=False)
    else:
        monkeypatch.setenv("APP_ENGINE_TRANSPORT_PROFILE", profile)
    namespace = runpy.run_path("engine.py")
    lifecycle = namespace["_app_runtime"].lifecycle
    assert lifecycle.max_active_executions_per_app is expected


@pytest.mark.parametrize(
    "settings, message",
    [
        ({"APP_ENGINE_TRANSPORT_PROFILE": "unknown"}, "APP_ENGINE_TRANSPORT_PROFILE"),
        ({"APP_ENGINE_NATIVE_HTTP3": "1"}, "go-lab"),
        ({"APP_ENGINE_NATIVE_HTTP3": "yes"}, "APP_ENGINE_NATIVE_HTTP3"),
        ({"APP_ENGINE_HTTP3_TLS_PROFILE": "hybrid-required"}, "go-lab"),
        ({"APP_ENGINE_HTTP3_TLS_PROFILE": "unknown"}, "APP_ENGINE_HTTP3_TLS_PROFILE"),
        ({"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_HTTP3_ADVERTISE": "1"}, "requires"),
        ({"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_ASGI_ADAPTER": "1"}, "ASGI"),
        ({"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_TRUST_PROXY": "1"}, "proxy"),
        ({
            "APP_ENGINE_TRANSPORT_PROFILE": "go-lab",
            "APP_ENGINE_NATIVE_HTTP3": "1",
            "APP_ENGINE_HTTP3_TLS_PROFILE": "hybrid-required",
            "APP_ENGINE_PUBLIC_ORIGIN": "https://play.localhost",
            "APP_ENGINE_ADMIN_SECRET": "isolated-gateway-fixture-owner-secret",
            "APP_ENGINE_MCP_PROXY_SECRET": "synthetic-mcp-gateway-fixture-secret",
            "APP_ENGINE_MCP_URL": "https://mcp.localhost/api/mcp",
        }, "without public or proxy ingress"),
    ],
)
def test_http3_lab_profile_rejects_invalid_combinations(monkeypatch, tmp_path, settings, message):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    called = _capture(monkeypatch)
    with pytest.raises(SystemExit, match=message):
        runpy.run_path("engine.py", run_name="__main__")
    assert called == {}


@pytest.mark.parametrize(("udp", "advertise", "tls_profile"), [
    ("0", "0", None), ("1", "0", "compatibility"), ("1", "1", "hybrid-required"),
])
def test_http3_lab_profile_passes_independent_controls(monkeypatch, tmp_path, udp, advertise, tls_profile):
    import sys
    from types import SimpleNamespace

    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    for name, value in {
        "APP_ENGINE_TRANSPORT_PROFILE": "go-lab",
        "APP_ENGINE_NATIVE_HTTP3": udp,
        "APP_ENGINE_HTTP3_ADVERTISE": advertise,
        "APP_ENGINE_HTTP3_EDGE_BINARY": str(tmp_path / "edge"),
        "APP_ENGINE_HTTP3_CERT_FILE": str(tmp_path / "cert.pem"),
        "APP_ENGINE_HTTP3_KEY_FILE": str(tmp_path / "key.pem"),
        "APP_ENGINE_PORT": "0",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("APP_ENGINE_HTTP3_TLS_PROFILE", raising=False)
    if tls_profile is not None:
        monkeypatch.setenv("APP_ENGINE_HTTP3_TLS_PROFILE", tls_profile)
    seen = {}
    monkeypatch.setitem(
        sys.modules, "app_engine.http3_lab",
        SimpleNamespace(run_lab=lambda app, **settings: seen.update(app=app, **settings)),
    )
    called = _capture(monkeypatch)
    namespace = runpy.run_path("engine.py", run_name="__main__")
    assert not called
    assert seen["app"] is namespace["app"]
    assert seen["udp"] == (udp == "1") and seen["advertise"] == (advertise == "1")
    assert seen["listen_host"] == "127.0.0.1" and seen["port"] == 0
    assert seen["edge_binary"] == tmp_path / "edge"
    assert seen["tls_profile"] == (tls_profile or "compatibility")
