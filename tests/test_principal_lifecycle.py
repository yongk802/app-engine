"""Synthetic ASGI events and private files only. No engine, subprocess or listener."""
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/"scripts"))
    import verify_principal_lifecycle
    return verify_principal_lifecycle


def scope(trial):
    return {"type": "http", "method": "POST", "path": "/upload",
            "state": {"session": SimpleNamespace(subject_id="player", role="player",
                                                may_open=lambda app: app == trial.APP)}}


def test_owner_action_after_first_body_before_dispatch(trial):
    order = []
    first = {"type": "http.request", "body": trial.FIRST, "more_body": True}
    second = {"type": "http.request", "body": trial.LAST}
    messages = iter([first, second])

    async def receive():
        order.append("received")
        return next(messages)

    async def action():
        order.append("owner")

    async def fixture(_, pull, send):
        order.append("route")
        assert await pull() is first
        order.append("dispatch")
        assert await pull() is second
        await send({"type": "http.response.start", "status": 200})

    async def send(message):
        order.append("sent")

    window = trial.Window(fixture, "/upload", "player", action)
    asyncio.run(window(scope(trial), receive, send))
    assert order == ["route", "received", "owner", "dispatch", "received", "sent"]
    assert window.released


@pytest.mark.parametrize("fault", ["missing", "wrong_subject", "ungranted", "origin_path",
                                   "response_first", "empty", "terminal", "disconnect", "owner_failure"])
def test_no_confirmation_from_wrong_order_or_missing_subscription(trial, fault):
    data = scope(trial)
    first = {"type": "http.request", "body": trial.FIRST, "more_body": True}
    if fault == "wrong_subject":
        data["state"]["session"].subject_id = "other"
    elif fault == "ungranted":
        data["state"]["session"].may_open = lambda _: False
    elif fault == "origin_path":
        data["path"] = "/other"
    elif fault == "empty":
        first["body"] = b""
    elif fault == "terminal":
        first["more_body"] = False
    elif fault == "disconnect":
        first["type"] = "http.disconnect"

    async def receive():
        return first

    async def fixture(_, pull, send):
        if fault == "missing":
            return
        if fault == "response_first":
            await send({"type": "http.response.start", "status": 404})
        await pull()

    async def action():
        assert fault == "owner_failure"
        raise trial.switch.CheckFailed

    async def send(_):
        pytest.fail("premature response")

    window = trial.Window(fixture, "/upload", "player", action)
    with pytest.raises(trial.switch.CheckFailed):
        asyncio.run(window(data, receive, send))
    assert not window.released


def test_app_dispatch_and_state_are_separately_checked(trial, tmp_path):
    root = tmp_path/"apps"/trial.APP
    root.mkdir(parents=True)
    app = root/"server.py"
    app.write_bytes(trial.managed.FIXTURE.read_bytes())
    trial.instrument(tmp_path)
    assert trial.counters(tmp_path, ()) == (0, 0)
    compile(app.read_text(), "synthetic", "exec")
    sent = tmp_path/"dispatch"
    effects = tmp_path/"effects"
    sent.write_bytes(b"D")
    with pytest.raises(trial.switch.CheckFailed):
        trial.counters(tmp_path, ())
    with pytest.raises(trial.switch.CheckFailed):
        trial.counters(tmp_path, (trial.PAYLOAD,))
    effects.write_bytes(hashlib.sha256(trial.PAYLOAD).digest())
    assert trial.counters(tmp_path, (trial.PAYLOAD,)) == (1, 1)
    effects.write_bytes(b"?"*32)
    with pytest.raises(trial.switch.CheckFailed):
        trial.counters(tmp_path, (trial.PAYLOAD,))
    sent.write_bytes(b"")
    with pytest.raises(trial.switch.CheckFailed):
        trial.counters(tmp_path, ())


