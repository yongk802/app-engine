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
