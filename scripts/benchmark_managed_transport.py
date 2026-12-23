#!/usr/bin/env python3
"""Measure managed streaming and MCP through the standalone Uvicorn listener."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

import httpx

from benchmark_transport import (
    ROOT,
    TIMEOUT,
    elapsed_ms,
    engine_environment,
    environment,
    stop_engine,
    terminate_benchmark,
    wait_for_engine,
)

APP = "transport-managed"
TOOL = f"app__{APP}__echo"
API = "/api/app-engine"
OPEN = f"{API}/apps/{APP}/open"
KEYS = "/api/assistant/scoped-keys"
FIXTURE = Path(__file__).with_name("transport_benchmark_app.py")
IDLE_SECONDS = 0.25
CLEANUP_TIMEOUT = 8.0
SLOW_EVENT_BYTES = 32 * 1024
UPLOAD_CHUNK_BYTES = 64 * 1024
ADMIN_PATTERN = re.compile(r"'X-App-Engine-Admin':'([A-Za-z0-9_-]+)'")
PROTOCOL_VERSION = "2025-11-25"


class BenchmarkError(RuntimeError):
    """An observed response did not meet the workload's assertions."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise BenchmarkError(message)


def checked(
    response: httpx.Response, status: int, operation: str, version: str = "HTTP/1.1",
) -> httpx.Response:
    if response.status_code != status or response.http_version != version:
        code = ""
        if response.is_stream_consumed:
            with suppress(ValueError, AttributeError):
                detail = response.json().get("detail")
                if isinstance(detail, dict) and re.fullmatch(r"[a-z_]{1,64}", str(detail.get("code"))):
                    code = f" ({detail['code']})"
        raise BenchmarkError(
            f"{operation}: expected {version} {status}, got {response.http_version} {response.status_code}{code}",
        )
    return response


async def finish_cohort(*operations):
    outcomes = await asyncio.gather(*operations, return_exceptions=True)
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    return outcomes


def seed_fixture(root: Path, *, shell: tuple[str, ...] = ("/bin/sh",)) -> None:
    (root / "home").mkdir()
    directory = root / "apps" / APP
    directory.mkdir(parents=True)
    (directory / "server.py").write_bytes(FIXTURE.read_bytes())
    # The engine resolves manifest executables to their real path. Keep the
    # locked interpreter's virtual environment by launching it from the approved script.
    (directory / "start.sh").write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} server.py\n")
    (directory / "app.json").write_text(json.dumps({
        "manifest_version": 2, "id": APP, "label": "Managed Transport Benchmark", "icon": "B",
        "default_target": "web",
        "targets": {"web": {"kind": "web", "runtime": {
            "driver": "process",
            "start": {"argv": [*shell, "start.sh"], "inputs": ["start.sh", "server.py"]},
            "health": {"path": "/health", "timeout_seconds": 8, "interval_seconds": .05},
            "idle_timeout_seconds": IDLE_SECONDS,
        }}},
    }))
    (directory / "app-tools.json").write_text(json.dumps({
        "schema_version": 1, "tools": [{
            "name": "echo", "description": "Echo synthetic benchmark text", "path": "/tool",
            "inputSchema": {
                "type": "object", "properties": {"text": {"type": "string"}},
                "required": ["text"], "additionalProperties": False,
            },
        }],
    }))


def session_path(session: dict, path: str) -> str:
    return f"{API}/sessions/{session['session_id']}/proxy/{path}"


