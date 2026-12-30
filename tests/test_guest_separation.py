"""Q-S04 fixtures exercise the ordinary APIs offline. No VM, network or systemd here."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import nullcontext
import errno
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import socket
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from app_engine import execution_grants
from app_engine.code_approval import tree_digest
from app_engine.isolation_client import IsolatedProcess
from app_engine.manifest import parse_manifest
from app_engine.routes import create_app_engine_router
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
from security_tests import separation as client

ROOT = Path(__file__).resolve().parents[1]
GUEST = ROOT / "scripts/transport-guest"


def module(name):
    spec = importlib.util.spec_from_file_location(name, GUEST / f"{name}.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_separation_receipt_is_exact_and_distinct_from_permissions():
    vm = module("run")
    meta = {"kernel": "6.18.1", "systemd": 257, "python": "3.15.2", "host": "aarch64", "landlock": 6,
            "cgroup": True, "seccomp": True, "bpf": True, "network_devices": 0, "shares": 0, "locked": True}

    def raw(payload, code=0):
        lines = [*(f"AE_GUEST_STAGE {stage}" for stage in vm.BOOT), "AE_GUEST_META " + json.dumps(meta),
                 "AE_GUEST_STAGE provision", "AE_GUEST_STAGE separation", "AE_V3_RESULT " + json.dumps(payload),
                 f"AE_GUEST_EXIT {code}"]
        return "\n".join(lines).encode()

    assert vm.parse(raw(vm.SEPARATION), "separation")["status"] == "PASS"
    assert vm.parse(raw(vm.SEPARATION), "permissions")["status"] == "BLOCKED"
    assert vm.parse(raw({"status": "FAIL", "phase": "rotated"}, 1), "separation")["status"] == "FAIL"
    for payload in (vm.EXPECTED, {**vm.SEPARATION, "unavailable_starts": 1},
                    {**vm.SEPARATION, "same_app_other_principal_denied": False},
                    {**vm.SEPARATION, "service_denied": False}, {**vm.SEPARATION, "extra": "private"}):
        result = vm.parse(raw(payload), "separation")
        assert result["status"] == "BLOCKED" and "private" not in json.dumps(result)


def test_snapshot_requires_scoped_pid_user_and_real_control_values():
    witness = module("separation")
    unit = "ae-alpha-start-" + "1" * 16 + ".service"
    cg = "/ae.slice/ae-" + sha256(b"alpha").hexdigest()[:32] + ".slice/" + unit
    props = {**witness.PROPERTIES, "ControlGroup": cg}
    proc = {"Uid": "500 500 500 500", "Seccomp": "2", "NoNewPrivs": "1"}
    files = {"memory.max": "134217728", "pids.max": "16", "cpu.max": "25000 100000"}

    def verify(*, systemd=props, status=proc, group=files, path=cg):
        return witness.validate(systemd, unit, "alpha", status, "0::" + path, 100, group)

    assert verify() == 500
    for defect in ({"systemd": {**props, "DynamicUser": "no"}}, {"status": {**proc, "Uid": "0 100 100 100"}},
                   {"group": {**files, "cpu.max": "50000 100000"}}, {"group": {**files, "pids.max": "max"}},
                   {"group": {**files, "memory.max": "max"}}, {"path": cg + ".other"}):
        with pytest.raises(RuntimeError):
            verify(**defect)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    witness = module("separation")
    monkeypatch.setattr(client, "LAB", tmp_path)
    monkeypatch.setattr(witness, "STATE", tmp_path / "state/runtime")
    (tmp_path / "fixture-only").write_bytes(b"synthetic")
    fixtures = ROOT / "tests/fixtures/managed-separation"
    for app in witness.PORTS:
        package = tmp_path / "apps" / app
        package.mkdir(parents=True)
        for src, dst in ((app + ".json", "app.json"), ("server.py", "server.py")):
            (package / dst).write_bytes((fixtures / src).read_bytes())
            (package / dst).chmod(0o644)
        for kind in ("build", "data"):
            (witness.STATE / kind / app).mkdir(parents=True)
    grants = [execution_grants.ExecutionGrant.parse(g) for g in witness.grants()["grants"]]
    monkeypatch.setattr(execution_grants, "operator_grants", lambda: tuple(grants))
    return witness, grants


@pytest.mark.skipif(os.name != "posix", reason="Unix fixture modes")
def test_pinned_grants_only_cover_three_fixed_scopes(prepared):
    witness, grants = prepared
    assert witness.PORTS == client.PORTS and witness.SCOPES == client.SCOPES
    assert set(witness.SCOPES) | {client.REFUSED} == {(a, p) for a in client.PORTS for p in client.USERS}
    for scope, grant in zip(witness.SCOPES, grants, strict=True):
        package = client.LAB / "apps" / scope[0]
        assert witness.scope_dir(*scope).name == grant.scope_digest
        assert tree_digest(package) == grant.package_sha256
        assert parse_manifest(package).manifest.targets[0].execution == grant.execution


class Unit(IsolatedProcess):
    def __init__(self):
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.returncode = None
        self.done = asyncio.Event()

    async def wait(self):
        await self.done.wait()
        return self.returncode

    async def stop(self):
        self.returncode = 0
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.done.set()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="Unix fixture modes")
async def test_actor_uses_real_router_and_rechecks_after_rotation(prepared, monkeypatch):
    witness, _ = prepared
    monkeypatch.setenv("APP_ENGINE_PROCESS_ISOLATION", "enforce")
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "aarch64")
    host = LocalHostAdapter(apps_roots=(client.LAB / "apps",), state_root=client.LAB / "state",
                            subject=client.USERS["oak"], subject_policy=lambda user: user in client.USERS.values())
    runtime = DefaultAppEngineRuntime(host=host, subject=host.subject, runtime_root=witness.STATE)
    monkeypatch.setattr(runtime.lifecycle, "_free_port", lambda: 30001)
    monkeypatch.setattr(runtime.lifecycle, "_health_status", lambda *args: 204)
    calls, stages, started = Counter(), [], {}

    async def start(request):
        if "stopped" in stages:
            raise FileNotFoundError
        env = request["plan"]["env"]
        started[env["APP_PROXY_TOKEN"]] = env
        marker = Path(request["data_dir"]) / "persistent"
        if not marker.exists():
            marker.write_bytes(len(started).to_bytes(16, "big"))
        return Unit()

    class Empty(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b""

    async def local(request):
        env = started[request.headers["X-App-Proxy-Token"]]
        assert request.headers["X-Canary-Digest"] == sha256(env["APP_SECRET_CANARY"].encode()).hexdigest()
        calls[env["APP_ID"]] += 1
        return httpx.Response(204, stream=Empty())

    monkeypatch.setattr(IsolatedProcess, "start", start)
    monkeypatch.setattr(client, "rendezvous", stages.append)
    app = FastAPI()
    app.include_router(create_app_engine_router(runtime, authenticate=client.authenticate))
    directories = {scope: witness.scope_dir(*scope) for scope in witness.SCOPES}
    await runtime.start()
    try:
        async with (httpx.AsyncClient(transport=httpx.MockTransport(local)) as mock,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                      base_url="http://testserver/api/app-engine/") as api):
            monkeypatch.setattr(runtime.gateway, "_client", mock)
            await client.exercise(runtime, host, client.Driver(api), directories, calls)
    finally:
        await runtime.close(2)
    assert len(started) == 4 and stages == ["initial", "rotated", "stopped"]
    assert calls == Counter(alpha=4, beta=2)

@pytest.fixture
def fixture():
    path = ROOT / "tests/fixtures/managed-separation/server.py"
    spec = importlib.util.spec_from_file_location("fixture_service", path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    return fixture


@pytest.mark.parametrize("refusal", [PermissionError(errno.EACCES, "fixture"), ConnectionRefusedError(), None])
def test_service_denial_requires_a_live_control_and_a_policy_error(monkeypatch, refusal, fixture):
    assert fixture.PORTS == client.PORTS
    attempts = []

    def synthetic(address, timeout):
        attempts.append(address)
        if address[1] == fixture.PORTS["beta"] and refusal:
            raise refusal
        return nullcontext(SimpleNamespace(recv=lambda n: b"a"))

    monkeypatch.setattr(socket, "create_connection", synthetic)
    if isinstance(refusal, ConnectionRefusedError):
        with pytest.raises(ConnectionRefusedError):
            fixture.services_ok("alpha", "beta")
    else:
        assert fixture.services_ok("alpha", "beta") is isinstance(refusal, PermissionError)
    assert attempts == [("127.0.0.1", 18841), ("127.0.0.1", 18842)]


def test_ledger_matches_live_and_rotated_pids_even_after_exit(prepared):
    witness, _ = prepared

    def record(scope, pid):
        directory = witness.scope_dir(*scope)
        directory.mkdir(exist_ok=True)
        path = directory / f"start-{pid}"
        path.write_bytes(b"started")
        return (f"unit-{pid}", pid, path.stat().st_uid)

    live = {scope: record(scope, pid) for pid, scope in enumerate(client.SCOPES, 10)}
    first = witness.verify_starts(live)
    rotated = {**live, client.ROTATE: record(client.ROTATE, 20)}
    ledger = witness.verify_starts(rotated, first)
    assert len(ledger) == 4
    denied = witness.scope_dir(*client.REFUSED)
    denied.mkdir()
    (denied / "start-30").write_bytes(b"started")
    assert witness.starts() != ledger
    with pytest.raises(RuntimeError):
        witness.verify_starts(rotated, first)
    # Even a same-count substitution must fail.
    (witness.scope_dir(*client.ROTATE) / "start-10").unlink()
    assert len(witness.starts()) == 4
    with pytest.raises(RuntimeError):
        witness.verify_starts(rotated, first)


def test_ledger_requires_original_marker_and_expected_owner(prepared):
    witness, _ = prepared
    scope = client.ROTATE
    directory = witness.scope_dir(*scope)
    directory.mkdir()
    record = directory / "start-10"
    record.write_bytes(b"started")
    uid = record.stat().st_uid
    live = {scope: ("unit", 10, uid)}
    first = witness.verify_starts(live)
    with pytest.raises(RuntimeError):
        witness.verify_starts({scope: ("unit", 10, uid + 1)})
    replacement = directory / "replacement"
    replacement.write_bytes(b"started")
    replacement.replace(record)
    with pytest.raises(RuntimeError):
        witness.verify_starts(live, first)


def test_final_absence_includes_stopping_units_and_has_a_deadline(monkeypatch):
    witness = module("separation")
    now = [0.0]
    pending = [["ae-alpha-start-1.service"], ["app-engine-runner@1.service"], []]
    monkeypatch.setattr(witness, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay)))

    def units(*filters, timeout):
        assert filters == ("--all", *witness.APP_UNITS, "app-engine-runner@*.service")
        assert 0 < timeout <= 5
        return pending.pop(0) if pending else ["ae-beta-start-2.service"]

    monkeypatch.setattr(witness, "units", units)
    witness.wait_for_units()
    assert not pending and now[0] == pytest.approx(0.2)
    with pytest.raises(RuntimeError):
        witness.wait_for_units()
    assert now[0] == pytest.approx(5.2)


@pytest.mark.parametrize("principal", ["oak", "elm"])
def test_same_app_counterpart_is_a_positive_control_and_must_be_hidden(
        prepared, fixture, monkeypatch, tmp_path, principal):
    monkeypatch.setattr(fixture, "LAB", tmp_path)
    assert fixture.state_hidden()
    # Model a visible counterpart. Both same-app canaries independently fail the check.
    exposed = tmp_path / "state/app-state" / sha256(principal.encode()).hexdigest() / "alpha.json"
    exposed.parent.mkdir(parents=True)
    exposed.write_bytes(b"synthetic")
    assert not fixture.state_hidden()
    stores = {}
    for app, user in client.SCOPES:
        path = tmp_path / "state/app-state" / sha256(user.encode()).hexdigest() / f"{app}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"expected")
        stores[app, user] = (None, b"expected")
    exposed.unlink()
    with pytest.raises(FileNotFoundError):
        client.controls({}, stores)
