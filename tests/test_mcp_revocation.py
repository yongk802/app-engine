"""Synthetic Q-S03 transcripts only. No listeners, loopback probes, curl or Go."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_mcp_revocation

    return verify_mcp_revocation


class Transcript:
    def __init__(self, lab, fault):
        self.lab, self.fault = lab, fault
        self.keys, self.requests, self.deleted, self.calls = [], [], [], []

    def owner(self, method, path, status, value=None):
        assert path == self.lab.KEYS or path.startswith(self.lab.KEYS + "/")
        if method == "POST":
            assert status == 200
            index = str(len(self.keys) + 1)
            row = {**value, "id": index * 16, "key": "ae_scoped_" + index * 43}
            if self.fault == "scope":
                row["apps"] = ["other"]
            if len(self.keys) and self.fault in ("id", "key"):
                row[self.fault] = self.keys[0][self.fault]
            self.keys.append(row)
            return row.copy()
        if method == "DELETE":
            assert status == 204 and not self.deleted and len(self.calls) == 2
            self.deleted.append(path.rsplit("/", 1)[-1])
            return None
        assert method == "GET" and status == 200
        rows = [{k: v for k, v in row.items() if k != "key"} for row in self.keys
                if row["id"] not in self.deleted or self.fault == "retained"]
        if self.fault == "extra":
            rows.append(rows[0])
        return {"keys": rows[::-1]}

    def rpc(self, key, msg, status=200, role="machine"):
        self.requests.append((key, msg, status, role))
        if role != "machine" or not key:
            assert status == {"missing": 400, "wrong": 403, "machine": 401}[role]
            return
        grant, = [r for r in self.keys if r["key"] == key]
        if grant["id"] in self.deleted:
            assert status == 401
            if self.fault == "dispatch":
                self.calls.append(("/mark", 18))
            return
        assert status == 200
        if msg["method"] == "tools/list":
            return {"tools": [{"name": "wrong" if self.fault == "discovery" else self.lab.TOOL}]}
        if not grant["tools"]:
            if self.fault == "overgrant":
                self.calls.append(("/mark", 18))
            return {"isError": True, "content": [{"type": "text", "text": "Tool is outside this key grant"}]}
        assert msg["params"] == {"name": self.lab.TOOL, "arguments": {"action": "mark"}}
        self.calls.append(("/mark", 18))
        if self.fault == "duplicate" and self.deleted:
            self.calls.append(("/mark", 18))
        result = {"count": 0 if self.fault == "false_ack" else len(self.calls)}
        return {"isError": False, "structuredContent": result, "content": [{"type": "text", "text": json.dumps(result)}]}


def test_revoke_a_live_writer_preserves_an_equivalent_sibling(lab):
    trace = Transcript(lab, None)
    hidden, report = [], {}
    lab.grants(trace.owner, trace.rpc, trace.calls, hidden, report)
    target, = [row for row in trace.keys if row["id"] in trace.deleted]
    sibling, = [row for row in trace.keys if row["id"] not in trace.deleted and row["tools"]]
    assert len(trace.calls) == 3 and target["tools"] == sibling["tools"] == [lab.TOOL]
    assert [s for k, msg, s, r in trace.requests if k == target["key"] and r == "machine"
            and msg["method"] == "tools/call"] == [200, 401]
    assert [s for k, msg, s, r in trace.requests if k == sibling["key"]] == [200, 200]
    assert all(row[field] in hidden for row in trace.keys for field in ("id", "key"))
    assert all(value not in json.dumps(report) for value in hidden)
    assert report["owner_delete"] == 204 and report["revoked_call"] == 401
    assert report["revoked_dispatches"] == report["revoked_effects"] == 0
    assert report["sibling_after"] == 200


@pytest.mark.parametrize("fault", ["id", "key", "scope", "retained", "extra", "dispatch", "duplicate", "discovery",
                                  "false_ack", "overgrant"])
def test_false_receipts_and_lost_scope_are_rejected(lab, fault):
    trace = Transcript(lab, fault)
    with pytest.raises(lab.ack.CheckFailed):
        lab.grants(trace.owner, trace.rpc, trace.calls, [], {})


def test_h3_owner_uses_only_approved_loopback_endpoints_with_secrets_off_argv(lab, tmp_path, monkeypatch):
    password, capability, token, handle = "a" * 48, "x" * 43, "Y" * 43, "f" * 16
    fixture = SimpleNamespace(root=tmp_path, ports=[44001], ca=tmp_path / "ca.crt",
                              env={"APP_ENGINE_ADMIN_SECRET": password})
    plan = {"url": "http://127.0.0.1:45001", "fingerprint": "b" * 64, "approved": False}
    replies = iter([(303, ""), (200, f"const ENGINE_ROLE='owner', 'X-App-Engine-Admin':'{capability}'"),
                    (200, json.dumps(plan)), (200, '{"approved":true}'), (204, "")])
    configs, hidden = [], []

    def run(argv, **kw):
        status, body = next(replies)
        assert not any(value in str(argv) + str(kw["env"]) for value in (password, capability, token, handle))
        assert {"--http3-only", "--noproxy", "*", "--config", "-", "--tlsv1.3", "--max-time"} <= set(argv)
        config = kw["input"].decode()
        configs.append(config)
        assert 'resolve = "play.deployment.test:44001:127.0.0.1"' in config
        if status == 303:
            assert password in config and "cookie-jar" in config
            (tmp_path / "owner.cookies").write_text(
                f"#HttpOnly_.play.deployment.test\tTRUE\t/\tTRUE\t1\tapp_engine_session\t{token}\n")
        if len(configs) > 2:
            assert capability in config
        return SimpleNamespace(returncode=0, stdout=f"{body}\n{status} 3 0 127.0.0.1 44001".encode(), stderr=b"")

    monkeypatch.setattr(lab.subprocess, "run", run)
    owner = lab.Owner(fixture, "/fixture/curl", hidden)
    owner.approve(plan)
    assert {capability, token, plan["fingerprint"]} <= set(hidden)
    owner("DELETE", lab.KEYS + "/" + handle, 204)
    assert handle in configs[-1] and len(configs) == 5
    for path in (lab.KEYS + "/../other", lab.KEYS + "/" + handle + "?other", "//remote.invalid", "/api/mcp"):
        with pytest.raises(lab.ack.CheckFailed):
            owner("DELETE", path, 204)


@pytest.mark.parametrize("bad", ["transport", "cert", "host", "wrong_port", "status", "nonempty", "stderr"])
def test_owner_refuses_partial_or_misrouted_revocation(lab, tmp_path, monkeypatch, bad):
    fixture = SimpleNamespace(root=tmp_path, ports=[44001], ca=tmp_path / "ca.crt")
    owner = lab.Owner(fixture, "/fixture/curl", [])
    owner.admin = "Z" * 43
    values = {"transport": "204 2 0 127.0.0.1 44001", "cert": "204 3 1 127.0.0.1 44001",
              "host": "204 3 0 127.0.0.2 44001", "wrong_port": "204 3 0 127.0.0.1 44002",
              "status": "404 3 0 127.0.0.1 44001"}
    trailer = values.get(bad, "204 3 0 127.0.0.1 44001").encode()
    response = SimpleNamespace(returncode=0, stdout=(b"data" if bad == "nonempty" else b"") + b"\n" + trailer,
                               stderr=b"synthetic-private-marker" if bad == "stderr" else b"")
    monkeypatch.setattr(lab.subprocess, "run", lambda *a, **kw: response)
    with pytest.raises(lab.ack.CheckFailed):
        owner("DELETE", lab.KEYS + "/" + "a" * 16, 204)


@pytest.mark.parametrize("bad", ["none", "missing", "wrong_ingress", "bypass", "failed", "active", "edge",
                                 "protocol", "readiness", "order", "extra_private", "late_post"])
def test_synchronized_owner_and_gateway_traces_are_required(lab, monkeypatch, bad):
    statuses = [("edge", 200)] + [("edge", code) for code in lab.OWNER[:8]]
    statuses += [("gateway", code) for code in lab.GATEWAY[:6]]
    statuses += [("edge", 204), ("edge", 200), ("gateway", 401), ("gateway", 200)]
    rows = [{"ingress": role, "status": code, "request_id": str(i), "outcome": "terminal_send_returned",
             "route": "/api/engine" if i == 0 else "/api/mcp" if role == "gateway" else "owner"}
            for i, (role, code) in enumerate(statuses)]
    engine = {"reports": {"active": 0, "completed": 19, "failures": 0, "reaped": 0, "limited": 0},
              "by_ingress": {"edge": 11, "gateway": 8}, "traces": rows,
              "cleanup": {"recovery_attempts": 0, "incomplete_launches": 0}}
    edge = {row["request_id"]: {"protocol": "h3", "frontend": {"alpn": "h3"}, "outcome": "ok"}
            for row in rows[1:] if row["ingress"] == "edge"}
    private = [x for code in lab.GATEWAY for x in ("in", code)]
    calls = [("/mark", 18)] * 3
    if bad == "missing":
        rows.pop()
    if bad == "wrong_ingress":
        rows[-2]["ingress"] = "edge"
    if bad == "bypass":
        rows[-2]["status"] = 200
    if bad == "failed":
        engine["reports"]["failures"] = 1
    if bad == "active":
        engine["reports"]["active"] = 1
    if bad == "edge":
        del edge["1"]
    if bad == "protocol":
        edge["1"]["frontend"]["alpn"] = "h2"
    if bad == "readiness":
        rows[0]["route"] = "/api/mcp"
    if bad == "order":
        rows[-2], rows[-4] = rows[-4], rows[-2]
    if bad == "extra_private":
        private.extend(["in", 401])
    if bad == "late_post":
        calls.append(("/mark", 18))
    monkeypatch.setattr(lab.ack.drain.diagnostics, "edge_pairs", lambda *_: edge)
    if bad == "none":
        lab.check_terminal(engine, {"completed": 10}, private, calls)
    else:
        with pytest.raises(lab.ack.CheckFailed):
            lab.check_terminal(engine, {"completed": 10}, private, calls)


@pytest.mark.parametrize("phase", ["preflight", "issue", "refusal", "cleanup"])
def test_failures_emit_only_safe_fields(lab, monkeypatch, phase, caplog):
    def stop(*args):
        report = args[-1]
        report.update(stage=phase, detail="synthetic-private-marker")
        raise lab.CheckFailed("synthetic-private-marker")

    monkeypatch.setattr(lab, "exercise", stop)
    report = lab.measure(Path("unused"), Path("unused"))
    assert report["status"] == ("BLOCKED" if phase == "preflight" else "FAIL")
    assert report["stage"] == phase and report["go_default"] is False and report["release"] == "BLOCKED"
    assert "synthetic-private-marker" not in json.dumps(report) + caplog.text