class ManagedBenchmark:
    def __init__(
        self, client: httpx.AsyncClient, port: int, args: argparse.Namespace, *, version: str = "HTTP/1.1",
    ):
        self.client = client
        self.args = args
        self.version = version
        self.app_headers = {"Host": f"{APP}.localhost:{port}", "Accept-Encoding": "identity"}
        self.admin_headers: dict[str, str] = {}
        self.mcp_headers: dict[str, str] = {}
        self.last_launch: str | None = None

    def checked(self, response: httpx.Response, status: int, operation: str) -> httpx.Response:
        return checked(response, status, operation, self.version)

    async def setup_approval(self) -> dict:
        launcher = self.checked(await self.client.get("/"), 200, "load launcher")
        match = ADMIN_PATTERN.search(launcher.text)
        if match is None:
            raise BenchmarkError("launcher did not expose its disposable local owner capability")
        self.admin_headers = {"X-App-Engine-Admin": match[1]}
        pending = self.checked(await self.client.post(OPEN, json={}, headers=self.admin_headers), 409, "unapproved launch")
        require(pending.json()["detail"]["code"] == "approval_required", "unexpected pre-approval decision")
        preview = self.checked(await self.client.post(f"{API}/apps/{APP}/preview", json={}, headers=self.admin_headers),
                          200, "preview launch")
        plan = preview.json()
        require(plan["approval_required"], "fixture preview did not require approval")
        approved = self.checked(await self.client.post(f"{API}/plans/{plan['fingerprint']}/approve",
                                                 headers=self.admin_headers), 204, "approve fixture")
        return {"unapproved_status": pending.status_code, "approved_status": approved.status_code}

    async def active_launches(self) -> int:
        response = await self.client.get(f"{API}/diagnostics", headers=self.admin_headers)
        return self.checked(response, 200, "runtime diagnostics").json()["active_launch_count"]

    async def rpc(
        self, method: str, params: dict | None = None, *,
        expected_status: int = 200, notification: bool = False, authorized: bool = True,
    ) -> tuple[httpx.Response, float]:
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            payload["id"] = 1
        start = time.perf_counter()
        response = await self.client.post("/api/mcp", json=payload, headers=self.mcp_headers if authorized else {})
        return self.checked(response, expected_status, f"MCP {method}"), elapsed_ms(start)

    async def setup_mcp(self, receipt: dict) -> None:
        unauthenticated, _ = await self.rpc("tools/list", expected_status=401, authorized=False)
        initialized, milliseconds = await self.rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "transport-baseline", "version": "1"},
        })
        protocol = initialized.json()["result"]["protocolVersion"]
        require(protocol == PROTOCOL_VERSION, "MCP protocol negotiation differed from the fixture profile")
        self.mcp_headers["MCP-Protocol-Version"] = protocol
        notification, _ = await self.rpc("notifications/initialized", expected_status=202, notification=True)
        events = await self.client.get("/api/mcp", headers={**self.mcp_headers, "Accept": "text/event-stream"})
        denied, _ = await self.rpc("tools/call", {"name": "apps_list", "arguments": {}})
        denial = denied.json()["result"]
        require(
            denial.get("isError") is True
            and any(item.get("text") == "Tool is outside this key grant" for item in denial["content"]),
            "scoped MCP request did not produce an explicit grant denial",
        )
        receipt.update({
            "unauthenticated_status": unauthenticated.status_code,
            "initialize": {
                "status": initialized.status_code, "protocol_version": protocol, "latency_ms": milliseconds,
            },
            "initialized_notification_status": notification.status_code,
            "get_events_status": self.checked(events, 405, "MCP GET event stream").status_code,
            "ungranted_tool_denied": True,
        })

    async def mcp_discovery(self) -> dict:
        before = await self.active_launches()
        response, milliseconds = await self.rpc("tools/list")
        after = await self.active_launches()
        names = {tool["name"] for tool in response.json()["result"]["tools"]}
        require(names == {TOOL}, "scoped discovery did not return exactly the granted fixture tool")
        require(before == after == 0, "MCP discovery did not leave the fixture cold")
        return {
            "latency_ms": milliseconds, "only_granted_tool": True, "status": response.status_code,
            "active_launches_before_and_after": [before, after],
        }

    async def mcp_invocation(self) -> dict:
        response, milliseconds = await self.rpc("tools/call", {
            "name": TOOL, "arguments": {"text": "synthetic benchmark input"},
        })
        result = response.json()["result"]
        media_type = response.headers.get("content-type", "").split(";", 1)[0]
        require(not result.get("isError") and result.get("structuredContent") == {"echo": "synthetic benchmark input"},
                "managed MCP tool did not echo the fixture input")
        require(media_type == "application/json", "MCP response was not a finite JSON body")
        require("mcp-session-id" not in response.headers, "MCP result unexpectedly depended on a session header")
        return {
            "status": response.status_code, "latency_ms": milliseconds, "media_type": media_type,
            "echo_verified": True, "session_header_present": "mcp-session-id" in response.headers,
        }

    async def open_session(self) -> tuple[dict, float]:
        start = time.perf_counter()
        response = await self.client.post(OPEN, json={}, headers=self.admin_headers)
        return self.checked(response, 200, "open managed session").json(), elapsed_ms(start)

    async def child_pid(self, session: dict) -> int:
        response = await self.client.get(session_path(session, "health"), headers=self.app_headers)
        payload = self.checked(response, 200, "read fixture health").json()
        require(payload["ok"] and type(payload["pid"]) is int and payload["pid"] > 1, "invalid fixture child identity")
        return payload["pid"]

    async def upload(self, session: dict) -> dict:
        size = self.args.upload_bytes
        block = b"\xa5" * min(UPLOAD_CHUNK_BYTES, size)
        digest = hashlib.sha256()

        async def body():
            for offset in range(0, size, len(block)):
                chunk = block[:size - offset]
                digest.update(chunk)
                yield chunk

        start = time.perf_counter()
        response = await self.client.post(session_path(session, "upload"), content=body(), headers={
            **self.app_headers, "Content-Type": "application/octet-stream",
        })
        result = self.checked(response, 200, "streamed upload").json()
        require(result == {"bytes": size, "sha256": digest.hexdigest()}, "upload byte count or digest mismatch")
        return {"bytes": size, "latency_ms": elapsed_ms(start), "status": response.status_code,
                "sha256": result["sha256"], "digest_verified": True}

    async def stream(
        self, session: dict, count: int, interval_ms: int, *,
        event_bytes: int = 0, slow_read_ms: int = 0, ready: asyncio.Event | None = None,
    ) -> dict:
        start = time.perf_counter()
        arrivals = []
        async with self.client.stream("GET", session_path(session, "events"), headers=self.app_headers,
                                      params={"count": count, "interval_ms": interval_ms, "event_bytes": event_bytes}) as response:
            self.checked(response, 200, "managed SSE")
            require(response.headers.get("content-type", "").startswith("text/event-stream"), "SSE media type missing")
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[6:])
                require(event["index"] == len(arrivals) and len(event["payload"]) == event_bytes, "SSE payload mismatch")
                arrivals.append(elapsed_ms(start))
                if ready is not None:
                    ready.set()
                if slow_read_ms and len(arrivals) < count:
                    await asyncio.sleep(slow_read_ms / 1000)
        require(len(arrivals) == count, "managed SSE ended with missing events")
        return {
            "status": response.status_code, "http_version": response.http_version,
            "event_count": len(arrivals), "first_event_ms": arrivals[0], "event_arrival_ms": arrivals,
            "event_payload_bytes": event_bytes, "latency_ms": elapsed_ms(start),
        }

    async def concurrent_streams(self, sessions: list[dict]) -> dict:
        start = time.perf_counter()

        async def timed(session: dict) -> dict:
            offset = elapsed_ms(start)
            sample = await self.stream(session, self.args.event_count, self.args.event_interval_ms)
            return {**sample, "start_offset_ms": offset, "finish_offset_ms": elapsed_ms(start)}

        samples = await finish_cohort(*(timed(session) for session in sessions))
        overlap = min(sample["finish_offset_ms"] for sample in samples) - max(
            sample["start_offset_ms"] + sample["first_event_ms"] for sample in samples
        )
        require(overlap > 0, "concurrent streams did not overlap")
        return {"overlap_ms": overlap, "streams": samples}

    async def short_request(self, session: dict) -> float:
        start = time.perf_counter()
        response = await self.client.get(session_path(session, "short"), headers=self.app_headers)
        require(self.checked(response, 200, "short managed request").json() == {"ok": True}, "short response mismatch")
        return elapsed_ms(start)

    async def mixed(self, sessions: list[dict]) -> dict:
        ready = asyncio.Event()
        task = asyncio.create_task(self.stream(sessions[0], max(32, self.args.event_count * 4),
                                               max(25, self.args.event_interval_ms), ready=ready))
        try:
            await asyncio.wait_for(ready.wait(), timeout=TIMEOUT)
            short_ms = await finish_cohort(*(self.short_request(session) for session in sessions[1:]))
            completed_before_long = not task.done()
            long_stream = await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        require(completed_before_long, "short requests did not finish within the long-stream window")
        return {"short_requests_ms": short_ms, "long_stream": long_stream, "short_finished_before_long": True}

    async def cancellation(self, session: dict, repetition: int, pid: int) -> dict:
        probe = f"abort-{repetition}"
        start = time.perf_counter()
        async with self.client.stream("GET", session_path(session, "events"), headers=self.app_headers,
                                      params={"count": 200, "interval_ms": 25, "event_bytes": 0, "probe": probe}) as response:
            self.checked(response, 200, "cancelled SSE")
            first_line = await anext(response.aiter_lines())
            require(first_line.startswith("data: ") and json.loads(first_line[6:])["index"] == 0,
                    "cancelled stream did not emit its first event")
            first_event = elapsed_ms(start)
            close_start_ns = time.monotonic_ns()
        close_ms = (time.monotonic_ns() - close_start_ns) / 1e6
        probe_result = await asyncio.wait_for(self.wait_for_probe(session, probe), timeout=5)
        observed_ns = probe_result["observed_ns"]
        require(observed_ns >= close_start_ns, "fixture cancellation preceded client disconnect")
        require(await self.child_pid(session) == pid, "managed child changed after stream cancellation")
        return {
            "first_event_ms": first_event, "client_close_ms": close_ms, "upstream_state": "cancelled",
            "upstream_cancel_ms": (observed_ns - close_start_ns) / 1e6,
            "upstream_event_count": probe_result["event_count"],
            "session_responsive_after_abort": True, "same_child_after_abort": True,
        }

    async def wait_for_probe(self, session: dict, probe: str) -> dict:
        while True:
            response = await self.client.get(session_path(session, f"probe/{probe}"), headers=self.app_headers)
            state = self.checked(response, 200, "read upstream cancellation probe").json()
            if state["state"] == "cancelled":
                return state
            require(state["state"] == "streaming", "upstream stream completed without observing cancellation")
            await asyncio.sleep(.01)

    async def release_sessions(
        self, sessions: list[dict], pid: int | None, *, timings: dict | None = None,
    ) -> dict:
        start = time.perf_counter()
        if timings is not None:
            timings.update(releases=[], poll_transitions=[], status_polls=0)
        for session in sessions:
            started_ms = elapsed_ms(start)
            path = f"{API}/sessions/{session['session_id']}"
            self.checked(await self.client.delete(path, headers=self.admin_headers), 204, "release session")
            deleted_ms = elapsed_ms(start)
            invalid = await self.client.get(session_path(session, "health"), headers=self.app_headers)
            self.checked(invalid, 404, "confirm released session is unavailable")
            if timings is not None:
                timings["releases"].append({
                    "started_ms": started_ms, "deleted_ms": deleted_ms, "invalidated_ms": elapsed_ms(start),
                })
        if not sessions:
            return {}

        launch_id = sessions[0]["launch_id"]
        if timings is not None:
            timings["poll_started_ms"] = elapsed_ms(start)
        prior_state = None
        while elapsed_ms(start) < CLEANUP_TIMEOUT * 1000:
            response = await self.client.get(f"{API}/launches/{launch_id}", headers=self.admin_headers)
            state = self.checked(response, 200, "read launch status after release").json()
            state_name = state["state"]
            if timings is not None:
                timings["status_polls"] += 1
                if state_name != prior_state:
                    timings["poll_transitions"].append({"state": state_name, "observed_ms": elapsed_ms(start)})
                prior_state = state_name
            if state_name == "stopped":
                break
            await asyncio.sleep(.025)
        else:
            if timings is not None:
                timings["deadline_observed_ms"] = elapsed_ms(start)
            raise BenchmarkError("managed launch did not stop after session leases were released")

        active = await self.active_launches()
        exited = False
        if pid is not None:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                exited = True
        require(active == 0 and (pid is None or exited), "a managed process survived lease cleanup")
        return {
            "closed_sessions": len(sessions), "launch_state": state["state"],
            "child_exited": exited, "active_launches": active, "idle_cleanup_ms": elapsed_ms(start),
        }

    async def run_trial(self, report: dict, repetition: int) -> None:
        trial = {"repetition": repetition, "mcp": {}}
        report["trials"].append(trial)
        trial["mcp"]["discovery"] = await self.mcp_discovery()
        sessions = []
        pid = None
        try:
            cold, cold_ms = await self.open_session()
            sessions.append(cold)
            require(cold["launch_id"] and cold["launch_id"] != self.last_launch, "cold launch reused a previous launch")
            self.last_launch = cold["launch_id"]
            pid = await self.child_pid(cold)
            warm_ms = []
            for _ in range(self.args.sessions - 1):
                warm, duration = await self.open_session()
                previous_ids = {session["session_id"] for session in sessions}
                sessions.append(warm)
                require(warm["session_id"] not in previous_ids, "warm open did not create an independent session")
                require(warm["launch_id"] == cold["launch_id"] and await self.child_pid(warm) == pid,
                        "warm session did not reuse the existing process")
                warm_ms.append(duration)
            trial["launch"] = {"cold_ms": cold_ms, "cold_verified": True, "warm_ms": warm_ms, "warm_verified": True}
            trial["upload"] = await self.upload(cold)
            trial["finite_stream"] = await self.stream(cold, self.args.event_count, self.args.event_interval_ms)
            trial["slow_reader"] = await self.stream(cold, self.args.event_count, self.args.event_interval_ms,
                                                     event_bytes=SLOW_EVENT_BYTES, slow_read_ms=self.args.slow_read_ms)
            trial["concurrent_streams"] = await self.concurrent_streams(sessions)
            trial["mixed"] = await self.mixed(sessions)
            try:
                trial["cancellation"] = await self.cancellation(cold, repetition, pid)
            except (BenchmarkError, TimeoutError, httpx.RequestError) as exc:
                if not getattr(self.args, "keep_cancellation_failure", False):
                    raise
                trial["cancellation"] = {"error": type(exc).__name__}
            trial["mcp"]["invocation"] = await self.mcp_invocation()
        finally:
            trial["cleanup"] = await self.release_sessions(sessions, pid)

    async def run(self, report: dict) -> None:
        report["approval"] = await self.setup_approval()
        response = await self.client.post(KEYS, headers=self.admin_headers, json={
            "name": "transport-benchmark", "apps": [APP], "tools": [TOOL],
        })
        key = self.checked(response, 200, "create disposable scoped MCP key").json()
        self.mcp_headers = {"Authorization": f"Bearer {key['key']}", "Accept": "application/json, text/event-stream"}
        receipt = report["mcp"] = {}
        try:
            await self.setup_mcp(receipt)
            for repetition in range(1, self.args.repetitions + 1):
                await self.run_trial(report, repetition)
        finally:
            revoked = await self.client.delete(f"{KEYS}/{key['id']}", headers=self.admin_headers)
            self.checked(revoked, 204, "revoke scoped MCP key")
            response, _ = await self.rpc("tools/list", expected_status=401)
            receipt["after_revocation_status"] = response.status_code


