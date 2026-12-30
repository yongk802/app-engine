"""Deterministic Q-F01 tests. No process launches, sockets or live TLS."""

import hashlib
import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_legacy

    return verify_transport_legacy


def test_combined_profile_and_conventional_proxy_have_private_boundaries(trial, tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_TRUST_SAME_ORIGIN_APPS", "1")
    monkeypatch.setenv("APP_ENGINE_NATIVE_HTTP3", "1")
    lab = trial.Lab(tmp_path, SimpleNamespace(edge=tmp_path / "edge"), [20001, 20002, 20003])
    classic, go = lab.environment(False), lab.environment(True)
    for env in (classic, go):
        assert env["APP_ENGINE_HOST"] == "127.0.0.1"
        assert env["APP_ENGINE_PUBLIC_ORIGIN"] == "https://" + trial.HOST + ":20001"
        assert env["APP_ENGINE_PUBLIC_APPS"] == "legacy,transport-managed"
        assert env["APP_ENGINE_APP_ORIGINS"] == "subdomain"
        assert "APP_ENGINE_TRUST_SAME_ORIGIN_APPS" not in env
        assert env["APP_ENGINE_TRANSPORT_DIAGNOSTICS"] == "1"
    assert classic["APP_ENGINE_TRUST_PROXY"] == "1" and classic["APP_ENGINE_PORT"] == "20002"
    assert not any(k.startswith(("APP_ENGINE_NATIVE_", "APP_ENGINE_HTTP3_", "APP_ENGINE_MCP_"))
                   for k in classic)
    assert go["APP_ENGINE_TRUST_PROXY"] == "0" and go["APP_ENGINE_PORT"] == "20001"
    assert go["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required"
    assert go["APP_ENGINE_NATIVE_HTTP3"] == "1"
    assert go["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"] == "20003"
    assert go["APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE"].startswith(str(tmp_path))
    cfg = trial.conventional_config(20001, 20002)
    assert cfg.count("listen ") == 1 and "listen 127.0.0.1:20001 ssl;" in cfg
    assert "server 127.0.0.1:20002;" in cfg and "location = /api/mcp { return 404; }" in cfg
    assert 'proxy_set_header X-App-Engine-MTLS-Proxy "";' in cfg
    assert "proxy_set_header Host $http_host;" in cfg and "proxy_set_header Upgrade $http_upgrade;" in cfg
    assert "proxy_set_header Connection $connection_upgrade;" in cfg


def test_wire_pins_one_endpoint_and_never_places_credentials_in_argv(trial, tmp_path, monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=b'{}\n200 3 0 127.0.0.1 20001 2'))
    monkeypatch.setattr(trial.subprocess, "run", run)
    client = trial.Client(tmp_path, "curl", 20001, "3", [])
    assert client.call("owner", "/api/apps", headers=("X-App-Engine-Admin: private",)) == {}
    argv, = run.call_args.args
    args = run.call_args.kwargs
    assert argv[1] == "-q" and "--http3-only" in argv and "--insecure" not in argv and "--location" not in argv
    assert "--noproxy" in argv and "--max-time" in argv and "private" not in str(argv)
    assert set(args["env"]) <= {"PATH", "HOME", "LC_ALL"}
    recipe = args["input"].decode()
    assert 'resolve = "' + trial.HOST + ':20001:127.0.0.1"' in recipe
    assert "X-App-Engine-Admin: private" in recipe and "cacert" in recipe
    assert "https://" + trial.HOST + ":20001/api/apps" in recipe
    for path in ("/api/mcp", "//other", "/join/x\nbad", "https://other/", "/join/../bad", "/foo{a,b}"):
        with pytest.raises(trial.CheckFailed):
            client.call("owner", path)
    with pytest.raises(trial.CheckFailed):
        client.call("owner", "/api/apps", app="unknown")
    run.assert_called_once()
    assert client.call("owner", "/apps/legacy/data.bin", app="legacy", raw=True) == b"{}"
    with pytest.raises(trial.CheckFailed):
        client.call("owner", "/api/other")


@pytest.mark.parametrize("metadata", [b"401 3 0 127.0.0.1 20001 2", b"200 2 0 127.0.0.1 20001 2",
                                     b"200 3 1 127.0.0.1 20001 2", b"200 3 0 127.0.0.2 20001 2",
                                     b"200 3 0 127.0.0.1 20002 2", b"200 3 0 127.0.0.1 20001 3"])
def test_fallback_wrong_peer_or_short_body_is_not_success(trial, tmp_path, monkeypatch, metadata):
    monkeypatch.setattr(trial.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=0,
                                                                                 stdout=b"{}\n" + metadata)))
    client = trial.Client(tmp_path, "curl", 20001, "3", [])
    with pytest.raises(trial.CheckFailed):
        client.call("player", "/api/apps")
    assert not client.statuses


