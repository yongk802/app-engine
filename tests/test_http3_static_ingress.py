"""A private delivery hint never grants access or changes a dynamic action."""
import asyncio
import base64
import importlib
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.responses import Response

from app_engine.http3_lab_asgi import authenticated_lab_app
from app_engine.http3_lab_settings import resolve_http3_lab
from app_engine.request_limits import STATIC_DELIVERY

AUTHORITY = "demo.localhost:9031"
GENERATION = "a" * 32
ID = "b" * 32
MARKER = b"x-app-engine-lab-static"
HEADER = b"x-app-engine-lab-context"
PATH = "/apps/demo/file.json"


def _scope(mode="probe", extra=(), **settings):
    context = {"version": "1.0", "generation": GENERATION, "request_id": ID, "scheme": "https",
               "authority": AUTHORITY, "client_ip": "127.0.0.1"}
    if mode is not None:
        context["static_read"] = mode
    raw = base64.urlsafe_b64encode(json.dumps(context | settings).encode()).rstrip(b"=")
    return {"type": "http", "scheme": "https", "server": ("127.0.0.1", 12490), "client": ("127.0.0.1", 12491),
            "method": "GET", "headers": [(b"host", AUTHORITY.encode()), (HEADER, raw), *extra],
            "path": PATH, "raw_path": PATH.encode(), "query_string": b""}


async def call(app, scope, enabled=True):
    events = []

    async def receive():
        raise AssertionError("read ahead")

    async def send(event):
        events.append(event)

    await authenticated_lab_app(app, GENERATION, allow_static=enabled)(scope, receive, send)
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [
    _scope(mode=""), _scope(mode="unknown"), _scope(mode=True), _scope(mode="lease", client_ip="192.0.2.1"),
    _scope(extra=[(b"authorization", b"no")]), _scope(extra=[(b"Cookie", b"")]),
    _scope(extra=[(b"accept-encoding", b"gzip")]), _scope(extra=[(MARKER, ID.encode())]),
    _scope(extra=[(b"Range", b"bytes=0-10")]), _scope(extra=[(b"transfer-encoding", b"chunked")]),
    _scope(extra=[(b"content-length", b"1")]), _scope(extra=[(b"accept", b"a"), (b"accept", b"b")]),
    _scope() | {"method": "POST"}, _scope() | {"query_string": b"a"},
    _scope() | {"raw_path": b"/apps/demo/%66ile.json"}, _scope() | {STATIC_DELIVERY: True},
    _scope() | {"path": "/apps/other/file.json", "raw_path": b"/apps/other/file.json"},
    _scope() | {"path": "/api/mcp", "raw_path": b"/api/mcp"},
])
async def test_untrusted_modes_never_reach_a_handler(scope):
    async def fail(*_):
        pytest.fail("unexpected dispatch")

    assert (await call(fail, scope))[0]["status"] == 400
    assert (await call(fail, _scope(), False))[0]["status"] == 400


@pytest.mark.asyncio
async def test_marker_cannot_be_injected_by_client_or_dynamic_backend():
    async def app(scope, _receive, send):
        assert not any(k in {HEADER, MARKER} for k, v in scope["headers"])
        if STATIC_DELIVERY in scope:
            for kind in ("http.response.start", "http.response.trailers"):
                await send({"type": kind, "status": 200, "headers": [(MARKER.upper(), ID.encode()), (MARKER, b"1")]})

    assert not await call(app, _scope(mode=None, extra=[(MARKER, b"client")]))
    events = await call(app, _scope())
    assert len(events) == 2 and all(not e["headers"] for e in events)


