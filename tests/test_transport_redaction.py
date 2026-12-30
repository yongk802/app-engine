"""Offline checks of the S09 disposable verifier. No listeners or live processes."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_redaction

    return verify_transport_redaction


PRIVATE = "scope-" + "a" * 24
TAG = "e" * 32
TLS = {"version": "TLS1.3", "alpn": "http/1.1", "cipher": "TLS_AES_128_GCM_SHA256",
       "group": "X25519MLKEM768", "resumed": False}


def observations(role):
    exchanges = [(role, "/api/mcp", 200)] * 3 + [(role, "/api/mcp", 401)]
    if role == "gateway":
        exchanges = [("edge", "/api/mcp", 401), *exchanges, ("gateway", "/api/mcp", 200),
                     ("gateway", "/api/mcp", 401)]
    elif role == "edge":
        exchanges += [("edge", "/api/mcp", 401)] * 2
    if role in ("edge", "gateway"):
        exchanges.insert(0, ("edge", "/api/engine", 200))
    traces = [{"ingress": ingress, "route": route, "status": status, "request_id": f"{number:032x}",
               "outcome": "terminal_send_returned", "raised": False}
              for number, (ingress, route, status) in enumerate(exchanges, 1)]
    writes = [t for t in traces if t["ingress"] == role and t["route"] == "/api/mcp"][:3]
    engine = {"schema": "app-engine.diagnostics.v1", "phase": "stopped", "traces": traces,
              "by_ingress": {kind: sum(row["ingress"] == kind for row in traces) for kind, _, _ in exchanges},
              "reports": {"active": 0, "failures": 0, "completed": len(traces)},
              "executions": [{"event": "write_" + event, "request_id": row["request_id"], "execution": TAG}
                             for event, row in zip(("prepared", "committed", "reused"), writes, strict=True)]}
    if role not in ("edge", "gateway"):
        return engine, None
    protocols = ["http/1.1", "h2", "h3"] * 2 if role == "edge" else ["h3"]
    rows = [{"connection_id": i, "stream_ordinal": 1, "request_id": traces[i]["request_id"],
             "protocol": protocol, "frontend": {**TLS, "alpn": protocol}, "backhaul": TLS.copy(),
             "duration_us": i, "outcome": "ok" if traces[i]["status"] == 200 else "rejected"}
            for i, protocol in enumerate(protocols, 1)]
    return engine, {"schema": "app-engine.edge.diagnostics.v1", "completed": len(rows), "traces": rows,
                    "pressure": {name: {"active": 0} for name in ("connections", "exchanges")}}


def log_bytes(audit, role):
    engine, edge = observations(role)
    data = b"".join(audit.diag.ENGINE_PREFIX + json.dumps({**engine, "phase": phase}).encode() + b"\n"
                    for phase in ("runtime_ready", "draining", "stopped"))
    if edge:
        data += audit.diag.EDGE_PREFIX + json.dumps(edge).encode() + b"\napp-engine edge resources {}\n"
    return data


def gateway(root):
    from app_engine.public_origin import Audit

    origin = "https://play.deployment.test:18771"
    Audit(root / "state").record("engine.start", origin=origin, layout="subdomain")
    return SimpleNamespace(root=root, token="one-time-token",
                           env={"APP_ENGINE_ADMIN_SECRET": "admin-key", "APP_ENGINE_MCP_PROXY_SECRET": "hop-key",
                                "APP_ENGINE_PUBLIC_ORIGIN": origin})


def test_embedded_reports_are_subsets_of_counted_logs(audit, tmp_path):
    subset = log_bytes(audit, "gateway")
    (tmp_path / "engine.log").write_bytes(b"server start\n" + subset)
    (tmp_path / "nginx.log").write_bytes(b"")
    scan = audit.scan(tmp_path, "gateway", [PRIVATE], gateway(tmp_path))
    size = (tmp_path / "state/audit.log").stat().st_size
    assert scan["files"] == {"engine": len(subset) + 13, "nginx": 0, "audit": size}
    assert {name: value["records"] for name, value in scan["embedded"].items()} == {
        "runtime": 3, "edge": 1, "resources": 1}
    assert sum(row["bytes"] for row in scan["embedded"].values()) == len(subset)
    assert scan["canaries"] == 1
    assert PRIVATE not in json.dumps(scan)


@pytest.mark.parametrize("bad", ["missing", "empty", "truncated", "duplicate", "unexpected", "origin", "layout",
                                 "timestamp", "fields", "copy", "symlink", "readable"])
def test_public_startup_audit_must_be_complete_private_and_expected(audit, tmp_path, bad):
    if os.name != "posix" and bad in {"symlink", "readable"}:
        pytest.skip("POSIX lab permission checks")
    (tmp_path / "engine.log").write_bytes(log_bytes(audit, "gateway"))
    (tmp_path / "nginx.log").write_bytes(b"")
    lab = gateway(tmp_path)
    path = tmp_path / "state/audit.log"
    data = path.read_bytes()
    if bad == "missing":
        path.unlink()
    elif bad == "empty":
        path.write_bytes(b"")
    elif bad == "truncated":
        path.write_bytes(data.rstrip())
    elif bad == "duplicate":
        path.write_bytes(data + data)
    elif bad == "copy":
        (tmp_path / "extra.jsonl").write_bytes(data)
    elif bad == "symlink":
        path.rename(path.with_suffix(".txt"))
        path.symlink_to(path.with_suffix(".txt"))
    elif bad == "readable":
        path.chmod(0o644)
    else:
        record = json.loads(data)
        field = {"unexpected": "event", "timestamp": "at"}.get(bad, bad)
        record[field] = "unexpected"
        path.write_bytes(json.dumps(record).encode() + b"\n")
    with pytest.raises(audit.CheckFailed):
        audit.scan(tmp_path, "gateway", [PRIVATE], lab)


@pytest.mark.parametrize("marker", [PRIVATE.encode(), b"sco\\u0070e-" + b"a" * 24, b"lab-invalid-bearer"])
def test_gateway_audit_rejects_canaries_even_if_json_escaped(audit, tmp_path, marker):
    (tmp_path / "engine.log").write_bytes(log_bytes(audit, "gateway"))
    (tmp_path / "nginx.log").write_bytes(b"")
    lab = gateway(tmp_path)
    path = tmp_path / "state/audit.log"
    path.write_bytes(path.read_bytes().replace(b"engine.start", marker))
    with pytest.raises(audit.Unsafe) as exc:
        audit.scan(tmp_path, "gateway", [PRIVATE], lab)
    assert PRIVATE not in str(exc.value)


@pytest.mark.parametrize("file,marker", [("engine.log", PRIVATE), ("nginx.log", PRIVATE),
                                         ("nginx.log", "lab-invalid-bearer"), ("engine.log", "Bearer "),
                                         ("engine.log", "TRAFFIC_SECRET"), ("engine.log", "PRIVATE KEY-----")])
def test_only_complete_scanned_logs_are_eligible(audit, tmp_path, file, marker):
    (tmp_path / "engine.log").write_bytes(log_bytes(audit, "gateway"))
    (tmp_path / "nginx.log").write_bytes(b"")
    with (tmp_path / file).open("ab") as out:
        out.write(marker.encode())
    with pytest.raises(audit.Unsafe) as exc:
        audit.scan(tmp_path, "gateway", [PRIVATE], gateway(tmp_path))
    assert marker not in str(exc.value)


@pytest.mark.parametrize("bad", ["unknown", "too-big", "missing-record", "extra-record", "leaking-record"])
def test_coverage_is_fail_closed(audit, tmp_path, bad):
    data = log_bytes(audit, "direct")
    if bad == "unknown":
        (tmp_path / "unexpected.log").write_bytes(b"")
    elif bad == "too-big":
        data += b"-" * (262144 - len(data))
    elif bad == "missing-record":
        data = data.split(b"\n", 1)[1]
    elif bad == "extra-record":
        data += data.splitlines(keepends=True)[0]
    else:
        data = data.replace(b"stopped", PRIVATE.encode())
    (tmp_path / "fixture.log").write_bytes(data)
    with pytest.raises((audit.Unsafe, audit.CheckFailed)):
        audit.scan(tmp_path, "direct", [PRIVATE])


@pytest.mark.parametrize("role,n_ok,n_denied,n_edge", [
    ("direct", 3, 1, 0), ("asgi", 3, 1, 0), ("edge", 3, 3, 6), ("gateway", 4, 3, 1)])
def test_correlate_success_and_rejections_but_export_no_ids(audit, role, n_ok, n_denied, n_edge):
    engine, edge = observations(role)
    hidden = []
    result = audit.correlate(role, engine, edge, hidden)
    assert (result["mcp_200"], result["mcp_401"], result["joined_edge"]) == (n_ok, n_denied, n_edge)
    assert result["write_events"] == 3
    assert TAG in hidden and all(t["request_id"] in hidden for t in engine["traces"])
    assert all(identifier not in json.dumps(result) for identifier in hidden)
    if n_edge:
        assert {row["frontend"]["alpn"] for row in result["edge_tls"]} == (
            {"h3"} if role == "gateway" else {"http/1.1", "h2", "h3"})


@pytest.mark.parametrize("bad", ["failure-id", "outcome", "protocol", "group", "resumed", "extra-tls",
                                 "extra", "link", "role", "raw-tag", "overwritten", "missing", "duplicate"])
def test_require_each_correlated_exchange_and_strict_bounded_metadata(audit, bad):
    engine, edge = observations("edge")
    tail = edge["traces"][-1]
    if bad == "failure-id":
        tail["request_id"] = "f" * 32
    if bad == "outcome":
        tail["outcome"] = "ok"
    if bad == "protocol":
        tail["protocol"] = tail["frontend"]["alpn"] = "h2"
    if bad == "group":
        tail["backhaul"]["group"] = "unknown"
    if bad == "resumed":
        tail["frontend"]["resumed"] = True
    if bad == "extra-tls":
        tail["frontend"]["raw"] = PRIVATE
    if bad == "extra":
        engine["executions"].append(engine["executions"][0])
    if bad == "link":
        engine["executions"][1]["request_id"] = tail["request_id"]
    if bad == "role":
        engine["traces"][-1]["ingress"] = "gateway"
    if bad == "raw-tag":
        for row in engine["executions"]:
            row["execution"] = PRIVATE
    if bad == "overwritten":
        engine["reports"]["completed"] = 33
    if bad == "missing":
        engine["traces"].pop()
    if bad == "duplicate":
        engine["traces"][0]["request_id"] = tail["request_id"]
    with pytest.raises(audit.CheckFailed):
        audit.correlate("edge", engine, edge, [])


def test_exact_export_size_and_repeat_scan(audit):
    for size in (0, 995, 9960):
        output = audit.encode({"status": "PASS", "padding": "-" * size}, [PRIVATE, TAG])
        assert output.endswith(b"\n")
        assert json.loads(output)["export"] == {"artifacts": 1, "bytes": len(output)}
    with pytest.raises(audit.Unsafe):
        audit.encode({"leak": TAG}, [PRIVATE, TAG])


@pytest.mark.parametrize("problem", ["failure-text", "leak"])
def test_failed_check_exports_only_scanned_fixed_fields(audit, monkeypatch, problem):
    def exercise(options, hidden, stage):
        hidden.append(PRIVATE)
        if problem == "failure-text":
            raise RuntimeError(PRIVATE)
        return {"status": "PASS", "accidental": PRIVATE}

    monkeypatch.setattr(audit, "exercise", exercise)
    output = audit.run(None)
    record = json.loads(output)
    assert record["status"] == ("BLOCKED" if problem == "failure-text" else "FAIL")
    assert record["export"]["bytes"] == len(output)
    assert PRIVATE.encode() not in output and "accidental" not in record


def test_canary_scan_decodes_escaped_json(audit, tmp_path):
    escaped = b"sco\\u0070e-" + b"a" * 24
    data = log_bytes(audit, "direct").replace(b"stopped", escaped)
    assert PRIVATE.encode() not in data
    (tmp_path / "fixture.log").write_bytes(data)
    with pytest.raises(audit.Unsafe):
        audit.scan(tmp_path, "direct", [PRIVATE])


def test_do_not_accept_unknown_correlation_fields(audit):
    engine, edge = observations("edge")
    engine["traces"][-1]["headers"] = "unexpected"
    with pytest.raises(audit.CheckFailed):
        audit.correlate("edge", engine, edge, [])


def test_all_profiles_count_once_without_raw_receipts(audit, monkeypatch, tmp_path):
    files = {}

    def fixture(root, role, options, hidden):
        root.mkdir()
        files[role] = log_bytes(audit, role)
        hidden.append(PRIVATE)
        path = root / ("engine.log" if role == "gateway" else "fixture.log")
        path.write_bytes(files[role])
        if role == "gateway":
            (root / "nginx.log").write_bytes(b"empty\n")
            lab = gateway(root)
            files["audit"] = (root / "state/audit.log").read_bytes()
            return lab, (1, 2, 3, 4), []
        return None, (1, 2) if role == "edge" else (1,), []

    monkeypatch.setattr(audit, "inputs", lambda _: {"source": "abc"})
    monkeypatch.setattr(audit, "local", fixture)
    monkeypatch.setattr(audit, "dedicated", lambda root, options, hidden: fixture(root, "gateway", options, hidden))
    monkeypatch.setattr(audit.ack.drain, "probe_listeners", lambda ports, udp: (["refused"] * len(ports), "rebound"))
    monkeypatch.setattr(audit.tempfile, "tempdir", str(tmp_path))
    output = audit.run(None)
    result = json.loads(output)
    assert result["status"] == "PASS" and result["release"] == "BLOCKED"
    assert set(result["profiles"]) == {"direct", "asgi", "edge", "gateway"}
    assert result["log_files"] == 6 and result["log_bytes"] == 6 + sum(map(len, files.values()))
    assert all(tag.encode() not in output for tag in (TAG, PRIVATE, f"{1:032x}"))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("versions", [["1.1"], ["1.1", "2", "3"]])
def test_synthetic_markers_reach_all_wires_and_rejected_requests(audit, tmp_path, monkeypatch, versions):
    hidden = []
    scope, key = audit.seed(tmp_path, hidden)
    handle = "b" * 32
    allowed, rejected = [], []

    def invoke(wire, bearer, tool, args, nonce):
        assert bearer == key and args["app_id"] == scope
        allowed.append(wire)
        if tool == audit.diag.READ:
            return {"execution_id": handle, "revision": "initial"}
        assert tool == audit.diag.WRITE and args["execution_id"] == handle
        assert args["state"]["name"] in hidden
        path = tmp_path / "state/saves/owner" / (scope + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(args["state"]))
        return {"saved": True, "outcome": "committed"}

    def reject(wire, bearer, request, version, expected):
        assert bearer != key and bearer in hidden and expected == 401
        args = request["params"]["arguments"]
        assert args["app_id"] == scope and args["state"]["name"] in hidden
        rejected.append(wire)

    monkeypatch.setattr(audit.diag, "invoke", invoke)
    monkeypatch.setattr(audit, "exchange_rpc", reject)
    audit.requests(tmp_path, versions, scope, key, hidden)
    assert {key, scope, handle} <= set(hidden)
    assert allowed == (versions * 3)[:3] and rejected == versions


def test_gateway_listing_exports_only_verified_parameters(audit, monkeypatch):
    def listing(lab, expected, token):
        assert expected == (200 if token == "allowed" else 401)
        return {"tls": "TLSv1.3", "cipher": TLS["cipher"], "group": "X25519", "alpn": "http/1.1",
                "authentication": "rsa_pss_rsae_sha256", "machine_accepted": True,
                "client_cert_presented": True, "peer": PRIVATE}

    monkeypatch.setattr(audit.private, "listing", listing)
    result = audit.machine_tls(None, "allowed", "denied")
    assert [row["status"] for row in result] == [200, 401]
    assert PRIVATE not in json.dumps(result)
    monkeypatch.setattr(audit.private, "listing", lambda *a, **k: {**listing(*a, **k), "group": PRIVATE})
    with pytest.raises(audit.CheckFailed):
        audit.machine_tls(None, "allowed", "denied")
