"""Resolve the opt-in standalone lab profile before starting either listener."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

COMPATIBILITY = "compatibility"
HYBRID_REQUIRED = "hybrid-required"


_MCP_PORT = "APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"
_MCP_FILES = {
    "cert": "APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE",
    "key": "APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE",
    "client_cert": "APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE",
}


@dataclass(frozen=True)
class MCPBackhaul:
    host: str
    port: int
    cert: Path
    key: Path
    client_cert: Path


def _port(value: str, *, label: str, minimum: int) -> int:
    try:
        port = int(value)
    except ValueError:
        port = -1
    if not minimum <= port <= 65535:
        raise SystemExit(f"app-engine: invalid {label}")
    return port


def _mcp_backhaul(
    environ: Mapping[str, str], edge_port: int, *, enabled: bool,
    public_origin: bool, mcp_proxy: bool, trust_proxy: bool,
) -> MCPBackhaul | None:
    if not enabled:
        if public_origin or mcp_proxy or trust_proxy:
            raise SystemExit("app-engine: go-lab requires standalone local mode without public or proxy ingress")
        return None
    if not (public_origin and mcp_proxy) or trust_proxy:
        raise SystemExit("app-engine: combined go-lab requires public MCP with trusted proxy headers disabled")
    port = _port(environ.get(_MCP_PORT, ""), label="MCP backhaul port", minimum=1)
    if port == edge_port:
        raise SystemExit("app-engine: MCP backhaul port must differ from the Go edge port")
    host = urlsplit(environ.get("APP_ENGINE_MCP_URL", "").strip()).hostname
    if not host or not host.isascii():
        raise SystemExit("app-engine: combined go-lab requires an ASCII hostname in APP_ENGINE_MCP_URL")
    for name in _MCP_FILES.values():
        if not environ.get(name):
            raise SystemExit(f"app-engine: combined go-lab requires {name}")
    return MCPBackhaul(host=host, port=port, **{
        field: Path(environ[name]).expanduser() for field, name in _MCP_FILES.items()
    })


def resolve_http3_lab(
    environ: Mapping[str, str], *, listen_host: str, asgi_mode: str,
    public_origin: bool, mcp_proxy: bool, trust_proxy: bool,
) -> dict | None:
    profile = environ.get("APP_ENGINE_TRANSPORT_PROFILE", "conventional")
    if profile not in {"conventional", "go-lab"}:
        raise SystemExit("app-engine: APP_ENGINE_TRANSPORT_PROFILE must be conventional or go-lab")
    tls_profile = environ.get("APP_ENGINE_HTTP3_TLS_PROFILE", COMPATIBILITY)
    if tls_profile not in {COMPATIBILITY, HYBRID_REQUIRED}:
        raise SystemExit("app-engine: APP_ENGINE_HTTP3_TLS_PROFILE must be compatibility or hybrid-required")
    udp = _flag(environ, "APP_ENGINE_NATIVE_HTTP3")
    advertise = _flag(environ, "APP_ENGINE_HTTP3_ADVERTISE")
    static = _flag(environ, "APP_ENGINE_HTTP3_STATIC_LAB")
    file_worker = _flag(environ, "APP_ENGINE_HTTP3_STATIC_WORKER")
    if file_worker and not static:
        raise SystemExit("app-engine: the private file worker requires the static lab")
    combined = any(name in environ for name in (_MCP_PORT, *_MCP_FILES.values()))
    if profile == "conventional":
        if udp or advertise or combined or static or tls_profile == HYBRID_REQUIRED:
            raise SystemExit("app-engine: HTTP/3 lab controls require the go-lab profile")
        return None
    if advertise and not udp:
        raise SystemExit("app-engine: HTTP/3 advertisement requires the UDP listener")
    if static and (combined or tls_profile != HYBRID_REQUIRED):
        raise SystemExit("app-engine: static lab requires standalone hybrid-required ingress")
    if listen_host != "127.0.0.1":
        raise SystemExit("app-engine: go-lab requires APP_ENGINE_HOST=127.0.0.1")
    if asgi_mode != "0":
        raise SystemExit("app-engine: go-lab supplies its own authenticated ASGI adapter")
    port = _port(environ.get("APP_ENGINE_PORT", "8770"), label="lab port", minimum=0)
    mcp_backhaul = _mcp_backhaul(
        environ, port, enabled=combined, public_origin=public_origin,
        mcp_proxy=mcp_proxy, trust_proxy=trust_proxy,
    )
    inputs = {
        "edge_binary": "APP_ENGINE_HTTP3_EDGE_BINARY",
        "edge_cert": "APP_ENGINE_HTTP3_CERT_FILE",
        "edge_key": "APP_ENGINE_HTTP3_KEY_FILE",
    }
    for variable in inputs.values():
        if not environ.get(variable):
            raise SystemExit(f"app-engine: go-lab requires {variable}")
    return {
        "listen_host": listen_host, "port": port, "udp": udp, "advertise": advertise, "tls_profile": tls_profile,
        "mcp_backhaul": mcp_backhaul,
        **({"static_lab": True} if static else {}),
        **({"file_worker": True} if file_worker else {}),
        **{key: Path(environ[variable]).expanduser() for key, variable in inputs.items()},
    }


def _flag(environ: Mapping[str, str], name: str) -> bool:
    value = environ.get(name, "0")
    if value not in {"0", "1"}:
        raise SystemExit(f"app-engine: {name} must be 0 or 1")
    return value == "1"