@pytest.fixture
def engine_file(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENGINE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP_ENGINE_APPS_DIR", str(tmp_path / "apps"))
    monkeypatch.delenv("APP_ENGINE_PUBLIC_ORIGIN", raising=False)
    import engine
    module = importlib.reload(engine)
    (tmp_path / "file.json").write_text("{}")
    obj = SimpleNamespace(root=tmp_path, entry_point="")
    monkeypatch.setattr(module, "discover", lambda: {"demo": obj})
    return module, obj


@pytest.mark.asyncio
async def test_real_static_access_then_rebind_and_deny(engine_file, monkeypatch):
    engine, obj = engine_file
    hits = []

    async def dynamic(_app, path, request):
        hits.append(path)
        return Response(content=b"dynamic", headers={"X-App-Engine-Lab-Static": ID})

    monkeypatch.setattr(engine, "_proxy_entry_point", dynamic)

    async def app(scope, receive, send):
        try:
            response = await engine.serve_app("demo", Request(scope), "file.json")
        except engine.HTTPException as error:
            response = Response(status_code=error.status_code)
        async def listen_for_disconnect():
            # FileResponse monitors the peer until the copy completes.
            await asyncio.Event().wait()

        await response(scope, listen_for_disconnect, send)

    for mode in ("probe", "lease"):
        events = await call(app, _scope(mode))
        assert events[0]["status"] == 200 and events[-1]["body"] == b"{}"
        assert (MARKER, ID.encode()) in events[0]["headers"]
    obj.entry_point = "http://127.0.0.1:1"
    events = await call(app, _scope("lease"))
    assert events[0]["status"] == 412 and not hits
    events = await call(app, _scope("probe"))
    assert events[0]["status"] == 200 and events[-1]["body"] == b"dynamic" and hits == ["file.json"]
    assert MARKER not in dict(events[0]["headers"])
    obj.entry_point = ""
    file = obj.root / "file.json"
    alias = file.rename(obj.root / "other.json")
    file.symlink_to(alias)
    assert (await call(app, _scope("lease")))[0]["status"] == 412
    assert MARKER not in dict((await call(app, _scope("probe")))[0]["headers"])
    file.unlink()
    file.mkdir()
    (file / "index.html").write_text("index")
    assert (await call(app, _scope("lease")))[0]["status"] == 412
    assert MARKER not in dict((await call(app, _scope("probe")))[0]["headers"])
    with monkeypatch.context() as patch:
        patch.setattr(engine, "_served_on_app_origin", lambda *_: False)
        assert (await call(app, _scope("lease")))[0]["status"] == 403
    monkeypatch.setattr(engine, "_session", lambda *_: SimpleNamespace(may_open=lambda _: False))
    events = await call(app, _scope("lease"))
    assert events[0]["status"] == 404 and MARKER not in dict(events[0]["headers"])


def test_explicit_private_profile_only():
    env = {"APP_ENGINE_TRANSPORT_PROFILE": "go-lab", "APP_ENGINE_HTTP3_TLS_PROFILE": "hybrid-required",
           "APP_ENGINE_HTTP3_EDGE_BINARY": "binary", "APP_ENGINE_HTTP3_CERT_FILE": "cert", "APP_ENGINE_HTTP3_KEY_FILE": "key"}

    def resolve(changes):
        return resolve_http3_lab(env | changes, listen_host="127.0.0.1", asgi_mode="0",
                                 public_origin=False, mcp_proxy=False, trust_proxy=False)

    flag = "APP_ENGINE_HTTP3_STATIC_LAB"
    assert "static_lab" not in resolve({})
    assert resolve({flag: "1"})["static_lab"] is True
    for changes in [{flag: "yes"}, {flag: "1", "APP_ENGINE_HTTP3_TLS_PROFILE": "compatibility"},
                    {flag: "1", "APP_ENGINE_TRANSPORT_PROFILE": "conventional"},
                    {flag: "1", "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT": "9433"}]:
        with pytest.raises(SystemExit):
            resolve(changes)


@pytest.mark.asyncio
async def test_worker_requires_verified_private_hint_and_app_authorization(engine_file, monkeypatch):
    from importlib.metadata import version
    import os
    from app_engine.http3_file_worker import FileWorkers

    if os.name != "posix" or version("starlette") != "1.10.0":
        pytest.skip("requires registered lab environment")
    engine, obj = engine_file
    payload = b"a" * 65536
    (obj.root / "file.json").write_bytes(payload)

    async def app(scope, receive, send):
        try:
            response = await engine.serve_app("demo", Request(scope), "file.json")
        except engine.HTTPException as error:
            response = Response(status_code=error.status_code)
        await response(scope, receive, send)

    async def pending():
        await asyncio.Future()

    async def get(ingress, scope):
        events = []
        async def send(event):
            events.append(event)
        await ingress(scope, pending, send)
        return events[0], b"".join(event.get("body", b"") for event in events)

    with FileWorkers() as workers:
        with pytest.raises(ValueError):
            authenticated_lab_app(app, GENERATION, file_response=workers.response)
        ingress = authenticated_lab_app(app, GENERATION, allow_static=True, file_response=workers.response)
        unhinted, data = await get(ingress, _scope(None))
        assert unhinted["status"] == 200 and data == payload and workers.counts()["admitted"] == 0
        for mode in ("probe", "lease"):
            event, data = await get(ingress, _scope(mode))
            assert event["status"] == 200 and data == payload
            assert dict(event["headers"])[MARKER] == ID.encode()
        assert workers.counts()["completed"] == 2
        malformed, _ = await get(ingress, _scope(extra=[(b"authorization", b"dummy")]))
        assert malformed["status"] == 400
        with monkeypatch.context() as m:
            m.setattr(engine, "_served_on_app_origin", lambda *_: False)
            assert (await get(ingress, _scope()))[0]["status"] == 403
        with monkeypatch.context() as m:
            m.setattr(engine, "_session", lambda *_: SimpleNamespace(may_open=lambda _: False))
            assert (await get(ingress, _scope("lease")))[0]["status"] == 404
        obj.entry_point = "http://127.0.0.1:1"
        assert (await get(ingress, _scope("lease")))[0]["status"] == 412
        assert workers.counts()["admitted"] == 2 and workers.counts()["active"] == 0
