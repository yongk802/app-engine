"""The v3 profile is explicit and leaves v1/v2 approval inputs unchanged."""

from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
import socket

import pytest

from app_engine.contracts import ConfigurationType, ProcessScope, ResolvedConfiguration, ScopeKey
from app_engine.lifecycle import ProcessLifecycleManager
from app_engine.manifest import parse_manifest, validate_manifest


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures/managed-v3/app.json").read_text())


def inspect(tmp_path, payload):
    (tmp_path / "app.json").write_text(json.dumps(payload))
    return parse_manifest(tmp_path)


def test_explicit_v3_target_has_one_managed_interface(tmp_path, payload):
    (tmp_path / "index.html").write_text("must not become a static target")
    target = payload["targets"].pop("web")
    payload["targets"]["api"] = target
    target["execution"].update(secrets=["TOKEN"], loopback_tcp=[18081], data="read-write")
    result = inspect(tmp_path, payload)
    assert result.errors == result.warnings == ()
    manifest = result.manifest
    assert manifest.manifest_version == 3
    assert manifest.app_id == "demo" and manifest.metadata.version == "1.0.0"
    assert manifest.default_target == "api"
    (target,) = manifest.targets
    assert target.runtime.health.path == "/ready"
    assert target.runtime.scope is ProcessScope.PER_USER
    assert target.execution.loopback_tcp == (18081,)
    assert target.execution.streaming == "http" and target.execution.readiness == "health"
    assert target.execution.data == "read-write"
    (field,) = manifest.configuration
    assert field.key == "TOKEN" and field.value_type is ConfigurationType.SECRET
    assert field.required and field.scope is ProcessScope.PER_USER


@pytest.mark.parametrize("path,value", [
    ("id", "demo\n"), ("version", ""), ("version", 1), ("permissions", ["camera"]),
    ("categories", None), ("description", None),
    ("entry_point", "http://localhost:3000"), ("multiplayer", {"rules": "game.mjs"}),
    ("targets.web.kind", "other"), ("targets.web.runtime.scope", "shared"),
    ("targets.web.runtime.autostart", True), ("targets.web.runtime.install", []),
    ("targets.web.runtime.health.path", "//example.org"),
    ("targets.web.runtime.health.timeout_seconds", float("inf")),
    ("targets.web.runtime.start.environment", {"TOKEN": {"source": "host", "value": "TOKEN"}}),
    ("targets.web.runtime.start.argv", ["/app-data/tool"]),
    ("targets.web.execution.streaming", "direct-quic"),
    ("targets.web.execution.isolation", "legacy"),
    ("targets.web.execution.workspace", "read-write"),
    ("targets.web.execution.data", "/var/run"), ("targets.web.execution.egress", "*"),
    ("targets.web.execution.loopback_tcp", [True]), ("targets.web.execution.loopback_tcp", [0]),
    ("targets.web.execution.loopback_tcp", [18081, 18081]),
    ("targets.web.execution.secrets", ["TOKEN", "TOKEN"]),
    ("targets.web.execution.secrets", ["*"]), ("targets.web.execution.secrets", "TOKEN"),
    ("targets.web.execution.cpu_percent", True), ("targets.web.execution.tasks", -1),
    ("targets.web.execution.memory_bytes", 2 ** 60),
    ("targets.web.execution.memory_bytes", 134217729),
    ("targets.web.execution.shutdown_seconds", 6), ("targets.web.execution.deadline_seconds", 1),
    ("targets.web.execution", None),
])
def test_v3_rejects_unenforceable_or_ambiguous_declarations(tmp_path, payload, path, value):
    parent = payload
    *parts, key = path.split(".")
    for part in parts:
        parent = parent[part]
    parent[key] = value
    result = inspect(tmp_path, payload)
    assert result.manifest is None and result.errors
    assert validate_manifest(payload, has_index=True)[0]


def test_duplicate_security_fields_fail_closed(tmp_path, payload):
    text = json.dumps(payload).replace('"tasks": 16', '"tasks": 32, "tasks": 16')
    (tmp_path / "app.json").write_text(text)
    result = parse_manifest(tmp_path)
    assert result.manifest is None and result.errors[0].code == "invalid_execution_profile"


def test_v3_is_not_silently_downgraded_by_duplicate_version(tmp_path, payload):
    text = json.dumps(payload).replace('"manifest_version": 3', '"manifest_version": 3, "manifest_version": 2')
    (tmp_path / "app.json").write_text(text)
    assert parse_manifest(tmp_path).manifest is None