class SyntheticBrowser:
    def __init__(self, trial, defect=""):
        self.trial, self.defect = trial, defect
        self.port, self.hidden, self.saves, self.issued = 20001, [], {}, []
        self.origin = "https://" + trial.HOST + ":20001"
        self.statuses = []
        self.lease, self.launch = {}, "d" * 32
        self.fingerprint = "a" * 64
        self.admin = "X-App-Engine-Admin: private"
        self.approved = False

    def apps(self, role):
        def row(app, label, icon, token):
            url = self.origin.replace("://", "://" + app + ".") + f"/apps/{app}/#atrium_state_token={token}"
            return {"id": app, "label": label, "icon": icon, "url": url}
        managed = row(self.trial.APP, "Managed Transport Benchmark", "B", ("x" if role == "owner" else "y") * 43)
        managed["engine_managed"] = True
        legacy = row("legacy", "Legacy", "L", "z" * 43)
        if self.defect == "authority":
            managed["url"] = managed["url"].replace(":20001", ":20002")
        if self.defect == "manifest":
            managed["icon"] = "changed"
        return [managed, legacy] if role == "owner" or self.defect == "extra" else [managed]

    def call(self, role, path, status=200, *, method="GET", app="", origin=None, headers=(), value=None, raw=False):
        self.statuses.append(status)
        if path in ("/admin/sign-in", "/join/" + "c" * 32):
            assert method == "POST" and status == 303
            return b""
        if path == "/":
            admin = "private" if role == "owner" or self.defect == "admin" else ""
            return f"const ENGINE_ROLE='{role}', ENGINE_USER=''; 'X-App-Engine-Admin':'{admin}'".encode()
        if path == "/admin/players":
            assert role == "owner" and self.admin in headers and value["apps"] == [self.trial.APP] and status == 201
            return {"invite": ("https://wrong.invalid" if self.defect == "invite" else self.origin) + "/join/" + "c" * 32}
        if path == "/api/apps":
            return self.apps(role)
        if path.startswith("/apps/legacy/"):
            assert status == (404 if role == "player" else 403 if not app else 200)
            if status == 200:
                return self.trial.switch.STATIC if path.endswith("/") else self.trial.DOWNLOAD
            return {}
        if path == self.trial.SAVE:
            matched = "X-App-State-Token: " + ("x" if role == "owner" else "y") * 43 in headers
            assert app == self.trial.APP and status == (200 if matched else 403)
            if not matched:
                return {}
            if method == "PUT":
                self.saves[role] = value
                return {"ok": True}
            return self.saves.get("owner" if self.defect == "save" else role, {})
        if "/sessions/" in path:
            return self.session(role, path, status, method, app, origin, headers, value)
        return self.launch_plan(role, path, status, method, headers)

    def launch_plan(self, role, path, status, method, headers):
        if path.endswith("/preview"):
            return {"approval_required": True, "fingerprint": self.fingerprint,
                    "scope": {"app_id": self.trial.APP, "target_id": "web", "subject_id": None, "instance_id": None}}
        if path.endswith("/approve"):
            assert self.fingerprint in path and method == "POST"
            if role == "player":
                assert status == 404
                return {}
            assert status == 204 and self.admin in headers
            self.approved = True
            return b""
        if path == self.trial.managed.OPEN:
            assert method == "POST"
            if not self.approved:
                assert status == 409
                return {"detail": {"code": "approval_required", "fingerprint":
                                   "0" * 64 if self.defect == "plan" else self.fingerprint}}
            sid = f"{len(self.issued) + 1:032x}"
            self.issued.append(sid)
            self.lease[sid] = role
            return {"app_id": self.trial.APP, "session_id": sid, "launch_id":
                    "e" * 32 if self.defect == "launch" and role == "player" else self.launch}
        pytest.fail("unexpected route")

    def session(self, role, path, status, method, app, origin, headers, value):
        sid = path.split("/")[4]
        if method == "DELETE":
            assert status == 204 and self.lease.pop(sid) == role and not app
            return b""
        assert app == self.trial.APP
        if self.lease.get(sid) != role or origin == self.origin:
            assert status == (404 if self.lease.get(sid) != role else 403)
            return {}
        if "Upgrade: websocket" in headers:
            assert status == 400
            return {"detail": {"code": "other" if self.defect == "ws" else "websocket_route_required"}}
        assert status == 200
        if path.endswith("/upload"):
            assert method == "POST" and value == self.trial.UPLOAD
            return {"bytes": len(value), "sha256": hashlib.sha256(value + (b"x" if self.defect == "digest" else b"")).hexdigest()}
        if path.endswith("/health"):
            return {"ok": True, "pid": 123}
        assert path.endswith("/short")
        return {"ok": True}


