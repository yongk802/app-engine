"""Unprivileged Q-S04 client. Only synthetic, guest-local data leaves the router."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from contextvars import ContextVar
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
import sys

from fastapi import FastAPI
import httpx

from app_engine.code_approval import tree_digest
from app_engine.contracts import AppId, HostSubject
from app_engine.execution_grants import operator_grants
from app_engine.routes import create_app_engine_router
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

LAB = Path("/var/lib/app-engine-v3-audit")
PORTS = {"alpha": 18841, "beta": 18842}
USERS = {name: HostSubject(name, "admin") for name in ("oak", "elm")}
ROTATE = ("alpha", "oak")
SCOPES = (ROTATE, ("alpha", "elm"), ("beta", "oak"))
REFUSED = ("beta", "elm")
CURRENT = ContextVar("synthetic_principal")


def require(value):
    if not value:
        raise RuntimeError("separation check failed")


def check_inputs():
    import pwd

    require(sys.platform == "linux" and os.geteuid() == pwd.getpwnam("appengine").pw_uid != 0)
    require(os.environ.get("APP_ENGINE_PROCESS_ISOLATION") == "enforce")
    boot = Path("/proc/cmdline").read_text().split()
    require(sorted(s for s in boot if s.startswith(("rdinit=", "ae_disposable="))) ==
            ["ae_disposable=separation", "rdinit=/lab-init"])
    require({i.name for i in Path("/sys/class/net").iterdir()} == {"lo"})
    marker = Path("/run/app-engine-v3-disposable").lstat()
    require(stat.S_ISREG(marker.st_mode) and stat.S_IMODE(marker.st_mode) == 0o600
            and marker.st_uid == marker.st_gid == marker.st_size == 0 and marker.st_nlink == 1)
    grants = operator_grants()
    require(len(grants) == len(SCOPES))
    dirs = {}
    for app, user in SCOPES:
        grant, = [g for g in grants if g.app_id == app and g.subject_sha256 == sha256(user.encode()).hexdigest()]
        require(grant.package_sha256 == tree_digest(LAB / "apps" / app)
                and grant.execution.loopback_tcp == (PORTS[app],) and grant.execution.secrets == ("CANARY",))
        dirs[app, user] = LAB / "state/runtime/data" / app / grant.scope_digest
    require(len(set(dirs.values())) == len(SCOPES))
    return dirs


def rendezvous(stage):
    print(stage, flush=True)
    require(sys.stdin.readline() == "continue\n")


async def authenticate():
    return CURRENT.get()


class Driver:
    def __init__(self, client):
        self.client = client
        self.tokens = {}
        self.sessions = {}

    async def request(self, principal, method, path, **kwargs):
        token = CURRENT.set(USERS[principal])
        try:
            return await self.client.request(method, path, **kwargs)
        finally:
            CURRENT.reset(token)

    async def configure(self, scope):
        app, principal = scope
        path = f"apps/{app}/configuration"
        value = secrets.token_hex(24)
        require(value not in self.tokens.values())
        fields = [{"key": "CANARY", "value": value, "secret": True}]
        put = await self.request(principal, "PUT", path, json={"values": fields})
        form = await self.request(principal, "GET", path)
        require(put.status_code == form.status_code == 200 and value not in put.text + form.text)
        require(form.json()["values"] == [{"key": "CANARY", "value": "", "secret": True, "configured": True}])
        self.tokens[scope] = value

    async def denied(self):
        app, principal = REFUSED
        response = await self.request(principal, "POST", f"apps/{app}/open", json={})
        require(response.status_code == 400 and response.json()["detail"]["code"] == "execution_denied")

    async def open(self, scope, *, unavailable=False):
        app, principal = scope
        path = f"apps/{app}/open"
        refused = await self.request(principal, "POST", path, json={})
        require(refused.status_code == 409 and refused.json()["detail"]["code"] == "approval_required")
        approve = "plans/" + refused.json()["detail"]["fingerprint"] + "/approve"
        other = "elm" if principal == "oak" else "oak"
        require((await self.request(other, "POST", approve)).status_code == 404)
        require((await self.request(principal, "POST", approve)).status_code == 204)
        response = await self.request(principal, "POST", path, json={})
        if unavailable:
            require(response.status_code == 400 and response.json()["detail"]["code"] == "isolated_runner_unavailable")
            return
        require(response.status_code == 200)
        result = response.json()
        self.sessions[scope] = ("sessions/" + result["session_id"], "launches/" + result["launch_id"])
        session, launch = self.sessions[scope]
        require((await self.request(other, "GET", session + "/proxy/check")).status_code == 404)
        require((await self.request(other, "GET", launch)).status_code == 404)

    async def check(self, calls):
        await self.denied()
        for scope in SCOPES:
            app, principal = scope
            before = calls.copy()
            session, _ = self.sessions[scope]
            proof = sha256(self.tokens[scope].encode()).hexdigest()
            reply = await self.request(principal, "GET", session + "/proxy/check", headers={"X-Canary-Digest": proof})
            require(reply.status_code == 204 and calls == before + Counter({app: 1}))

    async def rotate(self):
        session, old = self.sessions[ROTATE]
        await self.configure(ROTATE)
        prior = await self.request(ROTATE[1], "GET", session + "/proxy/check")
        require(prior.status_code == 409 and prior.json()["detail"]["code"] == "stale_app_session")
        await self.open(ROTATE)
        require(self.sessions[ROTATE][1] != old)

    async def stop(self):
        for (_, principal), (session, launch) in self.sessions.items():
            require((await self.request(principal, "DELETE", session)).status_code == 204)
            stopped = await self.request(principal, "POST", launch + "/stop")
            require(stopped.status_code == 200 and stopped.json()["stopped"] is True)


def controls(dirs, stores):
    for app, principal in SCOPES:
        owner = sha256(principal.encode()).hexdigest()
        path = LAB / "state/app-state" / owner / f"{app}.json"
        require(path.read_bytes() == stores[app, principal][1])
    outside = LAB / "fixture-only"
    require(outside.read_bytes() == b"synthetic")
    markers = {}
    for scope, directory in dirs.items():
        link = directory / "outside-link"
        if not link.is_symlink():
            link.symlink_to(outside)
        require(link.read_bytes() == b"synthetic")
        markers[scope] = (directory / "persistent").read_bytes()
    require(len(set(markers.values())) == 3 and all(len(marker) == 16 for marker in markers.values()))
    return markers


async def exercise(runtime, host, driver, dirs, calls):
    stores = {}
    for scope in SCOPES:
        app, principal = scope
        store = await host.resolve_app_state(USERS[principal], AppId(app))
        marker = json.dumps({"canary": secrets.token_hex(16)}).encode()
        await store.save(marker)
        stores[scope] = (store, marker)
        await driver.configure(scope)
        await driver.open(scope)
    require(len(runtime.lifecycle.active_launch_ids()) == 3)
    print("launched", flush=True)
    markers = await asyncio.to_thread(controls, dirs, stores)
    await driver.check(calls)
    await asyncio.to_thread(rendezvous, "initial")
    await driver.rotate()
    require(await asyncio.to_thread(controls, dirs, stores) == markers)
    await driver.check(calls)
    for store, marker in stores.values():
        require(await store.load() == marker)
    require(calls == Counter(alpha=4, beta=2))
    await asyncio.to_thread(rendezvous, "rotated")
    await driver.stop()
    require(not runtime.lifecycle.active_launch_ids())
    await asyncio.to_thread(rendezvous, "stopped")
    await driver.open(ROTATE, unavailable=True)
    require(not runtime.lifecycle.active_launch_ids() and calls == Counter(alpha=4, beta=2))


async def run(dirs):
    host = LocalHostAdapter(apps_roots=(LAB / "apps",), state_root=LAB / "state",
                            subject=USERS["oak"], subject_policy=lambda user: user in USERS.values())
    runtime = DefaultAppEngineRuntime(host=host, subject=host.subject, runtime_root=LAB / "state/runtime")
    app = FastAPI()
    app.include_router(create_app_engine_router(runtime, authenticate=authenticate))
    calls = Counter()
    async with AsyncExitStack() as stack:
        for name, port in PORTS.items():
            def respond(_reader, writer, role=name):
                calls[role] += 1
                writer.write(role[:1].encode())
                writer.close()

            await stack.enter_async_context(await asyncio.start_server(respond, "127.0.0.1", port))
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver/api/app-engine/", trust_env=False))
        await runtime.start()
        try:
            await exercise(runtime, host, Driver(client), dirs, calls)
        finally:
            require(not (await runtime.close(5)).incomplete_launch_ids)


if __name__ == "__main__":
    asyncio.run(run(check_inputs()))
    print("refused", flush=True)