def test_requires_live_opt_in_and_redacts_failure(trial, monkeypatch, capsys):
    def fail(report):
        print("private-cookie-value")
        raise RuntimeError("private-identity")
    monkeypatch.setattr(trial, "exercise", fail)
    assert trial.main([]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "BLOCKED"
    assert trial.main(["--live"]) == 1
    result = capsys.readouterr()
    assert "private-" not in result.out and not result.err
    data = json.loads(result.out)
    assert data["go_default"] is False and data["release"] == "BLOCKED" and data["status"] != "PASS"


@pytest.mark.parametrize("alter", ["none", "domain", "secure", "httponly", "length"])
def test_only_fixture_session_retained(trial, alter):
    cookie = "app_engine_session=" + "A"*43
    header = cookie + "; Domain=play.localhost; Path=/; Secure; HttpOnly; SameSite=lax"
    invalid = {"domain": ("play.localhost", "legacy.play.localhost"), "secure": ("; Secure", ""),
               "httponly": ("; HttpOnly", ""), "length": ("AAA", "AA")}
    if alter != "none":
        header = header.replace(*invalid[alter])
    response = trial.httpx.Response(303, headers={"set-cookie": header})
    client = SimpleNamespace(headers={}, cookies={"old": True})
    if alter == "none":
        trial.sign_in(client, response)
        assert client.headers == {"Cookie": cookie} and not client.cookies
    else:
        with pytest.raises(trial.switch.CheckFailed):
            trial.sign_in(client, response)
        assert client.headers == {}


@pytest.mark.parametrize("fault", ["none", "owner_noop", "signed_out", "dispatched", "effect", "success",
                                   "other_error", "bad_digest", "early_dispatch"])
def test_in_flight_decisions_with_synthetic_asgi_messages(trial, tmp_path, fault):
    dispatched = tmp_path/"dispatch"
    effects = tmp_path/"effects"
    dispatched.touch()
    effects.touch()
    row = {"id": "player", "apps": [trial.APP], "disabled": False, "signed_in": True}
    admin = {"X-App-Engine-Admin": "temporary"}
    player = SimpleNamespace(headers={"Cookie": "temporary"})

    class Owner:
        async def get(self, path):
            assert path == "/admin/players"
            return SimpleNamespace(status_code=200, json=lambda: {"players": [row]})

        async def post(self, path, *, json, headers):
            assert path == "/admin/players/player" and headers == admin
            row.update(json)
            if not row["apps"]:
                if fault == "owner_noop":
                    row["apps"] = [trial.APP]
                if fault == "signed_out":
                    row["signed_in"] = False
            return SimpleNamespace(status_code=200, json=lambda: {"player": row})

    async def fake_asgi(data, receive, send):
        assert data["server"][0] == "127.0.0.1"
        headers = dict(data["headers"])
        assert headers[b"host"].decode() == trial.TARGET and headers[b"cookie"] == b"temporary"
        assert headers[b"origin"].decode() == "https://" + trial.TARGET
        data["state"] = scope(trial)["state"]
        if fault == "early_dispatch":
            dispatched.write_bytes(b"D")
        first = await receive()
        allowed = row["apps"] == [trial.APP]
        if allowed:
            payload = first["body"] + (await receive())["body"]
            assert not (await receive())["more_body"] and payload == trial.PAYLOAD
            dispatched.write_bytes(b"D")
            digest = hashlib.sha256(payload)
            effects.write_bytes(digest.digest())
            status = 200
            reply = {"bytes": len(payload), "sha256": "" if fault == "bad_digest" else digest.hexdigest()}
        else:
            if fault == "dispatched":
                dispatched.write_bytes(b"DD")
            if fault == "effect":
                effects.write_bytes(b"?"*32)
            status = 200 if fault == "success" else 404
            reply = {} if fault == "other_error" else trial.DENIED
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": json.dumps(reply).encode()})

    async def pair():
        arguments = (fake_asgi, tmp_path, Owner(), player, "/upload", "player", admin)
        allowed = await trial.during(*arguments, revoke=False)
        revoked = await trial.during(*arguments, revoke=True)
        return allowed, revoked

    if fault != "none":
        with pytest.raises(trial.switch.CheckFailed):
            asyncio.run(pair())
    else:
        allowed, revoked = asyncio.run(pair())
        assert (allowed["status"], allowed["dispatches"], allowed["effects"]) == (200, 1, 1)
        assert (revoked["status"], revoked["dispatches"], revoked["effects"]) == (404, 0, 0)
