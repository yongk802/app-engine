from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app_engine.contracts import HostSubject


@pytest.mark.asyncio
@pytest.mark.parametrize("other_method", ["GET", "PUT"])
async def test_overlapping_configuration_requests_keep_secrets_in_their_app(tmp_path, other_method):
    from app_engine.contracts import AppId, ConfigurationValue
    from app_engine.routes import create_app_engine_router
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    apps = tmp_path / "apps"
    for app_id in ("alpha", "beta"):
        root = apps / app_id
        root.mkdir(parents=True)
        (root / "index.html").write_text("fixture", encoding="utf-8")
        (root / "app.json").write_text(json.dumps({
            "manifest_version": 2, "id": app_id, "label": app_id, "icon": "X",
            "configuration": [{"key": "TOKEN", "type": "secret", "required": True}],
        }), encoding="utf-8")
    subject = HostSubject("local", "admin")
    host = LocalHostAdapter(apps_roots=(apps,), state_root=tmp_path / "state", subject=subject)
    runtime = DefaultAppEngineRuntime(host=host, subject=subject, runtime_root=tmp_path / "runtime")
    original_beta = ConfigurationValue("TOKEN", "synthetic-beta-original", True)
    await host.save_configuration(subject, AppId("beta"), (original_beta,))

    async def authenticate():
        return subject

    app = FastAPI()
    app.include_router(create_app_engine_router(runtime, authenticate=authenticate))
    reading_body, release_body = asyncio.Event(), asyncio.Event()
    alpha_secret = "synthetic-alpha-only"
    beta_secret = "synthetic-beta-replacement"

    async def delayed_body():
        reading_body.set()
        await release_body.wait()
        yield json.dumps({"values": [{"key": "TOKEN", "value": alpha_secret, "secret": True}]}).encode()

    await runtime.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            pending = asyncio.create_task(client.put(
                "/api/app-engine/apps/alpha/configuration", content=delayed_body(),
                headers={"content-type": "application/json"},
            ))
            try:
                # Pause A after selecting its app but before its body arrives.
                await asyncio.wait_for(reading_body.wait(), timeout=5)
                kwargs = ({"json": {"values": [{"key": "TOKEN", "value": beta_secret, "secret": True}]}}
                          if other_method == "PUT" else {})
                other = await client.request(other_method, "/api/app-engine/apps/beta/configuration", **kwargs)
                assert other.status_code == 200, other.text
            finally:
                release_body.set()
                response = await asyncio.wait_for(pending, timeout=5)

            assert response.status_code == 200, response.text
            assert response.json() == {"app_id": "alpha", "saved_keys": ["TOKEN"]}
            assert (await host.configuration(subject, AppId("alpha"))).values == (
                ConfigurationValue("TOKEN", alpha_secret, True),
            )
            expected_beta = ConfigurationValue("TOKEN", beta_secret, True) if other_method == "PUT" else original_beta
            assert (await host.configuration(subject, AppId("beta"))).values == (expected_beta,)
            for app_id in ("alpha", "beta"):
                form = await client.get(f"/api/app-engine/apps/{app_id}/configuration")
                assert form.status_code == 200
                assert form.json()["values"] == [{"key": "TOKEN", "value": "", "configured": True, "secret": True}]
    finally:
        await runtime.close(1.0)


def _write_static_app(root: Path) -> None:
    app = root / "demo"
    app.mkdir(parents=True)
    (app / "app.json").write_text(
        json.dumps({"id": "demo", "label": "Demo", "icon": "D"}),
        encoding="utf-8",
    )
    (app / "index.html").write_text("<h1>demo</h1>", encoding="utf-8")