def test_owner_player_and_both_saves_survive_each_restart(trial):
    client = SyntheticBrowser(trial)
    old = None
    for index in range(4):
        client.statuses.clear()
        client.lease.clear()
        client.launch = f"{index + 11:032x}"
        witness = Mock()
        old = trial.workflow(client, witness, index, old, "secret", {})
        assert old["session_id"] in client.lease and len(client.lease) == 2
        assert len(client.issued) == 4 * (index + 1)
        assert client.saves["owner"] != client.saves["player"]
        assert witness.active.call_args.args == (123,)
        assert not index or len(client.statuses) == 32
        assert (400 in client.statuses) == (index == 0)
        assert (409 in client.statuses) == (index == 0)


@pytest.mark.parametrize("defect", ["authority", "manifest", "extra", "admin", "invite", "plan", "launch",
                                    "save", "ws", "digest"])
def test_workflow_rejects_inconsistent_claims(trial, defect):
    with pytest.raises(trial.CheckFailed):
        trial.workflow(SyntheticBrowser(trial, defect), Mock(), 0, None, "secret", {})


def test_trace_matches_both_hops_for_every_strict_exchange(trial, monkeypatch):
    sample = {"status": 200, "request_id": "a", "request_bytes": len(trial.UPLOAD), "route": "/api/app-engine/*",
              "outcome": "terminal_send_returned"}
    engine = {"traces": [sample, {**sample, "request_id": "b"}], "by_ingress": {"edge": 2},
              "reports": {"completed": 2, "limited": 0, "reaped": 0},
              "cleanup": {"recovery_attempts": 0, "incomplete_launches": 0},
              "executions": [{"event": item, "execution": "x"} for item in ("ready", "stopping", "stopped")]}
    pair = {"outcome": "ok", "protocol": "h3", "frontend": {"alpn": "h3"}}
    pairs = {"a": pair, "b": pair.copy()}
    edge = {"completed": 2}
    monkeypatch.setattr(trial.drain.diagnostics, "edge_pairs", Mock(return_value=pairs))
    trial.audit(engine, edge, "3", [200, 200])
    for change in ({"protocol": "h2"}, {"frontend": {"alpn": "none"}}, {"outcome": "error"}):
        pairs["b"] = {**pair, **change}
        with pytest.raises(trial.CheckFailed):
            trial.audit(engine, edge, "3", [200, 200])
    pairs["b"] = pair
    for change in ({"request_id": "other"}, {"status": 404}, {"request_bytes": len(trial.UPLOAD) - 1}):
        engine["traces"][1] = {**sample, "request_id": "b", **change}
        with pytest.raises(trial.CheckFailed):
            trial.audit(engine, edge, "3", [200, 200])
    engine["traces"] = [sample, {**sample, "request_id": "b"},
                        {**sample, "request_id": "c", "request_bytes": 0, "status": 403}]
    pairs["c"] = {**pair, "outcome": "rejected"}
    edge["completed"] = engine["by_ingress"]["edge"] = engine["reports"]["completed"] = 3
    trial.audit(engine, edge, "3", [200, 200, 403])
    pairs["c"]["outcome"] = "ok"
    with pytest.raises(trial.CheckFailed):
        trial.audit(engine, edge, "3", [200, 200, 403])