async def collect(port: int, args: argparse.Namespace, report: dict) -> None:
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=TIMEOUT,
        limits=httpx.Limits(max_connections=args.sessions * 2 + 2),
    ) as client:
        await ManagedBenchmark(client, port, args).run(report)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--sessions", type=int, default=4)
    parser.add_argument("--upload-bytes", type=int, default=1024 * 1024)
    parser.add_argument("--event-count", type=int, default=12)
    parser.add_argument("--event-interval-ms", type=int, default=25)
    parser.add_argument("--slow-read-ms", type=int, default=40)
    args = parser.parse_args()
    if not (1 <= args.repetitions <= 20 and 2 <= args.sessions <= 8
            and 1 <= args.upload_bytes <= 4 * 1024 * 1024 and 2 <= args.event_count <= 50
            and 5 <= args.event_interval_ms <= 200 and 1 <= args.slow_read_ms <= 200):
        parser.error("workload limits are 1–20 repeats, 2–8 sessions, 1 byte–4 MiB uploads, "
                     "2–50 events, 5–200 ms event intervals and 1–200 ms slow-reader intervals")
    if os.name != "posix":
        parser.error("the isolated benchmark currently requires POSIX process signals")

    provenance = environment()
    provenance["base_harness_sha256"] = provenance.pop("harness_sha256")
    provenance["harness_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    provenance["fixture_sha256"] = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    report = {
        "schema_version": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": provenance, "parameters": vars(args), "trials": [],
        "fixture_policy": {"idle_seconds": IDLE_SECONDS, "slow_event_bytes": SLOW_EVENT_BYTES,
                           "upload_chunk_bytes": UPLOAD_CHUNK_BYTES},
        "engine": {"process_isolation": "legacy"},
    }
    with tempfile.TemporaryDirectory(prefix="app-engine-managed-benchmark-") as directory:
        root = Path(directory)
        seed_fixture(root)
        log_path = root / "uvicorn.log"
        env = {**engine_environment(root), "APP_ENGINE_PROCESS_ISOLATION": "legacy"}
        with log_path.open("wb") as log:
            start = time.perf_counter()
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "engine.py")], cwd=root, env=env,
                stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                port, engine_version = wait_for_engine(process, log_path)
                report["engine"].update(version=engine_version, startup_to_ready_ms=elapsed_ms(start))
                asyncio.run(collect(port, args, report))
            except (RuntimeError, asyncio.TimeoutError, httpx.RequestError, ValueError, KeyError) as exc:
                message = str(exc) if isinstance(exc, BenchmarkError) else type(exc).__name__
                report["error"] = message
            finally:
                report["engine"]["graceful_shutdown"] = stop_engine(process, log_path)

    print(json.dumps(report, indent=2))
    return int("error" in report or not report["engine"]["graceful_shutdown"])


if __name__ == "__main__":
    if os.name == "posix":
        signal.signal(signal.SIGTERM, terminate_benchmark)
    raise SystemExit(main())