def test_editor_schema_covers_profile(payload):
    schema = json.loads((Path(__file__).parents[1] / "app.schema.json").read_text())
    assert 3 in schema["properties"]["manifest_version"]["enum"]
    execution = schema["definitions"]["executionProfile"]
    assert execution["additionalProperties"] is False
    assert set(execution["required"]) == execution["properties"].keys() == payload["targets"]["web"]["execution"].keys()


@pytest.mark.parametrize("path,token,expected", [
    ("/ready", "fixture-token", 204), ("/", "fixture-token", 200), ("/", "wrong", 403),
])
def test_managed_fixture_checks_the_proxy_token_without_a_listener(monkeypatch, path, token, expected):
    root = Path(__file__).parent / "fixtures/managed-v3"
    declared = parse_manifest(root).manifest.targets[0].runtime.start.argv[1]
    assert (root / declared).is_file()
    monkeypatch.setenv("APP_PROXY_TOKEN", "fixture-token")
    handler = runpy.run_path(str(root / declared))["Handler"]
    client, server = socket.socketpair()
    with client, server:
        client.settimeout(1)
        server.settimeout(1)
        client.sendall(f"GET {path} HTTP/1.0\r\nX-App-Proxy-Token: {token}\r\n\r\n".encode())
        handler(server, ("127.0.0.1", 12345), None)
        response = client.recv(4096)
        assert int(response.split()[1]) == expected
        assert b"fixture-token" not in response


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode digest")
def test_guest_probe_accepts_only_the_reviewed_fixture_and_refuses_ordinary_hosts(tmp_path, monkeypatch):
    from app_engine.code_approval import tree_digest
    from security_tests import managed_v3

    root = Path(__file__).parent / "fixtures/managed-v3"
    for name in ("app.json", "server.py"):
        (tmp_path / name).write_bytes((root / name).read_bytes())
        (tmp_path / name).chmod(0o644)
    assert tree_digest(tmp_path) == managed_v3.FIXTURE_DIGEST
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr("sys.argv", ["probe", "denied"])
    with pytest.raises(RuntimeError, match="marked disposable"):
        managed_v3.main()


@pytest.mark.asyncio
async def test_v3_discovery_never_serves_the_package_as_static_files(tmp_path, monkeypatch, payload):
    import importlib
    from fastapi import HTTPException

    root = tmp_path / "apps/demo"
    root.mkdir(parents=True)
    (root / "server.py").write_text("fixture")
    inspect(root, payload)
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP_ENGINE_APPS_DIR", str(root.parent))
    import engine
    module = importlib.reload(engine)
    monkeypatch.setattr(module, "_review_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(module, "_session", lambda request: None)
    monkeypatch.setattr(module, "_require_app_access", lambda *a: None)
    monkeypatch.setattr(module, "_served_on_app_origin", lambda *a: True)
    assert "demo" in module.discover()
    with pytest.raises(HTTPException) as caught:
        await module.serve_app("demo", None, "server.py")
    assert caught.value.status_code == 404
    (root / "app.json").write_text(json.dumps(payload).replace('"tasks": 16', '"tasks": 1, "tasks": 16'))
    apps, rejected = module.inspect_apps()
    assert "demo" not in apps and rejected


@pytest.mark.parametrize("version,digest", [
    (1, "8b1d90f7b5e061ebed9689ae2983740a15e49e3e4fac328d3076304f75a922b8"),
    (2, "8c33c737db6a4c5e7dd18a25e70085763b66e7076f834e2bb4971549f88cdd18"),
])
def test_unchanged_legacy_fingerprint_from_15d3c107(tmp_path, version, digest):
    (tmp_path / "index.html").write_text("")
    raw = dict(id="demo", label="Demo", icon="D", version="1.0.0", manifest_version=version)
    if version == 2:
        raw["targets"] = {"web": {"kind": "web", "runtime": {
            "driver": "process", "start": {"argv": ["python", "server.py"]},
        }}}
    manifest = replace(inspect(tmp_path, raw).manifest, root=Path("."))
    assert ProcessLifecycleManager._fingerprint(
        manifest, manifest.targets[0], ScopeKey(manifest.app_id, manifest.default_target, None, None),
        ResolvedConfiguration(manifest.app_id, ()), (),
    ) == digest
