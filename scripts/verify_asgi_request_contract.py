"""Q-S07 application regression only. No listener, provider, credentials or real app.

Print the fixed plan with --manifest. Without arguments print that plan and
one outcome per attempted exchange, stopping at the first failed check.
The 64-byte proxy allowance and 20 ms deadline are the small settings from
test_request_length_once and test_request_limits. A refusal must precede the
dummy sink's in-memory effect. Storage bounds cover generated payloads, not
process RSS. The timers bound cooperative ASGI activity on this event loop.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path

import starlette

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_engine import request_limits, transport

SEED = 20261230
PROFILES = ("direct", "context", "observed")
MAX_BODY = 262145
MAX_JSON = 32768
CASE_SECONDS = 1
SUITE_SECONDS = 5
PROXY_BYTES = 64
DEADLINE_MS = 20
DEADLINE_CEILING_MS = 500
DEADLINE_SLACK_MS = 1


@dataclass(frozen=True)
class Case:
    name: str
    path: str
    limit: int
    size: int
    expect: int | None
    streamed: bool = False
    timeout_ms: int = 10000


def cases():
    # Independent policy expectations. The fallback is an inert ASGI path.
    for key, path, limit in (
        ("proxy", "/proxy/upload", 64),
        ("open", "/api/app-engine/apps/notes/open", 8192),
        ("store", "/api/app-engine/store", 16384),
        ("command", "/api/players/notes/command", 65536),
        ("state", "/api/app-state/notes", 102400),
        ("fallback", "/sample", 262144),
        ("stream", "/proxy/upload", 64),
    ):
        for label, size, status in (("under", limit - 1, 200), ("at", limit, 200),
                                    ("over", limit + 1, 413), ("after", 16, 200)):
            yield Case(f"{key}_{label}", path, limit, size, status, key == "stream")
    yield Case("cancel", "/proxy/upload", 64, 16, None)
    yield Case("after_cancel", "/proxy/upload", 64, 16, 200)
    yield Case("deadline", "/sign-in", 8192, 16, 408, timeout_ms=DEADLINE_MS)
    yield Case("after_deadline", "/sign-in", 8192, 16, 200, timeout_ms=DEADLINE_MS)


CASES = tuple(cases())


class Mismatch(Exception):
    """A fixture invariant did not hold. Never include request data."""


def require(ok):
    if not ok:
        raise Mismatch


def encode(value):
    line = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    require(len(line) < MAX_JSON)
    return line


def deadline_in_range(seconds):
    return DEADLINE_MS - DEADLINE_SLACK_MS <= seconds * 1000 < DEADLINE_CEILING_MS


def manifest():
    return {
        "schema": "asgi-contract-manifest.v1", "test_id": "Q-S07",
        "scope": "synthetic_http_1.1_asgi_3.0_spec_2.3", "seed": SEED,
        "python": ".".join(map(str, sys.version_info[:3])), "starlette": starlette.__version__,
        "source_sha256": {Path(path).name: hashlib.sha256(Path(path).read_bytes()).hexdigest()
                          for path in (__file__, request_limits.__file__, transport.__file__)},
        "profiles": list(PROFILES), "cases": [asdict(case) for case in CASES],
        "bounds": {
            "iterations": len(PROFILES) * len(CASES), "concurrency": 1,
            "case_seconds": CASE_SECONDS, "suite_seconds": SUITE_SECONDS,
            "deadline_ceiling_ms": DEADLINE_CEILING_MS, "deadline_clock_slack_ms": DEADLINE_SLACK_MS,
            "proxy_bytes": PROXY_BYTES, "max_body_bytes": MAX_BODY, "max_header_pair_bytes": 256,
            "request_events": 3, "max_response_events": 4, "max_response_body_bytes": 128,
            "max_fixture_body_storage_bytes": 4 * MAX_BODY, "max_output_bytes": MAX_JSON,
        },
    }


def scope_for(case):
    headers = [(b"host", b"fixture.invalid"), (b"x-sample", b"first"),
               (b"content-type", b"application/json"), (b"x-sample", b"second")]
    if not case.streamed:
        headers.append((b"content-length", str(case.size).encode("ascii")))
    require(sum(len(k) + len(v) for k, v in headers) <= 256)
    raw_path = f"/%{ord(case.path[1]):02X}{case.path[2:]}".encode("ascii")
    return {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "scheme": "https", "root_path": "",
        "method": "PUT" if case.path.startswith("/api/app-state/") else "POST",
        "path": case.path, "raw_path": raw_path, "query_string": b"q=one&q=two%20words",
        "headers": headers, "client": ("127.0.0.1", 23456), "server": ("127.0.0.1", 443),
        "state": {"fixture": True}, "extensions": {"testing.other": {}},
    }


def chunk(case, index):
    # Exactly sized JSON, one empty segment and a final close brace.
    prefix = b'{"n":' + str(SEED).encode("ascii")
    require(len(prefix) < case.size <= MAX_BODY and 0 <= index < 3)
    body = prefix.ljust(case.size - 1) if index == 0 else (b"" if index == 1 else b"}")
    return {"type": "http.request", "body": body, "more_body": index != 2}


def success():
    return [
        {"type": "http.response.start", "status": 200,
         "headers": [(b"x-sample", b"a"), (b"x-sample", b"b")]},
        {"type": "http.response.body", "body": b"o", "more_body": True},
        {"type": "http.response.body", "body": b"", "more_body": True},
        {"type": "http.response.body", "body": b"k", "more_body": False},
    ]


class Exchange:
    def __init__(self, profile, case):
        self.case = case
        self.scope = scope_for(case)
        self.row = {"profile": profile, "case": case.name, "reads": 0, "bytes_read": 0, "status": None,
                    "cancelled": False, "effects": 0, "cleanups": 0}
        self.sends = []
        self.observations = []
        self.wait_closed = 0
        self.read_requested = False
        self.cancel_requested = False
        self.request_id = None

    async def receive(self):
        require(self.read_requested)
        self.read_requested = False
        index = self.row["reads"]
        self.row["reads"] += 1
        if index == 2 and self.case.name in ("deadline", "cancel"):
            try:
                if self.case.name == "cancel":
                    self.cancel_requested = self.owner.cancel()
                await asyncio.Event().wait()
            finally:
                self.wait_closed += 1
        message = chunk(self.case, index)
        self.row["bytes_read"] += len(message["body"])
        return message

    async def send(self, message):
        require(len(self.sends) < 4)
        require(sum(len(m.get("body", b"")) for m in (*self.sends, message)) <= 128)
        if message["type"] == "http.response.start":
            status = message["status"]
            require(type(status) is int and 100 <= status <= 599)
            self.row["status"] = status
        self.sends.append(deepcopy(message))

    async def sink(self, read, send):
        try:
            for index in range(3):
                require(self.row["reads"] == index)
                self.read_requested = True
                require(await read() == chunk(self.case, index))
            self.row["effects"] += 1  # The only dispatch in this fixture.
            for message in success():
                await send(message)
        finally:
            self.row["cleanups"] += 1

    def check_scope(self, scope, seen):
        expected = scope_for(self.case)
        context = transport.read_context(scope)
        if self.row["profile"] == "direct":
            require(context is None)
        else:
            require(scope is not self.scope and scope["extensions"] is not self.scope["extensions"])
            require(context is not None and context.request_id not in seen)
            self.request_id = context.request_id
            seen.add(context.request_id)
            expected["extensions"][transport.EXTENSION] = {"version": "1.0", "request_id": self.request_id}
        require(scope == expected and scope["state"] is self.scope["state"])

    def check_response(self):
        status = self.case.expect
        require(self.row["status"] == status)
        if status is None:
            require(not self.sends)
        elif status == 200:
            require(self.sends == success())
        else:
            require(len(self.sends) == 2)
            start, end = self.sends
            require(start["type"] == "http.response.start" and (b"connection", b"close") in start["headers"])
            require(end["type"] == "http.response.body" and not end.get("more_body", False))
            message = "request body deadline exceeded" if status == 408 else "request body exceeds its byte budget"
            require(json.loads(end["body"]) == {"detail": {"code": "invalid_request", "message": message}})

    def check(self):
        status = self.case.expect
        waiting = status in (None, 408)
        unread = status == 413 and not self.case.streamed
        require(self.scope == scope_for(self.case))
        require(self.row["cleanups"] == 1 and self.wait_closed == int(waiting))
        require(self.row["effects"] == int(status == 200) and self.row["cancelled"] == (status is None))
        require(self.row["reads"] == (0 if unread else 3))
        require(self.row["bytes_read"] == (0 if unread else self.case.size - int(waiting)))
        self.check_response()
        if self.row["profile"] == "observed":
            require(len(self.observations) == 1)
            obs = self.observations[0]
            require(obs.active_at_start == 1 and obs.request_id == self.request_id)
            require(obs.request_body_bytes == self.row["bytes_read"])
            require(obs.response_body_bytes == sum(len(m.get("body", b"")) for m in self.sends))
            require(obs.outcome == ("cancelled" if status is None else "terminal_send_returned"))

    async def run(self, app):
        self.owner = asyncio.current_task()
        loop = asyncio.get_running_loop()
        start = loop.time()
        try:
            await app(self.scope, self.receive, self.send)
        except asyncio.CancelledError:
            if not self.cancel_requested:
                raise
            self.row["cancelled"] = True
        if self.case.expect == 408:
            require(deadline_in_range(loop.time() - start))
        self.check()


def adapter(profile):
    """Reuse each adapter and body policy across its follow-up requests."""
    seen = set()

    async def sink(scope, read, send):
        exchange.check_scope(scope, seen)
        await exchange.sink(read, send)

    policies = {ms: request_limits.RequestLimits(sink, timeout_seconds=ms / 1000, proxy_bytes=PROXY_BYTES)
                for ms in (10000, DEADLINE_MS)}

    async def limited(scope, receive, send):
        await policies[exchange.case.timeout_ms](scope, receive, send)

    def observe(observation):
        if len(exchange.observations) < 2:
            exchange.observations.append(observation)

    entry = limited if profile == "direct" else transport.wrap_asgi(
        limited, observe=observe if profile == "observed" else None)

    exchange = None

    async def run(current):
        nonlocal exchange
        exchange = current
        await current.run(entry)

    return run


def totals(rows):
    def count(field, value):
        return sum(row[field] == value for row in rows)

    by_name = {case.name: case.expect for case in CASES}
    return {
        "allowed": count("status", 200), "refused": count("status", 413) + count("status", 408),
        "cancelled": count("cancelled", True), "deadline_refusals": count("status", 408),
        "effects": sum(r["effects"] for r in rows),
        "refused_effects": sum(r["effects"] for r in rows if by_name[r["case"]] in (408, 413)),
        "cancelled_effects": sum(r["effects"] for r in rows if by_name[r["case"]] is None),
        "not_tested": len(PROFILES) * len(CASES) - len(rows), "mismatches": count("result", "mismatch"),
        "unexpected_exceptions": count("result", "exception"), "watchdog_timeouts": count("result", "watchdog"),
    }


async def verify():
    plan = manifest()
    rows = []
    receipt = {
        "schema": "asgi-contract.v1", "manifest": plan, "manifest_sha256": hashlib.sha256(encode(plan)).hexdigest(),
        "go_default": False, "provider_conformance": False, "production": False, "qualification_credit": False,
        "gate": "BLOCKED",
        "release": "BLOCKED", "result": "FAIL", "rows": rows,
    }
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SUITE_SECONDS
    for profile in PROFILES:
        run = None
        for case in CASES:
            exchange = Exchange(profile, case)
            row = exchange.row
            rows.append(row)
            try:
                before = asyncio.all_tasks()
                if run is None:
                    run = adapter(profile)
                cutoff = min(deadline, loop.time() + CASE_SECONDS)
                # The cancellation fixture must own its task even on versions of
                # asyncio where wait_for runs an awaitable in the caller's task.
                task = asyncio.create_task(run(exchange))
                await asyncio.wait_for(task, timeout=cutoff - loop.time())
                if loop.time() > cutoff:
                    raise asyncio.TimeoutError
                require(not (asyncio.all_tasks() - before))
                row["result"] = "PASS"
            except asyncio.TimeoutError:
                row["result"] = "watchdog"
            except Mismatch:
                row["result"] = "mismatch"
            except Exception:  # noqa: BLE001 - record the category, never exception data
                logging.getLogger(__name__).error("ASGI fixture stopped after an unexpected exception")
                row["result"] = "exception"
            if row["result"] != "PASS":
                return {**receipt, "totals": totals(rows)}
    return {**receipt, "result": "PASS", "totals": totals(rows)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="store_true")
    args = parser.parse_args(argv)
    result = manifest() if args.manifest else asyncio.run(verify())
    print(encode(result).decode("ascii"))
    return 0 if args.manifest or result["result"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
