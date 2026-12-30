"""Offline dispatcher probe for a fresh, explicitly marked disposable Linux guest."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
import os
from pathlib import Path
import stat
import sys

from fastapi import FastAPI
import httpx

from app_engine.code_approval import tree_digest
from app_engine.contracts import LaunchId, StopReason
from app_engine.routes import create_app_engine_router
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter

LAB = Path("/var/lib/app-engine-v3-audit")
FIXTURE_DIGEST = "64d1e3971b4569c2f8d2986af7316965801b15b08b8e05a8433ccbd3a0d1c8c5"


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


async def _denied(client: httpx.AsyncClient) -> None:
    result = await client.post("apps/demo/open", json={})
    _check(result.status_code == 400 and result.json()["detail"]["code"] == "execution_denied",
           "expected grant refusal")


async def exercise(runtime: DefaultAppEngineRuntime,
                   revoke: Callable[[], Awaitable[None]] | None) -> None:
    """Use the ordinary router with a synthetic local principal and no engine HTTP listener."""
    app = FastAPI()
    app.include_router(create_app_engine_router(runtime, authenticate=lambda: runtime.subject))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://testserver/api/app-engine/") as client:
        if revoke is None:
            await _denied(client)
            _check(not runtime.lifecycle.active_launch_ids(), "refusal left a running launch")
            return
        preview = await client.post("apps/demo/preview", json={})
        _check(preview.status_code == 200 and preview.json()["approval_required"],
               "expected a separate code approval")
        fingerprint = preview.json()["fingerprint"]
        blocked = await client.post("apps/demo/open", json={})
        _check(blocked.status_code == 409 and blocked.json()["detail"]["code"] == "approval_required"
               and blocked.json()["detail"]["fingerprint"] == fingerprint
               and not runtime.lifecycle.active_launch_ids(), "unapproved open was not refused")
        approved = await client.post(f"plans/{fingerprint}/approve")
        _check(approved.status_code == 204, "could not approve the fixture")
        opened = await client.post("apps/demo/open", json={})
        _check(opened.status_code == 200, "managed service did not become ready")
        session = f"sessions/{opened.json()['session_id']}"
        launch = LaunchId(opened.json()["launch_id"])
        try:
            served = await client.get(f"{session}/proxy/")
            _check(served.status_code == 200 and served.content == b"managed demo\n",
                   "gateway did not reach the fixture")
            await revoke()
            await _denied(client)
            prior = await client.get(f"{session}/proxy/")
            _check(prior.status_code == 200 and prior.content == b"managed demo\n",
                   "existing session policy changed, review the revocation contract")
        finally:
            closed = await client.delete(session)
            stopped = await runtime.lifecycle.stop(launch, StopReason.USER)
            _check(closed.status_code == 204 and stopped.stopped, "explicit stop did not finish")
        _check(not runtime.lifecycle.active_launch_ids(), "execution slot still occupied")


async def _wait_for_revocation() -> None:
    print("READY", flush=True)
    policy = Path("/etc/app-engine-grants.json")
    for _ in range(450):
        if not await asyncio.to_thread(policy.exists):
            return
        await asyncio.sleep(0.2)
    raise RuntimeError("the guest operator did not withdraw the fixture grant")


async def _run(granted: bool) -> None:
    host = LocalHostAdapter(apps_roots=(LAB / "apps",), state_root=LAB / "state")
    runtime = DefaultAppEngineRuntime(host=host, subject=host.subject, runtime_root=LAB / "state/runtime")
    await runtime.start()
    try:
        await exercise(runtime, _wait_for_revocation if granted else None)
    finally:
        report = await runtime.close(5)
        _check(not report.incomplete_launch_ids, "shutdown incomplete")
    print("PASS approved, proxied, new open refused, prior session live until stop"
          if granted else "PASS refused without a grant")


def _check_guest(boot: str, interfaces: set[str], marker: os.stat_result) -> None:
    selected = [arg for arg in boot.split() if arg.startswith(("rdinit=", "ae_disposable="))]
    _check(sorted(selected) == ["ae_disposable=permissions", "rdinit=/lab-init"]
           and interfaces == {"lo"}
           and stat.S_ISREG(marker.st_mode) and stat.S_IMODE(marker.st_mode) == 0o600
           and marker.st_uid == marker.st_gid == marker.st_size == 0 and marker.st_nlink == 1,
           "requires a marked disposable guest with loopback only")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["denied", "granted"])
    args = parser.parse_args()
    marker = Path("/run/app-engine-v3-disposable")
    _check(sys.platform == "linux" and os.geteuid() != 0 and marker.is_file()
           and os.environ.get("APP_ENGINE_PROCESS_ISOLATION") == "enforce",
           "requires an unprivileged account in a marked disposable Linux guest")
    import pwd
    _check(os.geteuid() == pwd.getpwnam("appengine").pw_uid, "requires the appengine user")
    _check_guest(Path("/proc/cmdline").read_text(), {p.name for p in Path("/sys/class/net").iterdir()},
                 marker.lstat())
    _check(tree_digest(LAB / "apps/demo") == FIXTURE_DIGEST, "unexpected fixture package")
    asyncio.run(_run(args.phase == "granted"))


if __name__ == "__main__":
    main()
