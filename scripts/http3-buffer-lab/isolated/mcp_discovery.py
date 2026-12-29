"""Finite, read-only MCP traffic for the networkless P04 guest."""

import asyncio
import json
import re
import ssl
from asyncio import sleep
from collections import Counter
from contextlib import asynccontextmanager
from time import monotonic_ns

import httpx

import verify_http3_deployment_tls as deployment

VERSIONS = deployment.MCP_VERSIONS
MAX_BODY = 256 * 1024
PAD_BYTES = 144 * 1024
PAD_EVERY = 4
NS = 1_000_000_000
GATEWAY = re.compile(
    r"TLSv1\.3 TLS_(?:AES_256_GCM_SHA384|AES_128_GCM_SHA256|CHACHA20_POLY1305_SHA256) "
    r"(?:0x11ec|X25519MLKEM768) HTTP/1\.1 200"
)


def gateway_counts(path, offset, port, limit):
    """Only export allowlisted nginx negotiation metadata after preflight."""
    result = Counter()
    with path.open("rb") as f:
        f.seek(offset)
        for _ in range(limit):
            line = f.readline(128)
            if not line:
                break
            listener, _, fields = line.decode("ascii", "replace").removesuffix("\n").partition(" ")
            ok = listener == str(port) and line.endswith(b"\n") and GATEWAY.fullmatch(fields)
            result[fields if ok else "unverified"] += 1
        if f.read(1):
            result["unverified"] += 1
    return dict(result)


def lab_client(port, bundle, bearer):
    identity = bundle/"atrium/atrium-client.crt", bundle/"atrium/atrium-client.key"
    ctx = deployment.tls_context(bundle/"atrium/ca.crt", identity)
    if not ctx.check_hostname or ctx.verify_mode != ssl.CERT_REQUIRED:
        raise ValueError("discovery requires hostname and certificate verification")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_groups(deployment.GROUP)
    return httpx.AsyncClient(
        base_url=f"https://{deployment.MCP_HOST}:{port}", verify=ctx, trust_env=False,
        timeout=0.75, follow_redirects=False, limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json, text/event-stream",
                 "Accept-Encoding": "identity"},
    )


async def discover(client, index, *, padded=False):
    headers = {"MCP-Protocol-Version": VERSIONS[index % len(VERSIONS)]}
    rpc = {"jsonrpc": "2.0", "id": index + 1, "method": "tools/list", "params": {}}
    request = {"json": rpc}
    if padded and index % PAD_EVERY == 0:
        headers["Content-Type"] = "application/json"
        body = json.dumps(rpc, separators=(",", ":")).encode()
        request = {"content": body.ljust(PAD_BYTES)}
    async with client.stream("POST", "/api/mcp", headers=headers, **request) as reply:
        if (reply.status_code != 200 or reply.http_version != "HTTP/1.1"
                or reply.headers.get("content-type", "").split(";")[0].strip() != "application/json"
                or reply.headers.get("content-encoding", "identity") != "identity"):
            raise ValueError("unexpected discovery response")
        body = bytearray()
        async for chunk in reply.aiter_raw(chunk_size=16 * 1024):
            if len(body) + len(chunk) > MAX_BODY:
                raise ValueError("discovery size limit exceeded")
            body.extend(chunk)
        message = json.loads(body)
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or type(message.get("id")) is not int or message["id"] != rpc["id"] or "error" in message
                or not isinstance(message.get("result"), dict) or not isinstance(message["result"].get("tools"), list)):
            raise ValueError("invalid discovery result")
        # This disposable owner has built-in tools. A successful empty
        # response cannot demonstrate that the expected catalog was loaded.
        tools = message["result"]["tools"]
        if not tools or not all(isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"]
                                and isinstance(t.get("inputSchema"), dict) for t in tools):
            raise ValueError("unexpected lab catalog")
        return len(body)


async def collect(client, rows, origin, duration, *, padded=False):
    for i in range(duration):
        target = origin + i * NS + NS//4
        deadline = target + 3*NS//4
        while (remaining := target - monotonic_ns()) > 0:
            await sleep(remaining/NS)
        start, size = monotonic_ns(), 0
        outcome = "missed"
        if start < deadline:
            try:
                work = discover(client, i, padded=True) if padded else discover(client, i)
                size = await asyncio.wait_for(work, (deadline-start)/NS)
                outcome = "ok"
            except (asyncio.TimeoutError, httpx.TimeoutException):
                outcome = "timeout"
            except httpx.HTTPError:
                outcome = "transport"
            except (ValueError, RecursionError):
                outcome = "invalid"
        end = monotonic_ns()
        if outcome == "ok" and end > deadline:
            outcome = "late"
        rows.append([i, i % len(VERSIONS), start, end, outcome, size])


@asynccontextmanager
async def observe(parameters, duration, report):
    if duration not in (22, 2100):
        raise ValueError("expected a fixed private workload")
    port, bundle, bearer, log = parameters
    async with lab_client(port, bundle, bearer) as client:
        offset = log.stat().st_size
        receipt = report["mcp_discovery"] = {
            "versions": list(VERSIONS), "origin_ns": monotonic_ns(), "rows": [],
        }
        options = {"padded": True} if report.get("mcp_queue_profile", {}).get("padded") else {}
        task = asyncio.create_task(collect(client, receipt["rows"], receipt["origin_ns"], duration, **options))
        try:
            yield
            await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            receipt["gateway"] = gateway_counts(log, offset, port, duration)
    receipt["closed"] = client.is_closed
