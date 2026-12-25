"""Run the actual Atrium HTTP transport against the synthetic MCP gateway."""

import argparse
import asyncio
import json
import ssl
from pathlib import Path

import httpx

from atrium.mcp_client import HttpTransport


MCP_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


async def probe(config):
    versions = []
    for version in MCP_VERSIONS:
        transport = HttpTransport({**config, "headers": {**config["headers"], "MCP-Protocol-Version": version}})
        initialized = await transport.send({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {},
                       "clientInfo": {"name": "app-engine-tls-lab", "version": "1"}},
        }, timeout=4)
        assert initialized["result"]["protocolVersion"] == version
        listed = await transport.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, timeout=4)
        assert "tools" in listed["result"]
        versions.append(version)
    unauthenticated = HttpTransport({**config, "headers": {}})
    try:
        await unauthenticated.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}, timeout=4)
    except httpx.HTTPStatusError as error:
        assert error.response.status_code == 401
    else:
        raise AssertionError("gateway accepted a client without its independent bearer")
    return {"transport": "atrium.mcp_client.HttpTransport", "httpx": httpx.__version__,
            "openssl": ssl.OPENSSL_VERSION, "mcp_versions": versions, "missing_bearer": 401}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Disposable MCP configuration file")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(probe(json.loads(args.config.read_text())))))


if __name__ == "__main__":
    main()
