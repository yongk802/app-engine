"""Reproduce an equal keep-alive expiry race without replaying requests.

Use the same loopback Uvicorn and HTTPX settings as the private credit lab.
The crossing case deliberately stalls a request AFTER the pool has selected
a socket and BEFORE the first request header write. No secrets or app data.
"""

import asyncio
import json
import platform
import socket
import sys
import time
from collections import Counter
from pathlib import Path

import httpcore
import httpx
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app_engine.http3_backpressure import (
    BoundedHTTP,
    configure_socket,
    managed_limits,
    socket_options,
)

CASES = {"short": (0.05, 0.0), "control": (4.8, 0.0), "cross": (4.8, 0.4)}
POLICIES = {"equal": 5.0, "early": 4.0}
REPEATS = 8


def evidence(rows, *, repeats):
    pairs = Counter((row["policy"], row["case"]) for row in rows)
    expected = {(policy, case): repeats for policy in POLICIES for case in CASES}
    if pairs != expected:
        return False
    for row in rows:
        policy, case = row["policy"], row["case"]
        should_reconnect = policy == "early" and case != "short"
        if row["attempts"] != 1 or row["fresh"] != should_reconnect:
            return False
        if policy == "equal" and case == "cross":
            if row["outcome"] not in {"RemoteProtocolError", "ReadError", "WriteError"}:
                return False
        elif row["outcome"] != "ok":
            return False
    return True


async def trial(origin, policy, case, repeat):
    idle, delay = CASES[case]
    limits = managed_limits() if policy == "early" else httpx.Limits(
        max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0,
    )
    transport = httpx.AsyncHTTPTransport(
        trust_env=False, limits=limits, retries=0, socket_options=socket_options(),
    )
    row = {
        "policy": policy, "case": case, "repeat": repeat, "expiry_s": limits.keepalive_expiry,
        "idle_s": idle, "injected_prewrite_stall_s": delay, "attempts": 0, "fresh": False,
    }

    async def trace(name, _info):
        if name == "connection.connect_tcp.started":
            row["fresh"] = True
        if name == "http11.send_request_headers.started":
            row["attempts"] += 1
            row["selected_at_s"] = time.monotonic() - start
            if delay:
                await asyncio.sleep(delay)
            row["writing_at_s"] = time.monotonic() - start

    async with httpx.AsyncClient(base_url=origin, transport=transport, trust_env=False) as client:
        assert (await client.get("/")).content == b"ok"
        start = time.monotonic()
        await asyncio.sleep(idle)
        try:
            result = await client.post("/", content=b"x" * 1024, extensions={"trace": trace})
            row["outcome"] = "ok" if result.status_code == 200 and result.content == b"ok" else "bad_reply"
        except httpx.HTTPError as error:
            row["outcome"] = type(error).__name__
    return row


async def run():
    completed = Counter()

    async def endpoint(scope, receive, send):
        length = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            length += len(message.get("body", b""))
            if not message.get("more_body", False):
                break
        completed[scope["method"]] += 1
        valid = length == (1024 if scope["method"] == "POST" else 0)
        await send({"type": "http.response.start", "status": 200 if valid else 400, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    config = uvicorn.Config(endpoint, http=BoundedHTTP, lifespan="off", access_log=False, log_level="error")
    server = uvicorn.Server(config)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        configure_socket(sock)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serving.done():
                        raise RuntimeError("verifier did not start")
                    await asyncio.sleep(0.01)
            rows = await asyncio.gather(*(
                trial(f"http://127.0.0.1:{port}", policy, case, repeat)
                for repeat in range(REPEATS) for case in CASES for policy in POLICIES
            ))
        finally:
            server.should_exit = True
            await serving
    reproduced = evidence(rows, repeats=REPEATS)
    counts_match = completed["GET"] == len(rows) and completed["POST"] == len(rows) - REPEATS
    return {
        "versions": {"python": platform.python_version(), "httpcore": httpcore.__version__,
                     "httpx": httpx.__version__, "uvicorn": uvicorn.__version__,
                     "platform": platform.system(), "machine": platform.machine()},
        "server_idle_s": config.timeout_keep_alive, "server_completions": completed,
        "reproduced": reproduced and counts_match, "cases": rows,
    }


if __name__ == "__main__":
    result = asyncio.run(run())
    print(json.dumps(result, indent=2, sort_keys=True))
    if not result["reproduced"]:
        raise SystemExit(1)
