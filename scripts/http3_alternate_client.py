"""Use the lab-only Go QUIC client while retaining the Python workload driver."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

PROTOCOL_HEADER = "X-AE-H3-Protocol"
POOL_HEADER = "X-AE-H3-Pool"


class AlternateTransport(httpx.AsyncBaseTransport):
    def __init__(self, socket: Path, pool: int):
        self.pool = str(pool)
        self.local = httpx.AsyncHTTPTransport(uds=str(socket), trust_env=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.headers[POOL_HEADER] = self.pool
        response = await self.local.handle_async_request(request)
        if response.headers.pop(PROTOCOL_HEADER, None) != "HTTP/3":
            await response.aclose()
            raise httpx.RequestError("alternate client did not verify HTTP/3")
        response.extensions["http_version"] = b"HTTP/3"
        return response

    async def aclose(self) -> None:
        await self.local.aclose()


class AlternateClient:
    def __init__(self, socket: Path, stats: httpx.AsyncClient, port: int):
        self.socket, self.stats, self.port = socket, stats, port

    def pool(self, index: int) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://localhost:{self.port}", trust_env=False,
            transport=AlternateTransport(self.socket, index), timeout=20,
        )

    async def counters(self, count: int) -> dict:
        response = await self.stats.get("/__ae_h3_stats")
        response.raise_for_status()
        rows = response.json()["pools"][:count]
        if len(rows) != count or any(row["last_alpn"] != "h3" for row in rows):
            raise RuntimeError("alternate client did not establish each expected H3 pool")
        return {"connections": [row["dials"] for row in rows],
                "cancelled": [row["cancelled"] for row in rows]}


@asynccontextmanager
async def alternate_client(root: Path, address: str, port: int):
    # The Go process creates this socket only inside the unprivileged client namespace.
    socket = root / "go-http3-client.sock"
    process = await asyncio.create_subprocess_exec(
        "go-h3-alt-client", "--socket", str(socket), "--target", f"https://{address}:{port}",
        "--ca", str(root / "ca.pem"), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(5):
            while not socket.is_socket():
                if process.returncode is not None:
                    raise RuntimeError("alternate H3 client exited before opening its private socket")
                await asyncio.sleep(.025)
        transport = httpx.AsyncHTTPTransport(uds=str(socket), trust_env=False)
        async with httpx.AsyncClient(base_url="http://localhost", transport=transport) as stats:
            yield AlternateClient(socket, stats, port)
    finally:
        if process.returncode is None:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            process.kill()
            await process.wait()
