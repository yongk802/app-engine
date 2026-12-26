"""Synthetic managed launch admission proof for the isolated HTTP/3 lab."""

import asyncio
import json
import shlex
import sys
import time

import benchmark_managed_transport as managed

APPS = ("resource-execution", "resource-unrelated")
APP_SOURCE = """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, message, *args):
        pass

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Health).serve_forever()
"""


def provision(root):
    for app_id in APPS:
        path = root / "apps" / app_id
        path.mkdir()
        (path / "health.py").write_text(APP_SOURCE)
        (path / "start.sh").write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} health.py\n"
        )
        (path / "app.json").write_text(
            json.dumps(
                {
                    "manifest_version": 2,
                    "id": app_id,
                    "label": app_id,
                    "icon": "L",
                    "default_target": "web",
                    "targets": {
                        "web": {
                            "kind": "web",
                            "runtime": {
                                "driver": "process",
                                "scope": "per_instance",
                                "start": {
                                    "argv": ["/bin/sh", "start.sh"],
                                    "inputs": ["start.sh", "health.py"],
                                },
                                "health": {
                                    "path": "/health",
                                    "timeout_seconds": 8,
                                    "interval_seconds": 0.05,
                                },
                                "idle_timeout_seconds": 0.25,
                            },
                        }
                    },
                }
            )
        )


async def verify(harness, proof):
    owner = harness.client
    target, other = APPS
    leases = {}

    async def launch(app, instance):
        endpoint = f"{managed.API}/apps/{app}/open"
        payload = {"instance_id": f"test-{instance:02d}"}
        response = await owner.post(
            endpoint, json=payload, headers=harness.admin_headers
        )
        if response.status_code == 409:
            detail = response.json()["detail"]
            managed.require(
                detail["code"] == "approval_required", "unexpected execution conflict"
            )
            approved = await owner.post(
                f"{managed.API}/plans/{detail['fingerprint']}/approve",
                headers=harness.admin_headers,
            )
            managed.checked(approved, 204, "approve synthetic launch")
            response = await owner.post(
                endpoint, json=payload, headers=harness.admin_headers
            )
        if response.status_code == 200:
            session = response.json()
            leases[session["session_id"]] = session
        return response

    async def release(session):
        session_id = session["session_id"]
        response = await owner.delete(f"{managed.API}/sessions/{session_id}")
        managed.checked(response, 204, "release synthetic execution lease")
        leases.pop(session_id)

    async def wait_stopped(session):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = await owner.get(
                f"{managed.API}/launches/{session['launch_id']}",
                headers=harness.admin_headers,
            )
            if (
                managed.checked(
                    response, 200, "observe synthetic execution shutdown"
                ).json()["state"]
                == "stopped"
            ):
                return
            await asyncio.sleep(0.05)
        raise managed.BenchmarkError("synthetic execution did not reclaim its launch")

    baseline = await harness.active_launches()
    try:
        for index in range(15):
            managed.checked(
                await launch(target, index), 200, "open synthetic execution"
            )
        contenders = await managed.finish_cohort(launch(target, 15), launch(target, 16))
        statuses = sorted(response.status_code for response in contenders)
        proof["last_slot_contender_statuses"] = statuses
        proof["distinct_executions_held"] = len(
            {lease["launch_id"] for lease in leases.values()}
        )
        managed.require(
            statuses == [200, 503], f"last-slot contenders returned {statuses}"
        )
        refused = next(
            response for response in contenders if response.status_code == 503
        )
        refusal_code = refused.json()["detail"]["code"]
        held = {lease["launch_id"] for lease in leases.values()}
        managed.require(len(held) == 16, "did not establish 16 distinct executions")

        original = next(iter(leases.values()))
        reused = managed.checked(
            await launch(target, 0), 200, "reuse at per-app capacity"
        ).json()
        managed.require(
            reused["launch_id"] == original["launch_id"],
            "existing scope was replaced at capacity",
        )
        adjacent = managed.checked(
            await launch(other, 0), 200, "start a different app at capacity"
        ).json()
        managed.require(
            adjacent["launch_id"] not in held, "other app did not get its own execution"
        )

        freed = list(leases.values())[1]
        await release(freed)
        await wait_stopped(freed)
        index = 15 if contenders[0].status_code == 503 else 16
        replacement = managed.checked(
            await launch(target, index), 200, "reuse reclaimed execution slot"
        ).json()
        managed.require(
            replacement["launch_id"] not in held,
            "slot recovery did not launch a new execution",
        )
    finally:
        for session in list(leases.values()):
            await release(session)
    deadline = time.monotonic() + 5
    while await harness.active_launches() != baseline:
        managed.require(
            time.monotonic() < deadline, "synthetic launches survived lease cleanup"
        )
        await asyncio.sleep(0.05)
    proof.update(
        {
            "refusal_code": refusal_code,
            "same_scope_reused": True,
            "different_app_admitted": True,
            "replacement_after_release": True,
            "authority_http_protocol": "HTTP/1.1",
            "post_cleanup_active_launches": baseline,
        }
    )
