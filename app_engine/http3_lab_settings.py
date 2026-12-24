"""Resolve the opt-in standalone lab profile before starting either listener."""

from collections.abc import Mapping
from pathlib import Path

COMPATIBILITY = "compatibility"
HYBRID_REQUIRED = "hybrid-required"


def resolve_http3_lab(
    environ: Mapping[str, str], *, listen_host: str, asgi_mode: str, configured_ingress: bool,
) -> dict | None:
    profile = environ.get("APP_ENGINE_TRANSPORT_PROFILE", "conventional")
    if profile not in {"conventional", "go-lab"}:
        raise SystemExit("app-engine: APP_ENGINE_TRANSPORT_PROFILE must be conventional or go-lab")
    tls_profile = environ.get("APP_ENGINE_HTTP3_TLS_PROFILE", COMPATIBILITY)
    if tls_profile not in {COMPATIBILITY, HYBRID_REQUIRED}:
        raise SystemExit("app-engine: APP_ENGINE_HTTP3_TLS_PROFILE must be compatibility or hybrid-required")
    flags = ("APP_ENGINE_NATIVE_HTTP3", "APP_ENGINE_HTTP3_ADVERTISE")
    udp_value, advertise_value = (environ.get(name, "0") for name in flags)
    for name, value in zip(flags, (udp_value, advertise_value), strict=True):
        if value not in {"0", "1"}:
            raise SystemExit(f"app-engine: {name} must be 0 or 1")
    udp, advertise = udp_value == "1", advertise_value == "1"
    if profile == "conventional":
        if udp or advertise or tls_profile == HYBRID_REQUIRED:
            raise SystemExit("app-engine: HTTP/3 lab controls require the go-lab profile")
        return None
    if advertise and not udp:
        raise SystemExit("app-engine: HTTP/3 advertisement requires the UDP listener")
    if listen_host != "127.0.0.1":
        raise SystemExit("app-engine: go-lab requires APP_ENGINE_HOST=127.0.0.1")
    if configured_ingress:
        raise SystemExit("app-engine: go-lab requires standalone local mode without public or proxy ingress")
    if asgi_mode != "0":
        raise SystemExit("app-engine: go-lab supplies its own authenticated ASGI adapter")
    try:
        port = int(environ.get("APP_ENGINE_PORT", "8770"))
    except ValueError as error:
        raise SystemExit("app-engine: invalid lab port") from error
    if not 0 <= port <= 65535:
        raise SystemExit("app-engine: invalid lab port")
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
        **{key: Path(environ[variable]).expanduser() for key, variable in inputs.items()},
    }
