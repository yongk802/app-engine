"""One effect per prepared MCP state write, even if delivery fails."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app_engine.app_saves import AppSaveStore
from app_engine.assistant import create_assistant_router
from app_engine.transport import wrap_asgi


class Harness:
    def __init__(self, state, adapted=False):
        self.state = state
        self.adapted = adapted
        self.responding = asyncio.Event()
        self.release = asyncio.Event()
        self.restart()

    def restart(self):
        apps = [SimpleNamespace(manifest=SimpleNamespace(app_id=name, root=self.state / name), compatible=True)
                for name in ("notes", "other")]
        catalog = SimpleNamespace(snapshot=lambda key: SimpleNamespace(apps=apps))
        app = FastAPI()
        app.include_router(create_assistant_router(
            SimpleNamespace(catalog=catalog, catalog_key="test"), self.state,
            require_owner_action=lambda request: None, is_launcher_host=lambda request: True,
            available=True, approved=lambda _: False,
        ))
        self.app = wrap_asgi(app) if self.adapted else app

    async def __call__(self, scope, receive, send):
        fault = dict(scope["headers"]).get(b"x-test-fault")

        async def respond(event):
            if event["type"] == "http.response.start":
                if fault == b"drop":
                    raise OSError("lost acknowledgement")
                if fault == b"hold":
                    self.responding.set()
                    await self.release.wait()
            await send(event)

        await self.app(scope, receive, respond)

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self), base_url="http://localhost")


async def call(client, key, arguments, *, tool="apps_write_state", rpc_id=1, fault=""):
    response = await client.post("/api/mcp", headers={
        "Authorization": "Bearer " + key, "x-test-fault": fault,
    }, json={
        "jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    })
    assert response.status_code == 200
    assert response.json()["id"] == rpc_id
    return response.json()["result"]


async def prepare(client, key):
    result = await call(client, key, {"app_id": "notes", "prepare_write": True}, tool="apps_read_state")
    assert not result["isError"], result
    read = result["structuredContent"]
    assert read["expires_in_seconds"] > 0
    assert read["execution_version"] == 1
    return {"app_id": "notes", "execution_id": read["execution_id"],
            "revision": read["revision"], "state": {"note": "first"}}


@pytest.fixture
def effects(monkeypatch):
    writes = []
    publish = AppSaveStore.write

    def counted(store, app_id, raw):
        publish(store, app_id, raw)
        writes.append((app_id, json.loads(raw)))

    monkeypatch.setattr(AppSaveStore, "write", counted)
    return writes


@pytest.mark.asyncio
@pytest.mark.parametrize("adapted", [False, True])
async def test_lost_ack_on_fresh_connection_returns_original_receipt_once(tmp_path, effects, adapted):
    server = Harness(tmp_path, adapted)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        request = await prepare(client, key)
        with pytest.raises(OSError, match="lost acknowledgement"):
            await call(client, key, request, fault="drop")
    async with server.client() as fresh:
        receipt = (await call(fresh, key, request, rpc_id="new"))["structuredContent"]
        assert receipt["execution_version"] == 1
        assert receipt["saved"] and receipt["outcome"] == "committed"
        assert receipt["execution_id"] == request["execution_id"]
        assert effects == [("notes", request["state"])]
        # A retry is the original acknowledgement, never a replay over a later edit.
        AppSaveStore(tmp_path).write("notes", b'{"note":"later"}')
        assert (await call(fresh, key, request))["structuredContent"] == receipt
        for update in ({"state": {"note": "different"}}, {"app_id": "other"}, {"revision": "x"}):
            assert (await call(fresh, key, {**request, **update}))["isError"]
        assert json.loads(AppSaveStore(tmp_path).read("notes")) == {"note": "later"}
        assert len(effects) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["write", "cancel"])
async def test_overlapping_duplicate_and_cancel_preserve_first_terminal_outcome(tmp_path, effects, first):
    server = Harness(tmp_path)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        write = await prepare(client, key)
        cancel = {**write, "cancel_execution": True}
        pending = asyncio.create_task(call(client, key, cancel if first == "cancel" else write, fault="hold"))
        try:
            await asyncio.wait_for(server.responding.wait(), 2)
            duplicate, cancellation = await asyncio.gather(
                call(client, key, write, rpc_id=2), call(client, key, cancel, rpc_id=3))
        finally:
            server.release.set()
            initial = await asyncio.wait_for(pending, 2)
        assert cancellation == initial
        assert initial["structuredContent"]["execution_version"] == 1
        if first == "write":
            assert initial == duplicate
            assert initial["structuredContent"]["outcome"] == "committed"
            assert effects == [("notes", write["state"])]
        else:
            assert initial["structuredContent"]["outcome"] == "cancelled"
            assert not initial["structuredContent"]["saved"]
            assert duplicate["isError"] and "cancelled" in duplicate["content"][0]["text"]
            assert not effects


@pytest.mark.asyncio
async def test_registered_owner_grant_revocation_rotation_and_restart(tmp_path, effects):
    server = Harness(tmp_path)
    async with server.client() as client:
        async def scoped(*tools):
            return (await client.post("/api/assistant/scoped-keys", json={
                "name": "client", "apps": ["notes"], "tools": list(tools),
            })).json()

        master = (await client.post("/api/assistant/key")).json()["key"]
        reader = await scoped("apps_read_state")
        denied = await call(client, reader["key"], {"app_id": "notes", "prepare_write": True},
                            tool="apps_read_state")
        assert denied["isError"]
        owner = await scoped("apps_read_state", "apps_write_state")
        other = await scoped("apps_read_state", "apps_write_state")
        request = await prepare(client, owner["key"])
        for wrong in (master, other["key"], reader["key"]):
            assert (await call(client, wrong, request))["isError"]
            assert (await call(client, wrong, {**request, "cancel_execution": True}))["isError"]
        assert not effects
        assert not (await call(client, owner["key"], request))["isError"]
        assert (await call(client, other["key"], request))["isError"]
        assert (await client.delete("/api/assistant/scoped-keys/" + owner["id"])).status_code == 204
        assert (await client.post("/api/mcp", headers={"Authorization": "Bearer " + owner["key"]},
                                  json={})).status_code == 401
        prepared = await prepare(client, master)
        rotated = (await client.post("/api/assistant/key")).json()["key"]
        assert (await call(client, rotated, prepared))["isError"]
        outstanding = await prepare(client, other["key"])
        assert not (await call(client, other["key"], outstanding))["isError"]
        unstarted = await prepare(client, rotated)
        server.restart()
        for token, original in ((rotated, unstarted), (other["key"], outstanding)):
            reply = await call(client, token, original)
            assert reply["isError"] and "unknown" in reply["content"][0]["text"].lower()
        read = (await call(client, rotated, {"app_id": "notes"}, tool="apps_read_state"))["structuredContent"]
        assert set(read) == {"state", "revision"}
        assert read["state"] == outstanding["state"]
        assert len(effects) == 2


@pytest.mark.asyncio
async def test_panel_cursor_and_mcp_notification_cannot_resume_or_reverse_a_write(tmp_path, effects):
    server = Harness(tmp_path)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        headers = {"Authorization": "Bearer " + key}
        events = "/api/assistant/events"
        assert (await client.get(events)).json() == {"events": [], "cursor": 0}
        write = await prepare(client, key)
        committed = await call(client, key, write, rpc_id=7)
        notice = await client.post("/api/mcp", headers=headers, json={
            "method": "notifications/cancelled", "jsonrpc": "2.0", "params": {"requestId": 7},
        })
        assert notice.status_code == 202 and not notice.content
        assert await call(client, key, {**write, "cancel_execution": True}) == committed
        assert len(effects) == 1
        resumed = await client.get("/api/mcp", headers={**headers, "Last-Event-ID": "7"})
        assert resumed.status_code == 405 and resumed.headers["allow"] == "POST"
        for i in (1, 2):
            result = await call(client, key, {"app_id": "notes"}, tool="apps_open")
            assert result["structuredContent"]["status"] == "queued"
            assert result["structuredContent"]["event_id"] == i
        assert (await client.get(events + "?after=1")).json() == {
            "events": [{"id": 2, "type": "open", "app_id": "notes"}], "cursor": 2,
        }
        server.restart()
        assert (await client.get(events + "?after=1")).json() == {"events": [], "cursor": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
async def test_failure_after_publication_is_uncertain_and_never_redispatched(tmp_path, effects, monkeypatch, failure):
    from app_engine.diagnostics import Signals

    server = Harness(tmp_path)
    signals = Signals()
    server.app = signals.wrap(server.app, "direct")
    publish = AppSaveStore.write

    def fail_after_publish(*args):
        publish(*args)
        raise failure("simulated storage failure")

    monkeypatch.setattr(AppSaveStore, "write", fail_after_publish)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        request = await prepare(client, key)
        if failure is asyncio.CancelledError:
            with pytest.raises(failure):
                await call(client, key, request)
        else:
            assert (await call(client, key, request))["isError"]
        for retry in (request, {**request, "cancel_execution": True}):
            result = await call(client, key, retry)
            assert result["isError"] and "unknown" in result["content"][0]["text"].lower()
            assert "simulated" not in str(result)
        assert effects == [("notes", request["state"])]
    rows = signals.snapshot()["executions"]
    assert [r["event"] for r in rows] == ["write_prepared", "write_unknown", "write_unknown", "write_unknown"]
    assert rows[0]["execution"] and rows[0]["execution"] == rows[1]["execution"]
    assert not rows[2]["execution"] and not rows[3]["execution"]


@pytest.mark.asyncio
async def test_stale_revision_cannot_be_retried_after_content_returns(tmp_path, effects):
    server = Harness(tmp_path)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        saves = AppSaveStore(tmp_path)
        saves.write("notes", b'{"version":1}')
        original = await prepare(client, key)
        saves.write("notes", b'{"version":2}')
        assert (await call(client, key, original))["isError"]
        saves.write("notes", b'{"version":1}')
        assert (await call(client, key, original))["isError"]
        plain = {k: v for k, v in original.items() if k != "execution_id"}
        for invalid in ({"execution_id": ""}, {"execution_id": None}, {"cancel_execution": True},
                        {"execution_id": "x" * 64}, {"resume": True}):
            assert (await call(client, key, {**plain, **invalid}))["isError"]
        assert len(effects) == 3


@pytest.mark.asyncio
async def test_version_negotiation_cannot_fall_back_to_an_unprotected_write(tmp_path, effects):
    server = Harness(tmp_path)
    async with server.client() as client:
        key = (await client.post("/api/assistant/key")).json()["key"]
        discovery = await client.post("/api/mcp", headers={"Authorization": "Bearer " + key},
                                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {item["name"]: item for item in discovery.json()["result"]["tools"]}
        for name in ("apps_read_state", "apps_write_state"):
            assert tools[name]["inputSchema"]["properties"]["execution_version"]["enum"] == [1]
        read = {"app_id": "notes", "prepare_write": True, "execution_version": 1}
        prepared = (await call(client, key, read, tool="apps_read_state"))["structuredContent"]
        write = {"app_id": "notes", "revision": prepared["revision"], "state": {"value": 1},
                 "execution_id": prepared["execution_id"], "execution_version": 1}
        for version in (0, 2, True, "1"):
            bad = {"execution_version": version}
            assert (await call(client, key, {**read, **bad}, tool="apps_read_state"))["isError"]
            assert (await call(client, key, {**write, **bad}))["isError"]
        assert (await call(client, key, {k: v for k, v in write.items() if k != "execution_id"}))["isError"]
        assert (await call(client, key, {**read, "prepare_write": False}, tool="apps_read_state"))["isError"]
        assert not effects
        assert (await call(client, key, write))["structuredContent"]["execution_version"] == 1
        assert effects == [("notes", write["state"])]


def test_capacity_and_admission_deadline_do_not_evict_or_reopen_receipts():
    from app_engine.execution_recovery import PreparedWrites

    now = 1.0
    writes = PreparedWrites(clock=lambda: now)
    seen = []

    def reserve(owner):
        return writes.prepare(owner, "notes", "initial")["execution_id"]

    def apply(execution_id, read=lambda: "initial"):
        return writes.execute(execution_id, b"first", "notes", "initial", "new",
                              cancel=False, current_revision=read, publish=lambda: seen.append("write"))

    first = reserve(b"first")
    original = apply(first)
    outstanding = reserve(b"first")
    for _ in range(writes.PER_OWNER - 2):
        reserve(b"first")
    with pytest.raises(ValueError, match="limit"):
        reserve(b"first")
    for i in range(writes.CAPACITY - writes.PER_OWNER):
        reserve(str(i).encode())
    with pytest.raises(ValueError, match="limit"):
        reserve(b"other")
    assert apply(first) == original

    def slow_read():
        nonlocal now
        now += writes.TTL_SECONDS
        return "initial"

    with pytest.raises(ValueError, match="unknown"):
        apply(outstanding, slow_read)
    with pytest.raises(ValueError, match="unknown"):
        apply(first)
    assert reserve(b"first") not in (first, outstanding)
    assert seen == ["write"]