def test_failed_workflow_still_retires_every_known_listener(trial, tmp_path, monkeypatch):
    events = []

    @contextmanager
    def watched(root, env, log, hidden, cell):
        try:
            yield SimpleNamespace(pid=999), Mock()
        finally:
            events.append("engine")
            cell["managed_child_released"] = True

    def failure(*args):
        (tmp_path / "child.log").write_bytes(b"Uvicorn running on http://127.0.0.1:20005 (child)")
        raise KeyboardInterrupt("private error")

    monkeypatch.setattr(trial.switch, "watched_engine", watched)
    monkeypatch.setattr(trial.drain, "defer_interrupts", nullcontext)
    monkeypatch.setattr(trial, "ready", lambda *args: 20004)
    monkeypatch.setattr(trial, "workflow", failure)
    monkeypatch.setattr(trial, "retired", lambda ports: events.append(list(ports)))
    options = SimpleNamespace(edge=tmp_path / "edge", curl=tmp_path / "curl")
    lab = trial.Lab(tmp_path, options, [20001, 20002, 20003])
    cell = {}
    with pytest.raises(KeyboardInterrupt):
        lab.generation(1, {}, cell)
    assert events == ["engine", [20001, 20003, 20004, 20005]]
    assert cell["ports_released"] is True and cell.get("status") != "PASS"


def test_interrupted_start_recovers_observed_ports_before_reporting_failure(trial, tmp_path, monkeypatch):
    log = tmp_path / "owner.log"
    log.write_bytes(b"App Engine Go lab ready at https://127.0.0.1:20001 "
                    b"(backhaul https://127.0.0.1:20004, MCP backhaul https://127.0.0.1:20003)\n")
    child = tmp_path / "child.log"
    child.write_bytes(b"PRIVATE KEY-----\n")
    retired = Mock()
    monkeypatch.setattr(trial, "retired", retired)
    cell = {}
    with pytest.raises(trial.drain.CheckFailed):
        trial.release_ports([20001, 20003], True, log, child, cell)
    retired.assert_called_once_with([20001, 20003, 20004])
    assert not cell.get("ports_released")


def test_cookie_jar_requires_secure_launcher_domain(trial, tmp_path, monkeypatch):
    cookie = f"#HttpOnly_.{trial.HOST}\tTRUE\t/\tTRUE\t123\tapp_engine_session\t{'x' * 43}\n"
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"\n303 1.1 0 127.0.0.1 20001 0"))
    monkeypatch.setattr(trial.subprocess, "run", run)
    client = trial.Client(tmp_path, "curl", 20001, "1.1", [])
    jar = tmp_path / "owner.cookies"
    jar.write_text(cookie)
    client.call("owner", "/admin/sign-in", 303, method="POST", value="secret=private")
    assert client.hidden == ["x" * 43]
    assert "secret=private" not in str(run.call_args.args)
    for invalid in (cookie.replace(trial.HOST, "other.invalid"), cookie.replace("TRUE", "FALSE")):
        jar.write_text(invalid)
        with pytest.raises(trial.CheckFailed):
            client.call("owner", "/admin/sign-in", 303, method="POST", value="secret=private")


def test_failed_or_drifting_inputs_are_not_published_as_success(trial, monkeypatch, caplog):
    run = Mock()
    monkeypatch.setattr(trial, "exercise", run)
    monkeypatch.setattr(trial, "inputs", Mock(side_effect=ValueError("fixture-private")))
    report = trial.measure(None)
    assert report["status"] == "BLOCKED"
    run.assert_not_called()
    monkeypatch.setattr(trial, "inputs", Mock(side_effect=[{}, {"x": "fixture-private"}]))
    assert trial.measure(None)["status"] == "FAIL"
    run.side_effect = KeyboardInterrupt("fixture-private")
    monkeypatch.setattr(trial, "inputs", Mock(return_value={}))
    report = trial.measure(None)
    assert report["status"] == "FAIL" and report["go_default"] is False and report["release"] == "BLOCKED"
    assert "fixture-private" not in json.dumps(report) + caplog.text