def _write_managed_app(root: Path, app_id: str = "demo") -> None:
    app = root / app_id
    app.mkdir(parents=True)
    (app / "app.json").write_text(
        json.dumps(
            {
                "manifest_version": 2,
                "id": app_id,
                "label": "Demo",
                "icon": "D",
                "default_target": "web",
                "targets": {
                    "web": {
                        "kind": "web",
                        "runtime": {
                            "driver": "process",
                            "scope": "per_instance",
                            "start": {"argv": [sys.executable, "server.py"]},
                            "health": {
                                "kind": "http",
                                "path": "/health",
                                "timeout_seconds": 3,
                                "interval_seconds": 0.02,
                            },
                            "idle_timeout_seconds": 60,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (app / "index.html").write_text("<h1>demo</h1>", encoding="utf-8")
    (app / "server.py").write_text(
        """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
""".lstrip(),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_streaming_proxy_response_preserves_repeated_headers():
    from app_engine.contracts import ProxyResponse
    from app_engine.routes import _streaming_proxy_response

    async def body():
        yield b"partial"

    response = _streaming_proxy_response(
        ProxyResponse(207, (("x-demo", "one"), ("x-demo", "two")), body())
    )
    assert response.status_code == 207
    assert response.raw_headers == [
        (b"x-demo", b"one"), (b"x-demo", b"two"), (b"x-content-type-options", b"nosniff")]


@pytest.mark.asyncio
@pytest.mark.parametrize("standalone", [False, True])
async def test_proxy_respects_host_response_metadata_without_losing_app_fields(standalone):
    from app_engine.contracts import ProxyResponse
    from app_engine.routes import _streaming_proxy_response

    async def body():
        yield b"unchanged"

    headers = (("DATE", "first"), ("Server", "child"), ("Set-Cookie", "a=1"),
               ("date", "second"), ("Cache-Control", "no-store"), ("Set-Cookie", "b=2"),
               ("server", "other"), ("Last-Modified", "Wed, 01 Jan 2025 00:00:00 GMT"))
    result = ProxyResponse(207, headers, body())
    response = (_streaming_proxy_response(result, host_server_headers=True)
                if standalone else _streaming_proxy_response(result))
    assert response.status_code == 207
    assert [chunk async for chunk in response.body_iterator] == [b"unchanged"]
    assert response.raw_headers == [
        *((k.lower().encode(), v.encode()) for k, v in headers
          if not standalone or k.lower() not in ("date", "server")),
        (b"x-content-type-options", b"nosniff"),
    ]


@pytest.mark.asyncio
async def test_runtime_composes_catalog_gateway_studio_and_diagnostics(tmp_path):
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    apps = tmp_path / "apps"
    apps.mkdir()
    _write_static_app(apps)
    subject = HostSubject("local", "admin")
    host = LocalHostAdapter(
        apps_roots=(apps,), state_root=tmp_path / "state", subject=subject
    )
    runtime = DefaultAppEngineRuntime(
        host=host, subject=subject, runtime_root=tmp_path / "runtime"
    )

    await runtime.start()
    try:
        assert runtime.catalog.snapshot(runtime.catalog_key).apps[0].manifest.app_id == "demo"
        assert runtime.lifecycle.max_active_executions_per_app is None
        diagnostics = runtime.diagnostics()
        assert diagnostics["package_version"]
        assert diagnostics["catalog_generation"] == 1
        assert diagnostics["active_launch_count"] == 0
        assert {item.template_id for item in await runtime.studio.templates()} >= {
            "static-web", "python-uv", "node", "go", "rust"
        }
    finally:
        report = await runtime.close(1.0)
    assert report.incomplete_launch_ids == ()


@pytest.mark.asyncio
async def test_managed_open_returns_503_at_app_execution_capacity_and_recovers(tmp_path):
    from app_engine.routes import create_app_engine_router
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    apps = tmp_path / "apps"
    _write_managed_app(apps)
    subject = HostSubject("local", "admin")
    runtime = DefaultAppEngineRuntime(
        host=LocalHostAdapter(
            apps_roots=(apps,),
            state_root=tmp_path / "state",
            subject=subject,
            trusted_roots=(apps,),
        ),
        subject=subject,
        runtime_root=tmp_path / "runtime",
        max_active_executions_per_app=1,
    )
    await runtime.start()
    api = FastAPI()

    async def authenticate() -> HostSubject:
        return subject

    api.include_router(create_app_engine_router(runtime, authenticate=authenticate))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as client:
            first = await client.post(
                "/api/app-engine/apps/demo/open", json={"instance_id": "one"}
            )
            assert first.status_code == 200, first.text
            launch_id = first.json()["launch_id"]
            reused = await client.post(
                "/api/app-engine/apps/demo/open", json={"instance_id": "one"}
            )
            assert reused.status_code == 200, reused.text
            assert reused.json()["launch_id"] == launch_id
            refused = await client.post(
                "/api/app-engine/apps/demo/open", json={"instance_id": "two"}
            )
            assert refused.status_code == 503, refused.text
            assert refused.json()["detail"]["code"] == "app_capacity_limit"
            stopped = await client.post(f"/api/app-engine/launches/{launch_id}/stop")
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["stopped"] is True
            admitted = await client.post(
                "/api/app-engine/apps/demo/open", json={"instance_id": "two"}
            )
            assert admitted.status_code == 200, admitted.text
            assert admitted.json()["launch_id"] != launch_id
    finally:
        await runtime.close(1.0)


@pytest.mark.asyncio
async def test_local_host_state_and_configuration_are_contained_and_persistent(tmp_path):
    from app_engine.contracts import AppId, ConfigurationValue
    from app_engine.runtime import LocalHostAdapter

    apps = tmp_path / "apps"
    apps.mkdir()
    subject = HostSubject("person", "admin")
    host = LocalHostAdapter(
        apps_roots=(apps,), state_root=tmp_path / "state", subject=subject
    )
    store = await host.resolve_app_state(subject, AppId("demo"))
    await store.save(b'{"ok":true}')
    assert await store.load() == b'{"ok":true}'

    result = await host.save_configuration(
        subject, AppId("demo"), (ConfigurationValue("token", "secret", True),)
    )
    assert result.saved_keys == ("token",)
    resolved = await host.configuration(subject, AppId("demo"))
    assert resolved.values == (ConfigurationValue("token", "secret", True),)


@pytest.mark.asyncio
async def test_reusable_router_exposes_catalog_studio_assets_and_static_session(tmp_path):
    from app_engine.routes import create_app_engine_router
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    apps = tmp_path / "apps"
    apps.mkdir()
    _write_static_app(apps)
    subject = HostSubject("local", "admin")
    runtime = DefaultAppEngineRuntime(
        host=LocalHostAdapter(
            apps_roots=(apps,), state_root=tmp_path / "state", subject=subject
        ),
        subject=subject,
        runtime_root=tmp_path / "runtime",
    )
    await runtime.start()
    api = FastAPI()

    async def authenticate() -> HostSubject:
        return subject

    api.include_router(create_app_engine_router(runtime, authenticate=authenticate))
    transport = httpx.ASGITransport(app=api)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            catalog = await client.get("/api/app-engine/catalog")
            assert catalog.status_code == 200
            assert catalog.json()["apps"][0]["id"] == "demo"
            found = await client.get("/api/app-engine/catalog", params={"q": "dem"})
            assert [app["id"] for app in found.json()["apps"]] == ["demo"]
            filtered = await client.get("/api/app-engine/catalog", params={"category": "games"})
            assert filtered.json()["apps"] == []
            categories = await client.get("/api/app-engine/categories")
            assert {c["id"]: c["count"] for c in categories.json()}["games"] == 0

            studio = await client.get("/api/app-engine/studio/")
            assert studio.status_code == 200
            assert "App Studio" in studio.text
            assert "app-engine-csrf-url" in studio.text
            assert "o.entry_url||o.url" in studio.text
            assert "approval_required" in studio.text
            policy = studio.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in policy and "script-src-attr 'none'" in policy
            nonce = policy.split("'nonce-", 1)[1].split("'", 1)[0]
            assert studio.text.count("<script") == studio.text.count(f'<script nonce="{nonce}">')
            assert "unsafe-inline" not in policy and "style-src-attr 'none'" in policy
            assert studio.text.count("<style") == studio.text.count(f'<style nonce="{nonce}">')
            assert ' style="' not in studio.text, "inline style attributes would be blocked by style-src-attr"
            assert " onclick=" not in studio.text, "inline handlers would be blocked by script-src-attr"

            opened = await client.post("/api/app-engine/apps/demo/open", json={})
            assert opened.status_code == 200
            session_id = opened.json()["session_id"]
            asset = await client.get(
                f"/api/app-engine/sessions/{session_id}/assets/index.html"
            )
            assert asset.status_code == 200
            assert asset.text == "<h1>demo</h1>"
            closed = await client.delete(f"/api/app-engine/sessions/{session_id}")
            assert closed.status_code == 204
    finally:
        await runtime.close(1.0)


@pytest.mark.asyncio
async def test_router_uses_host_authentication_dependency(tmp_path):
    from app_engine.routes import create_app_engine_router
    from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

    apps = tmp_path / "apps"
    apps.mkdir()
    subject = HostSubject("local", "admin")
    runtime = DefaultAppEngineRuntime(
        host=LocalHostAdapter(
            apps_roots=(apps,), state_root=tmp_path / "state", subject=subject
        ),
        subject=subject,
        runtime_root=tmp_path / "runtime",
    )
    await runtime.start()
    api = FastAPI()

    async def deny() -> HostSubject:
        raise HTTPException(401, "login required")

    api.include_router(create_app_engine_router(runtime, authenticate=deny))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as client:
            response = await client.get("/api/app-engine/catalog")
        assert response.status_code == 401
    finally:
        await runtime.close(1.0)


@pytest.mark.asyncio
async def test_studio_import_inspects_the_path_as_the_caller():
    from app_engine.routes import create_app_engine_router

    seen = {}

    class Studio:
        async def inspect_import(self, path, subject=None):
            seen["path"], seen["subject"] = path, subject
            return SimpleNamespace(
                root=path, fingerprint="fp-1", suggested_template_id=None,
                suggested_manifest=None, evidence=("pyproject.toml",),
            )

    caller = HostSubject("alice", "admin")
    api = FastAPI()
    api.include_router(create_app_engine_router(
        SimpleNamespace(studio=Studio()), authenticate=lambda: caller,
    ))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://test"
    ) as client:
        response = await client.post("/api/app-engine/studio/import", json={"path": "/w/app"})

    assert response.status_code == 200, response.text
    assert response.json()["fingerprint"] == "fp-1"
    assert seen == {"path": Path("/w/app"), "subject": caller}
