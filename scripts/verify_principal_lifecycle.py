"""Opt-in Q-S02 application handoff. In-process ASGI, one disposable loopback child."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from http.cookies import SimpleCookie
import json
import logging
from multiprocessing import current_process
import os
from pathlib import Path
import re
import secrets
import signal
import sys
import tempfile
import time

import httpx

import benchmark_managed_transport as managed
import verify_transport_drain as drain
import verify_transport_switch as switch
from verify_transport_switch import require

APP = managed.APP
HOST = "play.localhost"
ORIGIN = "https://" + HOST
TARGET = APP + "." + HOST
APP_HEADERS = {"Host": TARGET, "Origin": "https://" + TARGET}
FIRST, LAST = bytes(range(256)) * 16, b"fixture end"
PAYLOAD = FIRST + LAST
AFTER = b"owner after revocation"
DENIED = {"detail": "app session not found"}


class Window:
    """Hold the first non-empty ASGI message while its original grant changes."""

    def __init__(self, app, path, principal, action):
        self.app, self.path, self.principal, self.action = app, path, principal, action
        self.held = self.released = False

    async def __call__(self, scope, receive, send):
        require(not self.held and scope["type"] == "http" and scope["method"] == "POST"
                and scope["path"] == self.path)

        async def pull():
            require(not self.held or self.released)
            message = await receive()
            if not self.held:
                session = scope["state"]["session"]
                require(session.subject_id == self.principal and session.role == "player" and session.may_open(APP)
                        and message["type"] == "http.request" and message["body"] == FIRST
                        and message.get("more_body") is True)
                self.held = True
                await self.action()
                self.released = True
            return message

        async def emit(message):
            require(self.released)
            await send(message)

        await self.app(scope, pull, emit)
        require(self.released)


def instrument(root):
    """Count all non-health calls at the child ASGI boundary and persist completed upload effects."""
    path = root/"apps"/APP/"server.py"
    source = path.read_text()
    require(source == managed.FIXTURE.read_text())
    replacements = [
        ('if __name__ == "__main__":', '''async def observed(scope, receive, send):
    if scope["type"] == "http" and (scope["method"], scope["path"]) != ("GET", "/health"):
        with open("../../dispatch", "ab") as f:
            f.write(b"D")
    await app(scope, receive, send)


if __name__ == "__main__":'''),
        ('uvicorn.run(app, host="127.0.0.1"', 'uvicorn.run(observed, host="127.0.0.1"'),
        ('    return {"bytes": size, "sha256": digest.hexdigest()}', '''    with open("../../effects", "ab") as f:
        f.write(digest.digest())
    return {"bytes": size, "sha256": digest.hexdigest()}'''),
    ]
    for before, after in replacements:
        require(source.count(before) == 1)
        source = source.replace(before, after)
    path.write_text(source)
    for name in ("dispatch", "effects"):
        (root/name).touch(mode=0o600, exist_ok=False)
    return switch.digest(path)


def counters(root, committed):
    sizes = []
    for name, expected in (("dispatch", b"D"*len(committed)),
                           ("effects", b"".join(hashlib.sha256(data).digest() for data in committed))):
        path = root/name
        require(not path.is_symlink() and path.is_file() and path.stat().st_size == len(expected))
        data = path.read_bytes()
        require(data == expected)
        sizes.append(len(data))
    return sizes[0], sizes[1] // hashlib.sha256().digest_size


def browser(app, cookie=None):
    # The ASGI listener stays loopback. Host and Origin exercise the exact
    # launcher or app authority. There is no DNS or browser TLS claim.
    headers = {"Host": HOST, "Origin": ORIGIN}
    if cookie:
        headers["Cookie"] = cookie
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://127.0.0.1",
                             trust_env=False, headers=headers, follow_redirects=False)


def checked(response, status=200):
    require(response.status_code == status)
    return response


def sign_in(client, response):
    raw, = checked(response, 303).headers.get_list("set-cookie")
    jar = SimpleCookie(raw)
    cookie, = jar.values()
    require(cookie.key == "app_engine_session" and re.fullmatch("[A-Za-z0-9_-]{43}", cookie.value)
            and cookie["domain"].lstrip(".") == HOST and cookie["path"] == "/"
            and cookie["secure"] and cookie["httponly"])
    # ASGI's loopback server address differs from the synthetic Host.
    client.cookies.clear()
    client.headers["Cookie"] = cookie.key + "=" + cookie.value


async def enroll(owner, player, secret):
    sign_in(owner, await owner.post("/admin/sign-in", data={"secret": secret}))
    suite = managed.ManagedBenchmark(owner, 443, argparse.Namespace())
    approval = await suite.setup_approval()
    admin = suite.admin_headers
    new = checked(await owner.post("/admin/players", headers=admin,
                                  json={"username": "fixture-player", "apps": [APP]}), 201).json()
    who = new["player"]["id"]
    path = new["invite"].removeprefix(ORIGIN)
    require(re.fullmatch("p_[0-9a-f]{12}", who) and new["player"]["apps"] == [APP]
            and new["invite"] == ORIGIN+path and re.fullmatch("/join/[A-Za-z0-9_-]{32}", path))
    password = secrets.token_urlsafe(24)
    sign_in(player, await player.post(path, data={"password": password, "confirm": password}))
    require(player.headers["Cookie"] != owner.headers["Cookie"])
    return who, admin, approval


async def update(owner, admin, who, previous, apps):
    async def confirm(expected):
        row, = checked(await owner.get("/admin/players")).json()["players"]
        require(row["id"] == who and row["disabled"] is False and row["signed_in"] is True
                and row["apps"] == expected)

    await confirm(previous)
    changed = checked(await owner.post("/admin/players/" + who, headers=admin, json={"apps": apps})).json()["player"]
    require(changed["id"] == who and changed["apps"] == apps and changed["disabled"] is False)
    await confirm(apps)


def delivered(response, payload):
    require(checked(response).json() == {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})


async def body():
    yield FIRST
    yield LAST


async def during(app, root, owner, player, path, who, admin, *, revoke):
    previous = (PAYLOAD,) if revoke else ()
    initial = counters(root, previous)

    async def change():
        counters(root, previous)
        await update(owner, admin, who, [APP], [] if revoke else [APP])
        counters(root, previous)

    window = Window(app, path, who, change)
    async with browser(window, player.headers["Cookie"]) as pending:
        response = await pending.post(path, headers=APP_HEADERS, content=body())
    require(window.released)
    if revoke:
        require(checked(response, 404).json() == DENIED)
    else:
        delivered(response, PAYLOAD)
    final = counters(root, (PAYLOAD,))
    return {"first_chunk_bytes": len(FIRST), "owner_update_before_release": True,
            "status": response.status_code, "dispatches": final[0]-initial[0], "effects": final[1]-initial[1]}


async def workflow(app, root, secret, watch, report):
    async with browser(app) as owner, browser(app) as player:
        report["phase"] = "approval"
        who, admin, report["approval"] = await enroll(owner, player, secret)
        report["phase"] = "leases"
        sessions = [checked(await client.post(managed.OPEN, json={})).json() for client in (owner, player)]
        require(all(row["app_id"] == APP and re.fullmatch("[a-f0-9]{32}", row["session_id"])
                    and re.fullmatch("[a-f0-9]{32}", row["launch_id"])
                    for row in sessions) and sessions[0]["session_id"] != sessions[1]["session_id"]
                and sessions[0]["launch_id"] == sessions[1]["launch_id"])
        health = managed.session_path(sessions[0], "health")
        identity = checked(await owner.get(health, headers=APP_HEADERS)).json()
        require(identity["ok"] is True and type(identity["pid"]) is int and identity["pid"] > 1)
        watch.active(identity["pid"])
        own, path = [managed.session_path(session, "upload") for session in sessions]
        report["phase"] = "scope"
        counters(root, ())
        legacy = {"Host": "legacy." + HOST, "Origin": "https://legacy." + HOST}
        require(checked(await owner.get("/apps/legacy/", headers=legacy)).content == switch.STATIC)
        other = await player.post(own, headers=APP_HEADERS, content=PAYLOAD)
        require(checked(other, 404).json() == DENIED)
        counters(root, ())
        wrong = {**APP_HEADERS, "Origin": legacy["Origin"]}
        denied = await player.post(path, headers=wrong, content=PAYLOAD)
        require(checked(denied, 403).json() == {"detail": "app session origin denied"})
        counters(root, ())
        report.update(other_lease=404, other_origin=403, principals=2, app_origins=2)
        for name in ("allowed", "revoked"):
            report["phase"] = name
            report[name] = await during(app, root, owner, player, path, who, admin, revoke=name == "revoked")
        report["phase"] = "after"
        require(checked(await player.post(path, headers=APP_HEADERS, content=PAYLOAD), 404).json() == DENIED)
        require(checked(await player.get("/api/apps")).json() == [])
        counters(root, (PAYLOAD,))
        delivered(await owner.post(own, headers=APP_HEADERS, content=AFTER), AFTER)
        counters(root, (PAYLOAD, AFTER))
        require(checked(await owner.get(health, headers=APP_HEADERS)).json() == identity)
        watch.active(identity["pid"])
        report.update(subsequent_denied=404, owner_after=200, shared_child=True)
        report["phase"] = "restore"
        await update(owner, admin, who, [], [APP])
        restored = await player.get(managed.session_path(sessions[1], "health"), headers=APP_HEADERS)
        require(checked(restored).json() == identity)
        report["restored_same_lease"] = 200
        report["phase"] = "close"
        for client, row in zip((player, owner), reversed(sessions), strict=True):
            checked(await client.delete(f"{managed.API}/sessions/{row['session_id']}"), 204)


async def run(app, root, secret, watch, report):
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(workflow(app, root, secret, watch, report), timeout=25)


def source():
    command = drain.diagnostics.deploy.command
    revision = command("git", "-C", switch.ROOT, "rev-parse", "HEAD")
    require(re.fullmatch("[a-f0-9]{40}", revision)
            and not command("git", "--no-optional-locks", "-C", switch.ROOT, "status", "--porcelain"))
    return {"revision": revision, "uv_lock_sha256": switch.digest(switch.ROOT/"uv.lock"),
            "fixture_sha256": switch.digest(managed.FIXTURE),
            "python": list(sys.version_info[:3]), "platform": sys.platform}


def exercise(report):
    require(sys.platform in ("darwin", "linux") and os.geteuid() != 0 and "engine" not in sys.modules)
    report["source"] = source()
    report["phase"] = "fixture"
    with tempfile.TemporaryDirectory(prefix="principal-lifecycle-") as folder:
        root = Path(folder).resolve()
        secret = secrets.token_urlsafe(32)
        env = managed.engine_environment(root)
        env.update(APP_ENGINE_PROCESS_ISOLATION="legacy", APP_ENGINE_PUBLIC_ORIGIN=ORIGIN,
                   APP_ENGINE_ADMIN_SECRET=secret, PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
        original = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(env)
            switch.seed(root)
            report["observed_fixture_sha256"] = instrument(root)
            with (root/"child.live").open("x+b") as gate:
                watch = switch.ChildWitness(gate, current_process(), report)
                report["phase"] = "startup"
                try:
                    import engine

                    require(Path(engine.__file__).resolve() == switch.ROOT/"engine.py"
                            and engine.APPS_DIR == root/"apps" and engine.STATE_DIR == root/"state")
                    asyncio.run(run(engine.app, root, secret, watch, report))
                finally:
                    with drain.defer_interrupts():
                        watch.join(time.monotonic_ns() + 4*switch.SECOND)
                        require(drain.diagnostics.owned_ledger(root, os.getpid()) is None)
                        report["ledger_empty"] = True
            report["phase"] = "cleanup"
            require(report.get("managed_child_released") is True)
            drain.uvicorn_exit(drain.bounded_log(root/"child.log", [secret]), watch.observed)
            sent, written = counters(root, (PAYLOAD, AFTER))
            report.update(total_dispatches=sent, total_effects=written, orderly_exit=True)
        finally:
            os.environ.clear()
            os.environ.update(original)
    report["phase"] = "postflight"
    require(not root.exists() and source() == report["source"])
    report["removed"] = True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="run the local managed fixture")
    args = parser.parse_args(argv)
    report = {"schema": "app-engine.principal-lifecycle.v1", "test": "Q-S02", "scope": "app_asgi",
              "go_default": False, "release": "BLOCKED", "qualification": "BLOCKED",
              "phase": "opt_in", "status": "BLOCKED"}
    if args.live:
        report["phase"] = "preflight"
        try:
            with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
                exercise(report)
            report.update(status="PASS", phase="complete")
        except (Exception, KeyboardInterrupt, SystemExit):
            if report["phase"] != "preflight":
                report["status"] = "FAIL"
            logging.error("Q-S02 trial stopped during %s", report["phase"])
    print(json.dumps(report, sort_keys=True))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    sys.path.insert(0, str(switch.ROOT))
    os.umask(0o077)
    signal.signal(signal.SIGTERM, managed.terminate_benchmark)
    sys.exit(main())
