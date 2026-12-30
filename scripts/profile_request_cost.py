"""Offline account lookup and ASGI upload cost for the fixed P04 offers."""

import argparse
import asyncio
import gc
import hashlib
from importlib.metadata import version
import json
import logging
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from app_engine import account_lock, public_origin, request_limits

APP = "transport-managed"
TOKENS = ("offline-owner".ljust(43, "-"), "offline-player".ljust(43, "-"))
CHUNK = b"\xa5" * (16 << 10)
PARTS = (1 << 20) // len(CHUNK)
COUNTS = {"accounts": 102, "plain": 2, "limited": 2}


def require(value):
    if not value:
        raise ValueError("request profile invariant failed")


def schedule(cycles, pair):
    require(type(cycles) is int and 1 <= cycles <= 100 and type(pair) is int and 1 <= pair <= 10)
    return ("accounts", "plain", "limited") if pair % 2 else ("accounts", "limited", "plain")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inputs():
    def git(*args):
        return subprocess.run(["git", "--no-optional-locks", *args], cwd=ROOT, check=True, timeout=10,
                              stdin=subprocess.DEVNULL, capture_output=True).stdout.strip()

    require(not git("status", "--porcelain"))
    revision = git("rev-parse", "HEAD").decode("ascii")
    require(re.fullmatch("[a-f0-9]{40}", revision))
    files = ["scripts/profile_request_cost.py", "scripts/http3-edge/cmd/resource-client/main.go",
             "scripts/http3-edge/credits.go", "scripts/verify_http3_resource_policy.py", "uv.lock"]
    for module in (account_lock, public_origin, request_limits):
        relative = module.__name__.replace(".", "/") + ".py"
        require(Path(module.__file__).resolve() == ROOT / relative)
        files.append(relative)
    versions = re.findall(r'^name = "starlette"\nversion = "([0-9.]+)"$', (ROOT / "uv.lock").read_text(), re.M)
    starlette_version = version("starlette")
    require(starlette_version in versions)
    return {"source": revision, "python": ".".join(map(str, sys.version_info[:3])),
            "starlette": starlette_version, "fixture_sha256": sha(fixture(1_700_000_000)),
            "sha256": {name: sha((ROOT / name).read_bytes()) for name in files}}


def expected(lane):
    if lane:
        return public_origin.Session("p_000000000001", "player", "demo", (APP,), "demo")
    return public_origin.Session("admin", "admin", "owner")


def fixture(epoch):
    require(10**9 <= epoch < 10**10)
    records = public_origin.Accounts._empty()
    records["players"].append({"id": expected(1).subject_id, "username": "demo", "name": "demo",
                               "apps": [APP], "disabled": False, "created": epoch,
                               "password_hash": None, "invite_hash": None, "invite_expires": 0})
    for record, label in zip((records["admin"], records["players"][0]), TOKENS, strict=True):
        record["sessions"] = [{"hash": sha(label.encode()), "created": epoch, "last_seen": epoch}]
    return json.dumps(records).encode()


def lookups(accounts, count):
    require(count > 0 and count % 2 == 0)
    owner, player = expected(0), expected(1)
    for _ in range(count // 2):
        require(accounts.resolve(TOKENS[0]) == owner)
        require(accounts.resolve(TOKENS[1]) == player)


async def consume(scope, receive, send):
    size = 0
    async for chunk in Request(scope, receive).stream():
        if chunk:
            require(chunk == CHUNK)
            size += len(chunk)
    require(size == 1 << 20)


async def uploads(app, count):
    async def unexpected_response(message):
        raise ValueError("unexpected budget response")

    for index in range(count):
        token = TOKENS[index % 2]
        scope = {"type": "http", "method": "POST", "path": "/api/app-engine/sessions/demo/proxy/upload",
                 "headers": [(b"host", b"fixture.invalid"), (b"accept-encoding", b"identity"),
                             (b"cookie", b"app_engine_session=" + token.encode()),
                             (b"content-type", b"application/octet-stream"), (b"content-length", b"1048576")]}
        received = 0

        async def receive():
            nonlocal received
            received += 1
            require(received <= PARTS)
            return {"type": "http.request", "body": CHUNK, "more_body": received != PARTS}

        await app(scope, receive, unexpected_response)
        require(received == PARTS)


def clock():
    return time.thread_time_ns(), time.monotonic_ns()


def elapsed(start, end, count):
    cpu, wall = end[0] - start[0], end[1] - start[1]
    require(cpu > 0 and wall > 0 and count > 0)
    return {"operations": count, "cpu_ns": cpu, "elapsed_ns": wall, "cpu_ns_per_op": cpu // count}


async def observations(accounts, limited):
    # Only synchronous methods here. Resuming a coroutine can produce another call event.
    targets = {public_origin.Accounts.refresh.__code__: "account_refresh",
               public_origin.Accounts._session_for.__code__: "player_session",
               json.loads.__code__: "json_decode", request_limits._check_length.__code__: "length_check"}
    counts = dict.fromkeys(targets.values(), 0)

    def observe(frame, event, arg):
        if event == "call" and (name := targets.get(frame.f_code)):
            counts[name] += 1

    require(sys.getprofile() is None)
    sys.setprofile(observe)
    try:
        lookups(accounts, COUNTS["accounts"])
        await uploads(limited, COUNTS["limited"])
    finally:
        sys.setprofile(None)
    return counts


async def run(cycles, order):
    require(gc.isenabled() and sys.getprofile() is None and sys.gettrace() is None)
    with tempfile.TemporaryDirectory(prefix="request-cost-") as temp:
        path = Path(temp) / "players.json"
        original = fixture(int(time.time()))
        path.write_bytes(original)
        accounts = public_origin.Accounts.load(path.parent)
        apps = {"plain": consume, "limited": request_limits.RequestLimits(consume)}
        rows = {}
        for phase in ("cold", "warm"):
            rows[phase] = {}
            for name in order:
                count = 2 if phase == "cold" else COUNTS[name] * cycles
                start = clock()
                if name == "accounts":
                    lookups(accounts, count)
                else:
                    await uploads(apps[name], count)
                rows[phase][name] = elapsed(start, clock(), count)
        rows["calls_per_cycle"] = await observations(accounts, apps["limited"])
        require(path.read_bytes() == original)
    return rows


async def measure(cycles, pair):
    order = schedule(cycles, pair)
    origin = inputs()
    rows = await run(cycles, order)
    require(inputs() == origin)
    return {"source_inputs": origin, "cycles": cycles, "pair": pair, "order": order, "chunks": PARTS,
            "chunk_bytes": len(CHUNK), **rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--pair", type=int, required=True)
    args = parser.parse_args()
    receipt = {"schema": "app-engine.request-cost.v1", "go_default": False, "release": "BLOCKED"}
    try:
        receipt.update(asyncio.run(measure(args.cycles, args.pair)), status="MEASURED")
    except (Exception, KeyboardInterrupt):
        logging.error("Offline request profile incomplete")
        receipt["status"] = "BLOCKED"
    print(json.dumps(receipt, sort_keys=True))
    return int(receipt["status"] == "BLOCKED")


if __name__ == "__main__":
    sys.exit(main())
