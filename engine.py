#!/usr/bin/env python3
"""app-engine — a minimal, standalone host runtime for Atrium-style apps.

This is the *extracted* app engine: everything an Atrium "app" needs at
runtime, with zero dependency on Atrium itself. Point it at a directory of
apps and it discovers, serves, and runs them.

The host<->app contract it implements (identical to Atrium's):

  GET  /api/apps                 -> discovered app list (launcher metadata)
  GET  /state                    -> {csrf_token, session}   (stub, single-user)
  GET  /api/app-state/{app_id}   -> per-app JSON blob (localStorage replacement)
  PUT  /api/app-state/{app_id}   -> persist per-app JSON blob
  POST /api/app-chat             -> SSE proxy to any OpenAI-compatible LLM
  POST /api/speech               -> one chunk of a reply as WAV (APP_ENGINE_TTS_URL)
  GET  /apps/{file}              -> shared root files (e.g. app-state-bridge.js)
  GET  /apps/{app_id}/{path}     -> app static files, OR reverse-proxy to
                                    the app's `entry_point` backend

Config via env:
  APP_ENGINE_APPS_DIR   directory whose immediate children are apps
                        (each with app.json + index.html, or an entry_point)
  APP_ENGINE_STATE_DIR  where per-app state JSON is stored
                        (default: ~/.config/app-engine/app-state)
  APP_ENGINE_HOST/PORT  bind address (default 127.0.0.1:8770)
  APP_ENGINE_TTS_URL    optional Qwen3-TTS service that reads tutor replies
                        aloud (e.g. http://192.168.1.173:8895); unset uses
                        the browser's own voice. APP_ENGINE_TTS_VOICE picks
                        the preset speaker.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)

from app_engine import manifest as _manifest
from app_engine.app_saves import MAX_SAVE_BYTES, AppSaveStore
from app_engine.assistant import create_assistant_router
from app_engine.atrium_status import AtriumStatusProbe
from app_engine.backend_bindings import binding_fingerprint
from app_engine.chat import ChatRuntime
from app_engine.chat_room import ChatRoom
from app_engine.code_approval import tree_digest
from app_engine.config import ConfigStore
from app_engine.contracts import HostSubject
from app_engine.grounding import (
    InvalidKnowledgePackError,
    KnowledgeBase,
    load_declared_knowledge,
)
from app_engine.host_gate import LocalHostGate, test_host_names
from app_engine.origin_gate import AppOriginGate
from app_engine.listener_gate import LoopbackListenerGate
from app_engine.mailer import (
    Mailer,
    SmtpSettings,
    clean_address,
    invitation_email,
    mailto_link,
)
from app_engine.manifest import ENGINE_VERSION
from app_engine.media_types import asset_media_type
from app_engine.multiplayer_host import MAX_BODY as MULTIPLAYER_MAX_BODY
from app_engine.multiplayer_host import MultiplayerHost, MultiplayerUnavailable
from app_engine.multiplayer_host import failure as multiplayer_failure
from app_engine.ollama import (
    ConfirmationError,
    OllamaManager,
    OllamaOperationError,
    UnmanagedModelError,
)
from app_engine.outbound_tls import OutboundTlsPolicy
from app_engine.proxy_headers import forward_app_headers
from app_engine.public_origin import (
    JOIN_ERROR_PAGE,
    LOCAL_SESSION,
    SESSION_COOKIE,
    Accounts,
    Audit,
    OwnerGate,
    PublicOrigin,
    RemoteApiCors,
    Session,
    SignInLimiter,
    bind_is_allowed,
    clear_session_cookie,
    http_origin,
    invite_link,
    join_page,
    player_sign_in_page,
    set_session_cookie,
    sign_in_page,
    startup_warnings,
)
from app_engine.registry import InvalidRegistryError, ModelRegistry
from app_engine.request_limits import STATIC_DELIVERY, RequestLimits
from app_engine.response_headers import Nosniff
from app_engine.routes import create_app_engine_router
from app_engine.runtime import DefaultAppEngineRuntime, LocalHostAdapter
from app_engine.diagnostics import configured_signals
from app_engine.gateway import _finish_cleanup
from app_engine.search import category_counts, search_apps
from app_engine.speech import SpeechService, SpeechSettings, SpeechUnavailable
from app_engine.store_bridge import StoreBridge
from app_engine.store_routes import create_store_router
from app_engine.app_review import ReviewGate, is_unserved
from app_engine.review_routes import create_review_router
from app_engine.system_probe import SystemProbe

# ── Config ────────────────────────────────────────────────────────────────────

APPS_DIR = Path(os.environ.get("APP_ENGINE_APPS_DIR", "./apps")).expanduser().resolve()
STATE_DIR = Path(
    os.environ.get("APP_ENGINE_STATE_DIR", "~/.config/app-engine/app-state")
).expanduser()
STORE_APPS_DIR = STATE_DIR / "store-apps"


def _close_state_dir(path: Path) -> None:
    """Saves, player hashes and store connections are nobody else's business.

    Other users lose access to the whole tree through its top directory; group
    bits stay, because an isolated runner may share a group with the engine.
    """
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        mode = path.stat().st_mode & 0o777
        if mode & 0o007:
            path.chmod(mode & ~0o007)


_close_state_dir(STATE_DIR)
_app_saves = AppSaveStore(STATE_DIR)
_outbound_tls_file = os.environ.get("APP_ENGINE_OUTBOUND_MTLS_CONFIG", "").strip()
_outbound_tls = (OutboundTlsPolicy.from_file(Path(_outbound_tls_file))
                 if _outbound_tls_file else OutboundTlsPolicy())
_atrium_status_url = os.environ.get("APP_ENGINE_ATRIUM_STATUS_URL", "").strip()
_atrium_status_probe = (AtriumStatusProbe(_atrium_status_url, _outbound_tls)
                        if _atrium_status_url else None)
from app_engine.publisher_trust import PublisherPolicy
_publisher_policy_file = os.environ.get('APP_ENGINE_PUBLISHER_POLICY', '').strip()
_publisher_policy = PublisherPolicy.from_file(Path(_publisher_policy_file)) if _publisher_policy_file else PublisherPolicy()
# App Review: the admission gate every app passes before it is served or installed.
_review_gate = ReviewGate.from_env(STATE_DIR)


def _review_profile(root: Path) -> str:
    """Store-installed apps meet the store profile; local folders the local one."""
    return "store" if Path(root).resolve().parent == STORE_APPS_DIR.resolve() else "local"


def _review_refusal(root: Path, max_age: float = 3.0) -> str | None:
    admitted, report = _review_gate.admit(root, profile=_review_profile(root), max_age=max_age)
    return None if admitted or report is None else "App Review: " + report.summary()


_store_bridge = StoreBridge(STATE_DIR, STORE_APPS_DIR, local_roots=(APPS_DIR,),
                            tls_policy=_outbound_tls,
                            publisher_policy=_publisher_policy,
                            review_gate=_review_gate,
                            public_mode=bool(os.environ.get("APP_ENGINE_PUBLIC_ORIGIN")))
MAX_STATE_BYTES = MAX_SAVE_BYTES
_APP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Browser apps run on per-app ``<id>.localhost`` origins. Unforgeable random
# capabilities provide defense in depth and also authorize app-state calls from
# non-browser clients. Tokens live only for this engine process and never enter
# query strings or server logs.
_app_capabilities: dict[tuple[str, str], str] = {}   # (subject, app) -> capability
_admin_capability = secrets.token_urlsafe(32)

_proxy: httpx.AsyncClient | None = None

# Public-origin mode: apps at <id>.<public host>, owner sign-in required on every
# request, TLS terminated by a loopback proxy. Absent, this is the loopback product.
try:
    _PUBLIC = PublicOrigin.parse(os.environ.get("APP_ENGINE_PUBLIC_ORIGIN"), os.environ.get("APP_ENGINE_APP_ORIGINS"))
except ValueError as _exc:
    raise SystemExit(f"app-engine: {_exc}") from _exc
if (_PUBLIC and _PUBLIC.layout == "same"
        and os.environ.get("APP_ENGINE_TRUST_SAME_ORIGIN_APPS") != "1"):
    raise SystemExit(
        "app-engine: same-origin hosting gives apps launcher privileges; "
        "use subdomain origins, or set APP_ENGINE_TRUST_SAME_ORIGIN_APPS=1 "
        "only for apps you trust with owner access."
    )
_TRUST_PROXY = os.environ.get("APP_ENGINE_TRUST_PROXY", "") in {"1", "true", "yes"}
_MCP_PROXY_SECRET = os.environ.get("APP_ENGINE_MCP_PROXY_SECRET", "")
if _MCP_PROXY_SECRET and len(_MCP_PROXY_SECRET) < 32:
    raise ValueError("APP_ENGINE_MCP_PROXY_SECRET must be at least 32 characters")
_MCP_URL = os.environ.get("APP_ENGINE_MCP_URL", "").strip()
if _PUBLIC and _MCP_PROXY_SECRET:
    parsed_mcp_url = urlparse(_MCP_URL)
    if (parsed_mcp_url.scheme != "https" or not parsed_mcp_url.hostname or
            parsed_mcp_url.port == 0 or
            parsed_mcp_url.path != "/api/mcp" or parsed_mcp_url.username or
            parsed_mcp_url.password or parsed_mcp_url.query or parsed_mcp_url.fragment):
        raise ValueError("APP_ENGINE_MCP_URL must be the dedicated HTTPS /api/mcp gateway URL")


def _is_mtls_request(request: Request) -> bool:
    return (bool(_MCP_PROXY_SECRET) and request.client is not None and
            request.client.host in {"127.0.0.1", "::1", "localhost", "testclient"} and
            secrets.compare_digest(request.headers.get("x-app-engine-mtls-proxy", ""), _MCP_PROXY_SECRET))
_accounts = Accounts.load(STATE_DIR) if _PUBLIC else None
_audit = Audit(STATE_DIR) if _PUBLIC else None
try:
    _mailer = Mailer(SmtpSettings.from_env()) if _PUBLIC else None
except ValueError as _exc:
    raise SystemExit(f"app-engine: {_exc}") from _exc
_SERVER_NAME = os.environ.get("APP_ENGINE_SERVER_NAME", "").strip() or (_PUBLIC.hostname if _PUBLIC else "app-engine")
_chat = ChatRoom(STATE_DIR) if _PUBLIC else None
# A public server hosts only the apps it is meant to: each needs its own name in the certificate,
# and a closed beta should not list what nobody can open. Unset means everything, with a warning.
_PUBLIC_APPS = frozenset(a.strip() for a in os.environ.get("APP_ENGINE_PUBLIC_APPS", "").split(",") if a.strip()) if _PUBLIC else None
_minted_admin_secret = _accounts.ensure_admin_secret(os.environ.get("APP_ENGINE_ADMIN_SECRET")) if _accounts else None
_sign_in_limiter = SignInLimiter()

_assistant_approved_plans: set[str] = set()

_signals = configured_signals(os.environ) if __name__ == "__main__" else None
_runtime_subject = HostSubject("local", "admin")
_runtime_host = LocalHostAdapter(
    apps_roots=(APPS_DIR, STORE_APPS_DIR),
    state_root=STATE_DIR,
    subject=_runtime_subject,
    subject_policy=lambda subject: (
        subject == HostSubject("admin", "admin") or bool(_accounts and any(
            player['id'] == subject.subject_id and subject.role == "player" and not player.get('disabled')
            for player in _accounts.players()))
    ),
    approved_code=lambda app_id: _managed_code_approved(app_id),
    approved_package=lambda fingerprint: _code_approved(fingerprint),
    event_sink=_signals.runtime_event if _signals else None,
)
_app_runtime = DefaultAppEngineRuntime(
    host=_runtime_host,
    subject=_runtime_subject,
    runtime_root=STATE_DIR / "runtime",
    authorize_backend=lambda manifest, url: _legacy_binding_authorized(str(manifest.app_id), manifest.root, url),
    reviewer=lambda manifest, source: _review_refusal(manifest.root),
    max_active_executions_per_app=(
        16 if os.environ.get("APP_ENGINE_TRANSPORT_PROFILE") == "go-lab" else None
    ),
)


async def _close_runtime():
    report = await _app_runtime.close(5.0)
    if _signals is not None:
        _signals.incomplete = len(report.incomplete_launch_ids)
    if report.incomplete_launch_ids:
        raise RuntimeError("App Engine shutdown left managed launches active")


async def _close_services():
    # Preserve dependency order. A failed runtime stop must not strand the
    # other service clients or change an incomplete shutdown to success.
    async with AsyncExitStack() as closes:
        if _speech:
            closes.push_async_callback(_speech.close)
        closes.push_async_callback(_store_bridge.close)
        closes.push_async_callback(_multiplayer.close)
        closes.push_async_callback(_ollama_manager.close)
        if _proxy and not _proxy.is_closed:
            closes.push_async_callback(_proxy.aclose)
        closes.push_async_callback(_close_runtime)
        if _atrium_status_probe is not None:
            closes.push_async_callback(_atrium_status_probe.close)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(
        _app_saves.migrate_legacy, inspect_apps()[0],
        excluded_paths=(Path(_outbound_tls_file),) if _outbound_tls_file else (),
    )
    if _PUBLIC:
        where = f"{_PUBLIC.origin}/apps/<id>/" if _PUBLIC.layout == "same" else f"<id>.{_PUBLIC.host}"
        print(f"app-engine -> public origin {_PUBLIC.origin}; apps at {where}; owner sign-in at {_PUBLIC.origin}/admin", flush=True)
        if _minted_admin_secret:
            print("            Set APP_ENGINE_ADMIN_SECRET through protected service configuration "
                  "and restart before first owner sign-in. Credentials are never printed.", flush=True)
        for note in startup_warnings(os.environ.get("APP_ENGINE_HOST", "127.0.0.1"), _PUBLIC, _TRUST_PROXY):
            print(f"            warning: {note}", flush=True)
        if _PUBLIC_APPS:
            print(f"            Configured public apps ({len(_PUBLIC_APPS)})", flush=True)
        else:
            print("            warning: APP_ENGINE_PUBLIC_APPS is not set, so every app in the collection is listed; each one needs its own name in the certificate.", flush=True)
        _audit.record("engine.start", origin=_PUBLIC.origin, layout=_PUBLIC.layout)
    try:
        await _app_runtime.start()
        if _signals is not None:
            _signals.reaped = _app_runtime.reaped_on_start
            _signals.recovery_attempts = _app_runtime.lifecycle.recovery_attempts
        if _atrium_status_probe is not None:
            _atrium_status_probe.start()
        yield
    finally:
        # A failed or cancelled startup can already own recovered or autostarted work.
        await _finish_cleanup(_close_services())


# No /docs, /redoc or /openapi.json: nothing uses them, and they hand anyone who
# can reach the port a map of every route.
app = FastAPI(title="app-engine", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Innermost, so sign-in is asked for first: a launcher route is answered only on
# the launcher's host name, never on an app's origin, where the app's own script
# could call it with the visitor's session.
app.add_middleware(AppOriginGate,
                   is_launcher=lambda request: _is_launcher_host(request),
                   trusted=lambda request: _is_mtls_request(request))
app.add_middleware(
    RequestLimits,
    timeout_seconds=float(os.environ.get("APP_ENGINE_BODY_TIMEOUT_SECONDS", "10")),
    proxy_bytes=int(os.environ.get("APP_ENGINE_MAX_PROXY_BODY_BYTES", str(8 * 1024 * 1024))),
)
if _PUBLIC:
    app.add_middleware(OwnerGate, accounts=_accounts, enabled=True,
                       mcp_proxy_secret=_MCP_PROXY_SECRET)
    app.add_middleware(RemoteApiCors)
else:
    app.add_middleware(
        LocalHostGate,
        extra=frozenset(h.strip().lower() for h in os.environ.get("APP_ENGINE_ALLOWED_HOSTS", "").split(",") if h.strip()),
        trusted=lambda scope: _is_mtls_request(Request(scope)),
    )
app.add_middleware(LoopbackListenerGate)
app.add_middleware(Nosniff)

# Apps are framed by the launcher; in public mode only by the public launcher,
# locally only by a launcher on this computer, never by some other web page.
_FRAME_ANCESTORS = f"frame-ancestors {_PUBLIC.origin}" if _PUBLIC else (
    # CSP host-sources cannot name an IPv6 literal, so a launcher on [::1] is not listed.
    "frame-ancestors 'self' http://127.0.0.1:* http://localhost:* "
    "https://127.0.0.1:* https://localhost:*"
    + "".join(f" {o}" for o in os.environ.get("APP_ENGINE_FRAME_ANCESTORS", "").split() if o))


def _session(request: Request) -> Session:
    """Who is asking: the gate's session in public-origin mode, the local owner otherwise."""
    if not _PUBLIC:
        return LOCAL_SESSION
    session = request.scope.get("state", {}).get("session")
    if session is None:
        raise HTTPException(401, "sign in required")
    return session


# Players may open apps they were granted and use their sessions; every other host route is the owner's.
_PLAYER_ROUTE = re.compile(r"^/api/app-engine/(?:apps/(?P<app>[a-z0-9][a-z0-9-]*)/open|sessions/[^/]+(?:/.*)?)$")


async def _runtime_authenticate(request: Request) -> HostSubject:
    """Gate the host router by session, then hand the runtime its one subject.

    Each signed-in person keeps their runtime identity. Shared targets still
    share one process; per-user targets, configuration and data remain scoped.
    Code approval belongs to the owner and delegates only the approved content.
    """
    session = _session(request)
    # Apps may load a session's content on their isolated origin. Host controls
    # and process-plan approvals belong to the launcher, never to app frames.
    gateway_request = re.fullmatch(
        r'/api/app-engine/sessions/[^/]+/(?:assets|proxy)/.*', request.url.path
    )
    if gateway_request is None:
        _require_launcher_host(request)
    if request.method == 'POST' and re.fullmatch(
        r'/api/app-engine/plans/[^/]+/approve', request.url.path
    ):
        _require_owner_action(request)
    # Studio create and manifest apply write into the apps folder, and their plan
    # fingerprints are derivable, so a cross-site text/plain post must not reach
    # them. Only POST can be sent cross-site without a CORS preflight, and the
    # admin header forces one too, so those requests are already same-site.
    if (request.method == 'POST' and gateway_request is None
            and 'x-app-engine-admin' not in request.headers):
        _require_json_from_this_site(request)
    match = _PLAYER_ROUTE.match(request.url.path)
    if match and match.group("app") and _PUBLIC_APPS and match.group("app") not in _PUBLIC_APPS:
        raise HTTPException(404)   # not hosted here, for anyone
    if session.role == "player":
        if not match or (match.group("app") and not session.may_open(match.group("app"))):
            raise HTTPException(404)
    return _runtime_subject if session.owner else HostSubject(session.subject_id, session.role)


def _current_app_grant(request: Request, session: Session, app_id: str, *, bearer=False) -> bool:
    """Resolve the same credential again at the handoff, after any input waits."""
    if not _PUBLIC:
        return session == LOCAL_SESSION
    live = (_bearer_session(request) if bearer else
            _accounts.resolve(request.cookies.get(SESSION_COOKIE)))
    return (live is not None and live.subject_id == session.subject_id and live.role == session.role
            and live.may_open(app_id) and (not _PUBLIC_APPS or app_id in _PUBLIC_APPS))


app.include_router(
    create_app_engine_router(
        _app_runtime,
        authenticate=_runtime_authenticate,
        may_rebuild=lambda request: _session(request).role != "player",
        proxy_html_csp=_FRAME_ANCESTORS,
        host_server_headers=True,  # Uvicorn emits Date and Server on both standalone paths.
        record_app_approval=lambda app_id: _record_code_approval(_managed_code_fingerprint(app_id)),
        record_package_approval=lambda fingerprint: _record_code_approval(fingerprint),
        session_principal=lambda request, subject: _session(request).subject_id,
        session_origin=lambda request, app_id: _app_origin(request, app_id),
        authorize_session=lambda request, session: (
            _session(request).may_open(str(session.app_id))
            and (not _PUBLIC_APPS or str(session.app_id) in _PUBLIC_APPS)
        ),
        revalidate_app=(lambda request, app_id: _current_app_grant(request, _session(request), app_id))
        if _PUBLIC else None,
        standing_approval=(lambda fingerprint: _accounts.plan_approved(fingerprint)) if _accounts else None,
        record_approval=(lambda fingerprint: (_accounts.approve_plan(fingerprint), _audit.record("plan.approved", fingerprint=fingerprint))) if _accounts else _assistant_approved_plans.add,
    )
)
_registry = ModelRegistry.load(Path(__file__).parent / "model-registry.json")
_knowledge = KnowledgeBase.load(Path(__file__).parent / "knowledge" / "tutors.json")
_config = ConfigStore(STATE_DIR)
_probe = SystemProbe()
_os_name = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}.get(platform.system(), platform.system().lower())
_ollama_manager = OllamaManager(_registry, _config, os_name=_os_name)
_speech_settings = SpeechSettings.from_env()
_speech = SpeechService(_speech_settings) if _speech_settings else None


def _client() -> httpx.AsyncClient:
    global _proxy
    if _proxy is None or _proxy.is_closed:
        _proxy = httpx.AsyncClient(timeout=30.0, follow_redirects=True)
    return _proxy


# ── Discovery ─────────────────────────────────────────────────────────────────

@dataclass
class App:
    id: str
    label: str
    icon: str
    sandbox: str
    chat_enabled: bool
    chat_system_prompt: str
    chat_knowledge: str
    entry_point: str
    url: str
    # listing metadata (shared manifest v2)
    version: str
    description: str
    categories: list
    author: str
    screenshots: list
    min_engine_version: str
    permissions: list        # requested browser capabilities (mic, camera, …)
    allow: str               # iframe Permissions-Policy string derived from them
    compatible: bool
    warnings: list
    root: str  # filesystem path (not sent to client)
    multiplayer: dict | None = None  # {rules, ai, protocol} when the app plays through the host


class _ManagedOnlyApp(App):
    """A v3 package has no static fallback, including its source files."""


def inspect_apps() -> tuple[dict[str, App], list[dict]]:
    """Scan local and store-installed app roots, preferring local app IDs.

    Returns (apps_by_id, rejected). `rejected` lists folders that look like an
    app but failed validation — surfaced so a malformed manifest is visible
    instead of silently vanishing.
    """
    out: dict[str, App] = {}
    rejected: list[dict] = []
    directories = [d for root in (APPS_DIR, STORE_APPS_DIR) if root.is_dir()
                   for d in sorted(root.iterdir())]
    for d in directories:
        if d.name.startswith(".") or not d.is_dir():
            continue
        manifest = d / "app.json"
        if not manifest.is_file():
            continue
        try:
            m = _manifest.decode_manifest(manifest.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            rejected.append({"dir": d.name, "reason": f"invalid app.json: {exc}"})
            continue
        has_index = (d / "index.html").is_file()
        errors, warnings = _manifest.validate_manifest(m, has_index=has_index, dir_name=d.name)
        if errors:
            rejected.append({"dir": d.name, "reason": "; ".join(errors)})
            continue
        n = _manifest.normalize(m, d.name)
        app_id = n["id"]
        if app_id in out:
            continue
        # Request paths re-check a folder's signature at most every 30 s; the catalog
        # (refreshed off the event loop) and store installs review current files.
        refusal = _review_refusal(d, max_age=30.0)
        if refusal:
            rejected.append({"dir": d.name, "app_id": app_id, "reason": refusal, "review": True})
            continue
        app_type = _ManagedOnlyApp if m.get("manifest_version") == 3 else App
        out[app_id] = app_type(
            id=app_id,
            label=n["label"],
            icon=n["icon"],
            sandbox=n["sandbox"],
            chat_enabled=n["chat_enabled"],
            chat_system_prompt=n["chat_system_prompt"],
            chat_knowledge=n["chat_knowledge"],
            entry_point=n["entry_point"],
            url=f"/apps/{app_id}/",
            version=n["version"],
            description=n["description"],
            categories=n["categories"],
            author=n["author"],
            screenshots=n["screenshots"],
            min_engine_version=n["min_engine_version"],
            permissions=n["permissions"],
            allow=n["allow"],
            compatible=_manifest.is_compatible(n["min_engine_version"], ENGINE_VERSION),
            warnings=warnings,
            root=str(d.resolve()),
            multiplayer=n["multiplayer"],
        )
    return out, rejected


def discover() -> dict[str, App]:
    """Scan APPS_DIR's immediate children for valid apps (app.json); on a public server, only
    the apps it hosts (APP_ENGINE_PUBLIC_APPS)."""
    apps = inspect_apps()[0]
    if _PUBLIC_APPS:
        return {app_id: app for app_id, app in apps.items() if app_id in _PUBLIC_APPS}
    return apps


# ── App-state persistence (localStorage replacement) ──────────────────────────

def _saved_state(session: Session, app_id: str) -> JSONResponse:
    try:
        raw = _app_saves.read(app_id, session.subject_id if session.role == "player" else None)
    except (OSError, ValueError):
        raise HTTPException(409, "app state storage unavailable") from None
    if raw is None:
        return JSONResponse({})
    try:
        return JSONResponse(json.loads(raw))
    except (ValueError, UnicodeError):
        return JSONResponse({})


async def _save_state(session: Session, app_id: str, request: Request, *, bearer=False) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_STATE_BYTES:
        raise HTTPException(413, "state too large")
    try:
        data = json.loads(raw)
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "invalid JSON") from None
    if not isinstance(data, (dict, list)):
        raise HTTPException(400, "state must be object or array")
    if len(encoded) > MAX_STATE_BYTES:
        raise HTTPException(413, "state too large")
    if not _current_app_grant(request, session, app_id, bearer=bearer):
        raise HTTPException(404)
    try:
        _app_saves.write(app_id, encoded, session.subject_id if session.role == "player" else None)
    except (OSError, ValueError):
        raise HTTPException(409, "app state storage unavailable") from None
    return JSONResponse({"ok": True})


def _hostname(request: Request) -> str:
    return (request.url.hostname or "").lower().rstrip(".")


def _app_host_id(request: Request) -> str | None:
    host = _hostname(request)
    # The public authority first: a rehearsal origin such as play.localhost also ends in .localhost.
    candidate = _PUBLIC.app_id_for(host) if _PUBLIC and _PUBLIC.layout == "subdomain" else None
    if candidate is None and host.endswith(".localhost"):
        candidate = host[:-len(".localhost")]
    if candidate is None:
        return None
    return candidate if _APP_ID_RE.fullmatch(candidate) else None


def _served_on_app_origin(request: Request, app_id: str) -> bool:
    """Is this request coming from where the app is allowed to live?"""
    if _PUBLIC and _PUBLIC.layout == "same" and _hostname(request) == _PUBLIC.hostname:
        return True
    return _app_host_id(request) == app_id


def _is_launcher_host(request: Request) -> bool:
    host = _hostname(request)
    if _PUBLIC:
        return host == _PUBLIC.hostname
    return host in {"127.0.0.1", "localhost", "::1"} or host in test_host_names()


def _require_launcher_host(request: Request) -> None:
    if not _is_launcher_host(request):
        raise HTTPException(403, "launcher origin required")
    supplied = request.headers.get("origin")
    expected = _PUBLIC.origin if _PUBLIC else f"{request.url.scheme}://{request.url.netloc}"
    if supplied is not None and (http_origin(supplied) is None or http_origin(supplied) != http_origin(expected)):
        raise HTTPException(403, "launcher origin required")


def _app_origin(request: Request, app_id: str) -> str:
    """Where the launcher must open the app: its public authority, or ``<id>.localhost``."""
    if _PUBLIC:
        return _PUBLIC.app_origin(app_id)
    port = request.url.port
    return f"{request.url.scheme}://{app_id}.localhost" + (f":{port}" if port else "")


def _app_capability(session: Session | str, app_id: str | None = None) -> str:
    """The unguessable capability for (subject, app). ``_app_capability("notes")`` is the local owner's."""
    if isinstance(session, str):
        session, app_id = LOCAL_SESSION, session
    return _app_capabilities.setdefault((session.subject_id, app_id), secrets.token_urlsafe(32))


def _require_app_access(session: Session, app_id: str) -> None:
    """An app a player was not invited to does not exist for them."""
    if not session.may_open(app_id):
        raise HTTPException(404)


def _enforce_app_state_access(request: Request, app_id: str) -> Session:
    session = _session(request)
    _require_app_access(session, app_id)
    supplied = request.headers.get("x-app-state-token", "")
    expected = _app_capability(session, app_id)
    if not _served_on_app_origin(request, app_id) or not secrets.compare_digest(supplied, expected):
        raise HTTPException(403, "app-state capability denied")
    return session


def _deny_app_iframe(request: Request) -> None:
    """Require the launcher-only capability for local-AI mutations."""
    _deny_public_local_ai()
    _require_launcher_host(request)
    supplied = request.headers.get("x-app-engine-admin", "")
    if not _is_launcher_host(request) or not secrets.compare_digest(supplied, _admin_capability):
        raise HTTPException(403, "launcher capability required")


def _deny_public_local_ai() -> None:
    """Local AI never leaves the owner's own computer: a public engine has none."""
    if _PUBLIC:
        raise HTTPException(403, "Local AI is not available in public-origin mode")


@app.get("/api/app-state/{app_id}")
async def get_app_state(app_id: str, request: Request) -> JSONResponse:
    session = _enforce_app_state_access(request, app_id)
    return _saved_state(session, app_id)


@app.put("/api/app-state/{app_id}")
async def put_app_state(app_id: str, request: Request) -> JSONResponse:
    session = _enforce_app_state_access(request, app_id)
    return await _save_state(session, app_id, request)


# ── Multiplayer (host-run room service per app) ───────────────────────────────

def _legacy_binding_authorized(app_id: str, root: Path, url: str) -> bool:
    try:
        fingerprint, _ = binding_fingerprint(app_id, root, url, (int(os.environ.get("APP_ENGINE_PORT", "8770")),))
        return _code_approved(fingerprint)
    except (OSError, ValueError):
        return False


def _backend_plan(app_id: str, request: Request) -> tuple[str, str]:
    app_obj = discover().get(app_id)
    if app_obj is None or not app_obj.entry_point:
        raise HTTPException(404)
    try:
        return binding_fingerprint(app_id, Path(app_obj.root), app_obj.entry_point,
                                   (request.url.port or 80, int(os.environ.get("APP_ENGINE_PORT", "8770"))))
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "This backend binding is not permitted.") from exc


@app.get("/api/backend-plans/{app_id}")
async def backend_plan(app_id: str, request: Request) -> JSONResponse:
    _require_launcher_host(request)
    _require_app_access(_session(request), app_id)
    fingerprint, url = _backend_plan(app_id, request)
    return JSONResponse({"fingerprint": fingerprint, "url": url, "approved": _code_approved(fingerprint)})


@app.post("/api/backend-plans/{app_id}/approve")
async def backend_approve(app_id: str, request: Request) -> JSONResponse:
    _require_owner_action(request)
    payload = await request.json()
    fingerprint, _ = _backend_plan(app_id, request)
    if not isinstance(payload, dict) or payload.get("fingerprint") != fingerprint:
        raise HTTPException(409, "Backend approval is stale.")
    _record_code_approval(fingerprint)
    return JSONResponse({"approved": True})


def _managed_code_approved(app_id: str) -> bool:
    try:
        return _code_approved(_managed_code_fingerprint(app_id))
    except (OSError, ValueError):
        return False


def _managed_code_fingerprint(app_id: str) -> str:
    app_obj = discover().get(app_id)
    if app_obj is None:
        raise ValueError("Unknown app")
    return hashlib.sha256(("managed:" + app_id + tree_digest(Path(app_obj.root))).encode()).hexdigest()


def _code_approved(fingerprint: str) -> bool:
    return _accounts.plan_approved(fingerprint) if _accounts else fingerprint in _assistant_approved_plans


def _record_code_approval(fingerprint: str) -> None:
    if _accounts:
        _accounts.approve_plan(fingerprint)
        _audit.record("code.approved", fingerprint=fingerprint)
    else:
        _assistant_approved_plans.add(fingerprint)


_multiplayer = MultiplayerHost(STATE_DIR, approval_check=_code_approved)


def _multiplayer_reply(status: int, value: dict) -> JSONResponse:
    return JSONResponse(value, status_code=status, headers={"Cache-Control": "no-store"})


def _multiplayer_app(app_id: str) -> App | None:
    app_obj = discover().get(app_id)
    return app_obj if app_obj and app_obj.multiplayer else None


def _multiplayer_plan(app_id: str) -> str:
    app_obj = _multiplayer_app(app_id)
    if app_obj is None:
        raise HTTPException(404)
    try:
        return _multiplayer.preview(app_id, Path(app_obj.root), app_obj.multiplayer)
    except (OSError, ValueError, MultiplayerUnavailable) as exc:
        raise HTTPException(409, "Multiplayer code cannot be approved.") from exc


@app.get("/api/multiplayer-plans/{app_id}")
async def multiplayer_plan(app_id: str, request: Request) -> JSONResponse:
    _require_launcher_host(request)
    _require_app_access(_session(request), app_id)
    fingerprint = _multiplayer_plan(app_id)
    return JSONResponse({"fingerprint": fingerprint, "approved": _code_approved(fingerprint),
                         "execution_class": _multiplayer.isolation_policy.decide("multiplayer", app_id).execution_class})


@app.post("/api/multiplayer-plans/{app_id}/approve")
async def multiplayer_approve(app_id: str, request: Request) -> JSONResponse:
    _require_owner_action(request)
    payload = await request.json()
    fingerprint = _multiplayer_plan(app_id)
    if not isinstance(payload, dict) or payload.get("fingerprint") != fingerprint:
        raise HTTPException(409, "Multiplayer approval is stale.")
    _record_code_approval(fingerprint)
    return JSONResponse({"approved": True})


async def _multiplayer_base(request: Request, app_id: str) -> str | JSONResponse:
    """The app's room service URL, or the JSON error the client should show."""
    _enforce_app_state_access(request, app_id)
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "cross-site multiplayer requests are refused")
    app_obj = _multiplayer_app(app_id)
    if app_obj is None:
        return _multiplayer_reply(503, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", "This app does not play through the host."))
    try:
        return await _multiplayer.ensure(app_id, Path(app_obj.root), app_obj.multiplayer)
    except MultiplayerUnavailable as exc:
        return _multiplayer_reply(503, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", exc.message))


@app.post("/api/app-multiplayer/{app_id}/command")
async def app_multiplayer_command(app_id: str, request: Request) -> JSONResponse:
    """Relay one room command from the app to its room service.

    Same origin and the app-state capability gate it like ``/api/app-state``; the
    seat, tournament or friend credential rides in ``X-App-Multiplayer-Credential``
    and becomes the service's bearer token. Bodies are bounded and must be JSON
    commands (``{"op": ..., ...}``); the service validates everything else.
    """
    _enforce_app_state_access(request, app_id)
    if not re.match(r"^application/json(?:\s*;|$)", request.headers.get("content-type", ""), re.I):
        return _multiplayer_reply(415, multiplayer_failure("INVALID_REQUEST", "Commands require application/json."))
    raw = await request.body()
    if len(raw) > MULTIPLAYER_MAX_BODY:
        return _multiplayer_reply(413, multiplayer_failure("INVALID_REQUEST", "Request is too large."))
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError):
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("op"), str):
        return _multiplayer_reply(400, multiplayer_failure("INVALID_REQUEST", "A command operation is required."))
    base = await _multiplayer_base(request, app_id)
    if isinstance(base, JSONResponse):
        return base
    session = _session(request)
    status, result = await _multiplayer.relay(base, raw, request.headers.get("x-app-multiplayer-credential"), player=session.subject_id if session.role == "player" else None)
    return _multiplayer_reply(status, result)


@app.get("/api/app-multiplayer/{app_id}/health")
async def app_multiplayer_health(app_id: str, request: Request) -> JSONResponse:
    base = await _multiplayer_base(request, app_id)
    if isinstance(base, JSONResponse):
        return base
    status, result = await _multiplayer.health(base)
    if status == 200 and isinstance(result, dict):
        # Who the host already knows this page as, so a game served by a public engine
        # need not ask for a username and password it has no use for.
        session = _session(request)
        result["host"] = {"server": _SERVER_NAME, "public": bool(_PUBLIC), "you": {"name": session.name, "role": session.role}}
    return _multiplayer_reply(status, result)


# ── /state stub (single-user, no auth) ────────────────────────────────────────

@app.get("/state")
async def state(request: Request) -> JSONResponse:
    session = _session(request)
    return JSONResponse(
        {"csrf_token": "", "session": {"username": session.name, "role": session.role}}
    )


# ── Chat proxy (OpenAI-compatible; Ollama by default) ─────────────────────────

def _require_json_from_this_site(request: Request) -> None:
    """A cookie- or address-authenticated POST must be a JSON fetch from this site.

    ``request.json()`` parses any body, so without this a hostile page could send
    the same call as a ``text/plain`` form post, which needs no CORS preflight.
    """
    if not re.match(r"^application/json(?:\s*;|$)", request.headers.get("content-type", ""), re.I):
        raise HTTPException(415, "application/json required")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "cross-site requests are refused")


@app.post("/api/app-chat")
async def app_chat(request: Request):
    _deny_public_local_ai()
    _require_json_from_this_site(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid JSON"}, status_code=400)

    app_id = (body.get("app_id") or "").strip()
    messages = body.get("messages")
    apps = discover()
    if app_id not in apps:
        return JSONResponse({"error": "app not found"}, status_code=404)
    if not apps[app_id].chat_enabled:
        return JSONResponse({"error": "chat not enabled"}, status_code=403)
    if not isinstance(messages, list) or not messages:
        return JSONResponse({"error": "messages required"}, status_code=400)

    async def gen():
        status = await _ollama_manager.status()
        config = _config.load()
        profile = _registry.get_profile(config.selected_profile)
        ready = status.running and profile.model_id in status.installed_model_ids
        knowledge = _knowledge
        if apps[app_id].chat_knowledge:
            try:
                knowledge = await asyncio.to_thread(load_declared_knowledge,
                    Path(apps[app_id].root), apps[app_id].chat_knowledge)
            except InvalidKnowledgePackError:
                yield 'data: ' + json.dumps({'type': 'error', 'code': 'grounding_unavailable',
                    'error': 'The app reference pack could not be safely validated.'}) + '\n\n'
                return
        client = httpx.AsyncClient(base_url=config.ollama_endpoint, timeout=httpx.Timeout(180.0))
        runtime = ChatRuntime(_registry, _config, client, readiness=lambda: ready, knowledge=knowledge)
        try:
            async for event in runtime.stream(app_id, apps[app_id].chat_system_prompt or "You are a helpful tutor.", messages):
                # Preserve the original launcher contract while adding typed error codes.
                if event["type"] == "complete":
                    event = {"type": "done"}
                elif event["type"] == "error":
                    event["error"] = event.get("message", "Local AI failed")
                yield f"data: {json.dumps(event)}\n\n"
        finally:
            await runtime.close()

    return StreamingResponse(gen(), media_type="text/event-stream")


# ── Read-aloud (optional Qwen3-TTS service) ──────────────────────────────────

@app.get("/api/speech/status")
async def speech_status() -> JSONResponse:
    """Which voice the ▶ button uses: the configured service, else the browser's."""
    _deny_public_local_ai()
    if _speech is None:
        return JSONResponse({"engine": "browser", "voices": []})
    return JSONResponse({"engine": "qwen", "voice": _speech.settings.voice, "voices": await _speech.voices()})


@app.post("/api/speech")
async def speech(request: Request) -> Response:
    """One chunk of a reply (at most 500 characters) rendered as WAV."""
    _deny_public_local_ai()
    if _speech is None:
        return JSONResponse({"error": "no voice service configured"}, status_code=404)
    _require_json_from_this_site(request)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    body = body if isinstance(body, dict) else {}
    text, voice = body.get("text"), body.get("voice")
    if not isinstance(text, str) or not text.strip():
        return JSONResponse({"error": "text required"}, status_code=400)
    try:
        audio = await _speech.synthesize(text, voice if isinstance(voice, str) else None)
    except SpeechUnavailable as error:
        return JSONResponse({"error": f"voice service failed: {error}"[:300]}, status_code=502)
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


# ── Local AI setup and model management ──────────────────────────────────────

@app.get("/api/local-ai/status")
async def local_ai_status() -> JSONResponse:
    _deny_public_local_ai()
    config = _config.load()
    capabilities = _probe.inspect(STATE_DIR, config.ollama_endpoint)
    recommendation = _registry.recommend(capabilities)
    status = await _ollama_manager.status()
    selected = _registry.get_profile(config.selected_profile)
    ready = status.running and selected.model_id in status.installed_model_ids
    return JSONResponse({
        "state": "ready" if ready else "setup_required",
        "selected_profile": config.selected_profile,
        "selected_model_id": selected.model_id,
        "recommendation": {
            "profile_id": recommendation.profile.profile_id,
            "model_id": recommendation.profile.model_id,
            "display_name": recommendation.profile.display_name,
            "reason": recommendation.reason,
            "warnings": recommendation.warnings,
            "download_bytes": recommendation.profile.expected_download_bytes,
        },
        "system": asdict(capabilities),
        "ollama": asdict(status),
        "managed_model_ids": config.managed_model_ids,
        "profiles": [asdict(profile) for profile in _registry.profiles],
        "privacy": "Everything stays on this computer.",
    })


@app.put("/api/local-ai/profile")
async def set_local_ai_profile(request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    body = await request.json()
    try:
        profile = _registry.get_profile(str(body.get("profile_id", "")))
    except InvalidRegistryError as exc:
        raise HTTPException(400, str(exc))
    _config.set_profile(profile.profile_id)
    return JSONResponse({"ok": True, "profile_id": profile.profile_id, "model_id": profile.model_id})


@app.get("/api/local-ai/install-plan")
async def local_ai_install_plan() -> JSONResponse:
    _deny_public_local_ai()
    try:
        return JSONResponse(asdict(_ollama_manager.installation_plan()))
    except OllamaOperationError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/local-ai/authorize")
async def authorize_local_ai_install(request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    body = await request.json()
    try:
        token = _ollama_manager.authorize(str(body.get("plan_id", "")))
    except ConfirmationError as exc:
        raise HTTPException(400, str(exc))
    return JSONResponse({"token": token})


@app.post("/api/local-ai/install")
async def install_local_ai(request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    body = await request.json()
    try:
        _ollama_manager.install(str(body.get("plan_id", "")), str(body.get("token", "")))
    except (ConfirmationError, OllamaOperationError) as exc:
        raise HTTPException(400, str(exc))
    return JSONResponse({"ok": True, "message": "Complete the official Ollama installer, then return here."})


@app.post("/api/local-ai/start")
async def start_local_ai(request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    executable = shutil.which("ollama")
    if not executable:
        raise HTTPException(400, "Ollama is not installed")
    subprocess.Popen((executable, "serve"), close_fds=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return JSONResponse({"ok": True})


@app.post("/api/local-ai/pull/{model_id}")
async def pull_local_ai_model(model_id: str, request: Request) -> StreamingResponse:
    _deny_app_iframe(request)
    try:
        _registry.get_model(model_id)
    except InvalidRegistryError as exc:
        raise HTTPException(404, str(exc))

    async def events():
        try:
            async for progress in _ollama_manager.pull(model_id):
                yield f"data: {json.dumps(asdict(progress))}\n\n"
            yield f"data: {json.dumps({'status': 'complete', 'percent': 100})}\n\n"
        except (OllamaOperationError, httpx.HTTPError) as exc:
            yield f"data: {json.dumps({'status': 'error', 'message': str(exc)})}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream")


@app.delete("/api/local-ai/models/{model_id}")
async def remove_local_ai_model(model_id: str, request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    try:
        await _ollama_manager.remove_managed_model(model_id)
    except (UnmanagedModelError, InvalidRegistryError) as exc:
        raise HTTPException(400, str(exc))
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Ollama could not remove the model: {exc}")
    return JSONResponse({"ok": True})


@app.post("/api/local-ai/verify/{model_id}")
async def verify_local_ai_model(model_id: str, request: Request) -> JSONResponse:
    _deny_app_iframe(request)
    try:
        return JSONResponse(asdict(await _ollama_manager.verify(model_id)))
    except InvalidRegistryError as exc:
        raise HTTPException(404, str(exc))
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Local model verification failed: {exc}")


@app.get("/api/local-ai/diagnostics")
async def local_ai_diagnostics() -> JSONResponse:
    _deny_public_local_ai()
    config = _config.load()
    status = await _ollama_manager.status()
    return JSONResponse({
        "app_engine": "local-ai-v1",
        "platform": _os_name,
        "architecture": platform.machine(),
        "selected_profile": config.selected_profile,
        "endpoint": config.ollama_endpoint,
        "ollama_running": status.running,
        "ollama_version": status.version,
        "managed_model_ids": config.managed_model_ids,
    })


# ── Static / entry_point serving ──────────────────────────────────────────────

_SEC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    # An app's page is its author's: inline scripts and styles are normal there, so
    # no script-src. What no app needs is refused: plugins, a <base> or a form
    # pointing at another origin (the engine's own injected <base> is same-origin).
    "Content-Security-Policy": f"object-src 'none'; base-uri 'self'; form-action 'self'; {_FRAME_ANCESTORS}",
}


def _inject_base_href(html: bytes, app_id: str) -> bytes:
    base = f'<base href="/apps/{app_id}/">'.encode()
    m = re.search(rb"(<head\b[^>]*>)", html, re.IGNORECASE)
    if not m:
        return html
    html = html[: m.end()] + base + html[m.end() :]
    attr = re.compile(rb"(\b(?:src|href|action)=[\"'])/(?!/|apps/)([^\"']*)", re.IGNORECASE)
    pref = f"/apps/{app_id}/".encode()
    return attr.sub(lambda x: x.group(1) + pref + x.group(2), html)


@app.api_route("/apps/{filename}", methods=["GET", "HEAD"])
async def shared_file(filename: str, request: Request) -> Response:
    """Serve shared root-level files (e.g. app-state-bridge.js) referenced as
    ``../file.js`` from inside an app iframe."""
    if "." not in filename or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(404)
    candidate = (APPS_DIR / filename).resolve()
    try:
        candidate.relative_to(APPS_DIR)
    except ValueError:
        raise HTTPException(404)
    if candidate.is_file():
        return FileResponse(candidate, media_type=asset_media_type(candidate),
                        headers=_SEC_HEADERS)
    raise HTTPException(404)


async def _proxy_entry_point(app_obj: App, path: str, request: Request) -> Response:
    fingerprint, pinned = _backend_plan(app_obj.id, request)
    if not _code_approved(fingerprint):
        raise HTTPException(403, "The owner must approve this backend binding in the launcher.")
    target = pinned.rstrip("/") + "/" + path
    headers = dict(forward_app_headers(
        (k, v) for k, v in request.headers.items()
        if k.lower() not in ("host", "content-length", "transfer-encoding")
    ))
    try:
        resp = await _client().request(
            request.method, target, headers=headers,
            content=await request.body(), params=dict(request.query_params),
            follow_redirects=False,
        )
    except httpx.HTTPError:
        raise HTTPException(502, "entry_point unreachable")
    ctype = resp.headers.get("content-type", "")
    content = resp.content
    if "text/html" in ctype:
        content = _inject_base_href(content, app_obj.id)
    skip = {"transfer-encoding", "content-encoding", "content-length", "connection"}
    hdrs = {k: v for k, v in resp.headers.items() if k.lower() not in skip}
    # A backend that sends its own policy keeps it; one that sends none gets the app-page one.
    if "text/html" in ctype and "content-security-policy" not in resp.headers:
        hdrs["Content-Security-Policy"] = _SEC_HEADERS["Content-Security-Policy"]
    return Response(content, status_code=resp.status_code, headers=hdrs, media_type=ctype)


@app.api_route("/apps/{app_id}/", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
@app.api_route("/apps/{app_id}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
async def serve_app(app_id: str, request: Request, path: str = "") -> Response:
    _require_app_access(_session(request), app_id)
    apps = discover()
    app_obj = apps.get(app_id)
    if not app_obj or isinstance(app_obj, _ManagedOnlyApp):
        raise HTTPException(404)
    if not _served_on_app_origin(request, app_id):
        raise HTTPException(403, "app must be opened on its isolated origin")

    # This hint comes only from private ingress. Always repeat the normal
    # access, discovery and origin checks, including on a reused connection.
    delivery = request.scope.get(STATIC_DELIVERY)
    if delivery is not None and delivery.reused and (_PUBLIC or app_obj.entry_point):
        raise HTTPException(412, "static response no longer available")

    # entry_point apps: reverse-proxy everything to their own backend.
    if app_obj.entry_point:
        return await _proxy_entry_point(app_obj, path, request)

    safe = Path(path) if path else Path("index.html")
    if ".." in safe.parts or safe.is_absolute() or is_unserved(safe):
        raise HTTPException(404)   # App Review skips these folders, so they are never served
    root = Path(app_obj.root).resolve()
    full = (root / safe).resolve()
    try:
        full.relative_to(root)
    except ValueError:
        raise HTTPException(404)
    if full.is_dir():
        full = full / "index.html"
    if not full.is_file():
        raise HTTPException(404)
    direct_file = full == root / safe
    if delivery is not None and delivery.reused and not direct_file:
        raise HTTPException(412, "static response no longer available")
    confirmed = delivery is not None and not _PUBLIC and direct_file
    factory = delivery.file_response if confirmed and delivery.file_response is not None else FileResponse
    response = factory(full, media_type=asset_media_type(full), headers=_SEC_HEADERS)
    if confirmed:
        delivery.confirmed = True
    return response


# ── Launcher UI ───────────────────────────────────────────────────────────────

def _app_listing(discovered: dict[str, App] | None = None) -> list[dict]:
    """Discovered apps merged with managed catalog targets, without URLs."""
    discovered = discover() if discovered is None else discovered
    listing = {a.id: asdict(a) for a in discovered.values()}
    for item in _app_runtime.catalog.snapshot(_app_runtime.catalog_key).apps:
        manifest = item.manifest
        target = next(t for t in manifest.targets if t.target_id == manifest.default_target)
        if target.runtime is None:
            continue
        listing[str(manifest.app_id)] = {
            **listing.get(str(manifest.app_id), {}),
            "id": str(manifest.app_id), "label": manifest.label, "icon": manifest.icon,
            "version": manifest.metadata.version, "description": manifest.metadata.description,
            "categories": list(manifest.metadata.categories), "author": manifest.metadata.author,
            "sandbox": manifest.browser.sandbox, "allow": manifest.browser.allow,
            "permissions": list(manifest.browser.permissions), "compatible": item.compatible,
            "engine_managed": True,
        }
    apps = list(listing.values())
    for a in apps:
        a.pop("root", None)
    return apps


@app.get("/api/apps")
async def api_apps(
    request: Request, q: str = "", category: list[str] = Query(default=[]),
) -> JSONResponse:
    """Launcher app list. ``q`` and ``category`` filter it and rank by relevance."""
    _require_launcher_host(request)
    session = _session(request)
    discovered = discover()   # one scan of the apps folder per request, not one per app
    apps = [a for a in search_apps(_app_listing(discovered), q, category) if session.may_open(a["id"])]
    for a in apps:
        a["url"] = f"{_app_origin(request, a['id'])}/apps/{a['id']}/#atrium_state_token={_app_capability(session, a['id'])}"
        if _PUBLIC:
            a["chat_enabled"] = False   # Local AI is not served publicly
        app_obj = discovered.get(a["id"])
        a["servers"] = list((app_obj.multiplayer or {}).get("servers", [])) if app_obj else []
    return JSONResponse(apps)


@app.get("/api/apps/categories")
async def api_app_categories(request: Request) -> JSONResponse:
    """Category vocabulary with per-category app counts, for the filter control."""
    _require_launcher_host(request)
    session = _session(request)
    return JSONResponse(category_counts([a for a in _app_listing() if session.may_open(a["id"])]))


@app.get("/api/engine")
async def api_engine() -> JSONResponse:
    """Engine identity + version, so apps and the launcher can gate on it."""
    return JSONResponse({"name": "app-engine", "version": ENGINE_VERSION})


@app.get("/api/apps/rejected")
async def api_apps_rejected(request: Request) -> JSONResponse:
    """Folders that look like an app but failed manifest validation.

    Surfaces malformed manifests for developers instead of silently dropping
    them. Empty in normal operation.
    """
    _require_owner(request)
    accepted = {item.manifest.root.resolve() for item in
                _app_runtime.catalog.snapshot(_app_runtime.catalog_key).apps}
    return JSONResponse([item for item in inspect_apps()[1]
                         if (APPS_DIR / item["dir"]).resolve() not in accepted])


_LAUNCHER_CSP = ("default-src 'self'; script-src 'self' 'nonce-{nonce}'; script-src-attr 'none'; "
                 "style-src 'self' 'nonce-{nonce}'; style-src-attr 'none'; img-src 'self' data: blob: http: https:; "
                 "media-src 'self' blob: data:; connect-src 'self' http: https:; frame-src http: https:; "
                 "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
_LAUNCHER_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "no-referrer"}


@app.get("/", response_class=HTMLResponse)
async def launcher(request: Request) -> HTMLResponse:
    _require_launcher_host(request)
    session = _session(request)
    html = (Path(__file__).parent / "launcher.html").read_text(encoding="utf-8")
    # A player's page never carries the owner's capability: it cannot approve, install or configure.
    html = html.replace("__APP_ENGINE_ADMIN_CAPABILITY__", _admin_capability if session.owner else "")
    html = html.replace("__APP_ENGINE_STORES_AVAILABLE__", "true" if _stores_available() else "false")
    html = html.replace("__APP_ENGINE_ROLE__", "player" if session.role == "player" else ("owner" if _PUBLIC else "local"))
    html = html.replace("__APP_ENGINE_USER__", session.name.replace("<", "").replace(">", "").replace("'", ""))
    # The launcher holds the owner's capability, so only its own scripts and styles
    # load: the inline script block and the inline stylesheet carry this response's
    # nonce, everything else is 'self'. No style attribute is allowed in the markup;
    # the page's own scripts still style elements through the DOM.
    nonce = secrets.token_urlsafe(18)
    html = html.replace("<script>", f'<script nonce="{nonce}">').replace("<style>", f'<style nonce="{nonce}">')
    return HTMLResponse(html, headers={**_LAUNCHER_HEADERS,
                                       "Content-Security-Policy": _LAUNCHER_CSP.format(nonce=nonce)})


# ── Owner sign-in and players (public-origin mode only) ───────────────────────

def _require_public() -> None:
    if not _PUBLIC:
        raise HTTPException(404)


def _require_owner(request: Request) -> Session:
    session = _session(request)
    if not session.owner:
        raise HTTPException(404)
    _require_launcher_host(request)
    return session


def _require_owner_action(request: Request) -> Session:
    """A mutation from the owner's launcher: session cookie plus the launcher capability."""
    session = _require_owner(request)
    supplied = request.headers.get("x-app-engine-admin", "")
    if not _is_launcher_host(request) or not secrets.compare_digest(supplied, _admin_capability):
        raise HTTPException(403, "launcher capability required")
    return session


_NO_STORE = {"Cache-Control": "no-store", "Content-Security-Policy": "frame-ancestors 'none'"}


@app.get("/api/app-engine/atrium-status")
async def atrium_status(request: Request) -> JSONResponse:
    _require_owner_action(request)
    if _atrium_status_probe is None:
        raise HTTPException(404)
    return JSONResponse(_atrium_status_probe.last, headers=_NO_STORE)


def _stores_available() -> bool:
    return not (_PUBLIC and _PUBLIC.layout == "same")


app.include_router(create_store_router(
    _store_bridge, _app_runtime,
    require_owner=_require_owner,
    require_owner_action=_require_owner_action,
    is_launcher_host=_is_launcher_host,
    admin_capability=_admin_capability,
    available=_stores_available,
))


def _review_roots():
    for root in (APPS_DIR, STORE_APPS_DIR):
        if root.is_dir():
            for d in sorted(root.iterdir()):
                if d.is_dir() and not d.name.startswith(".") and (d / "app.json").is_file():
                    yield d, _review_profile(d)


async def _review_changed() -> None:
    await _app_runtime.catalog.configure(_app_runtime.catalog_key,
                                         await _app_runtime.host.sources(_app_runtime.subject))


app.include_router(create_review_router(
    _review_gate,
    app_roots=_review_roots,
    on_change=_review_changed,
    require_owner=_require_owner,
    require_owner_action=_require_owner_action,
    is_launcher_host=_is_launcher_host,
    admin_capability=_admin_capability,
))


app.include_router(create_assistant_router(
    _app_runtime, STATE_DIR,
    require_owner_action=_require_owner_action,
    is_launcher_host=_is_launcher_host,
    available=not bool(_PUBLIC) or bool(_MCP_PROXY_SECRET),
    approved=lambda fingerprint: fingerprint in _assistant_approved_plans,
    is_mtls_request=_is_mtls_request,
    public_requires_mtls=bool(_PUBLIC),
    mcp_url=_MCP_URL,
))


@app.get("/join/{code}")
async def join(code: str, request: Request) -> Response:
    """A one-time invitation link: the player chooses a password, then is signed in here."""
    _require_public()
    _require_launcher_host(request)
    player = _accounts.invited_player(code)
    if player is None:
        return HTMLResponse(JOIN_ERROR_PAGE, status_code=404, headers=_NO_STORE)
    return HTMLResponse(join_page(code, player["username"]), headers=_NO_STORE)


@app.post("/join/{code}")
async def join_submit(code: str, request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    player = _accounts.invited_player(code)
    if player is None:
        return HTMLResponse(JOIN_ERROR_PAGE, status_code=404, headers=_NO_STORE)
    form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    password, confirm = (form.get("password") or [""])[0], (form.get("confirm") or [""])[0]
    if password != confirm:
        return HTMLResponse(join_page(code, player["username"], "The two passwords differ."), status_code=400, headers=_NO_STORE)
    try:
        redeemed = _accounts.redeem_invite(code, password)
    except ValueError as exc:
        return HTMLResponse(join_page(code, player["username"], str(exc)), status_code=400, headers=_NO_STORE)
    if redeemed is None:
        return HTMLResponse(JOIN_ERROR_PAGE, status_code=404, headers=_NO_STORE)
    session, token = redeemed
    _audit.record("player.joined", player=session.subject_id, username=session.username, address=request.client.host if request.client else "")
    response = RedirectResponse("/", status_code=303)
    set_session_cookie(response, token, _PUBLIC)
    return response


@app.get("/sign-in", response_class=HTMLResponse)
async def player_sign_in(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    if request.scope.get("state", {}).get("session"):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(player_sign_in_page(), headers=_NO_STORE)


@app.post("/sign-in")
async def player_sign_in_submit(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    address = request.client.host if request.client else ""
    if not _sign_in_limiter.allow(address):
        return HTMLResponse(player_sign_in_page("Too many attempts. Wait a minute."), status_code=429, headers=_NO_STORE)
    form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    username = (form.get("username") or [""])[0]
    signed = _accounts.sign_in_player(username, (form.get("password") or [""])[0])
    if signed is None:
        _audit.record("player.sign_in.failed", username=username[:40], address=address, via="browser")
        return HTMLResponse(player_sign_in_page("That username or password is not right."), status_code=403, headers=_NO_STORE)
    _audit.record("player.sign_in", player=signed[0].subject_id, username=signed[0].username, address=address, via="browser")
    response = RedirectResponse("/", status_code=303)
    set_session_cookie(response, signed[1], _PUBLIC)
    return response


@app.post("/sign-out")
async def player_sign_out(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    _accounts.revoke_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/sign-in", status_code=303)
    clear_session_cookie(response, _PUBLIC)
    return response


# ── Server chat: one channel for everyone signed in, from the launcher here or elsewhere ──

def _chat_read(session: Session, request: Request) -> JSONResponse:
    _chat.touch(session.subject_id, session.name, session.role)
    try:
        after = int(request.query_params.get("after", "0"))
    except ValueError:
        after = 0
    return JSONResponse({"ok": True, "server": _SERVER_NAME, "you": {"id": session.subject_id, "name": session.name, "role": session.role}, "messages": _chat.since(after), "online": _chat.online()}, headers={"Cache-Control": "no-store"})


async def _chat_post(session: Session, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = None
    try:
        message = _chat.post(session.subject_id, session.name, session.role, body.get("text") if isinstance(body, dict) else None)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": {"code": "INVALID_REQUEST", "message": str(exc)}}, status_code=400)
    except PermissionError as exc:
        return JSONResponse({"ok": False, "error": {"code": "RATE_LIMITED", "message": str(exc)}}, status_code=429, headers={"Retry-After": "2"})
    return JSONResponse({"ok": True, "message": message})


@app.get("/api/chat")
async def chat_read(request: Request) -> JSONResponse:
    _require_public()
    _require_launcher_host(request)
    return _chat_read(_session(request), request)


@app.post("/api/chat")
async def chat_post(request: Request) -> JSONResponse:
    _require_public()
    _require_launcher_host(request)
    _require_json_from_this_site(request)
    return await _chat_post(_session(request), request)


@app.get("/api/players/chat")
async def api_player_chat_read(request: Request) -> JSONResponse:
    return _chat_read(_bearer_session(request), request)


@app.post("/api/players/chat")
async def api_player_chat_post(request: Request) -> JSONResponse:
    return await _chat_post(_bearer_session(request), request)


# ── Remote player API: game clients on other machines, bearer tokens, CORS-open ──

def _bearer_session(request: Request) -> Session:
    """The player behind ``Authorization: Bearer``; never a cookie, so a foreign page cannot ride along."""
    _require_public()
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    session = _accounts.resolve(token) if token else None
    if session is None:
        raise HTTPException(401, "sign in with a username and password")
    return session


def _player_json(session: Session) -> dict:
    return {"id": session.subject_id, "username": session.username, "name": session.name, "apps": list(session.apps or [])}


@app.post("/api/players/sign-in")
async def api_player_sign_in(request: Request) -> JSONResponse:
    """Username + password to a bearer token. The standard way a game connects to a server."""
    _require_public()
    address = request.client.host if request.client else ""
    if not _sign_in_limiter.allow(address):
        return JSONResponse({"ok": False, "error": {"code": "RATE_LIMITED", "message": "Too many attempts. Wait a minute."}}, status_code=429)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": {"code": "INVALID_REQUEST", "message": "Send a JSON object with username and password."}}, status_code=400)
    signed = _accounts.sign_in_player(str(body.get("username", "")), body.get("password", ""))
    if signed is None:
        _audit.record("player.sign_in.failed", username=str(body.get("username", ""))[:40], address=address, via="api")
        return JSONResponse({"ok": False, "error": {"code": "AUTH_REQUIRED", "message": "That username or password is not right."}}, status_code=403)
    session, token = signed
    _audit.record("player.sign_in", player=session.subject_id, username=session.username, address=address, via="api")
    return JSONResponse({"ok": True, "token": token, "player": _player_json(session), "server": {"name": "app-engine", "origin": _PUBLIC.origin, "version": ENGINE_VERSION}})


@app.get("/api/players/me")
async def api_player_me(request: Request) -> JSONResponse:
    session = _bearer_session(request)
    return JSONResponse({"ok": True, "player": _player_json(session)})


@app.post("/api/players/sign-out")
async def api_player_sign_out(request: Request) -> JSONResponse:
    _bearer_session(request)
    _accounts.revoke_session(request.headers.get("authorization", "")[7:].strip())
    return JSONResponse({"ok": True})


@app.get("/api/players/state/{app_id}")
async def api_player_state_get(app_id: str, request: Request) -> JSONResponse:
    """The player's save for an app, readable from their own game elsewhere (bearer token)."""
    session = _bearer_session(request)
    if not _APP_ID_RE.match(app_id) or not session.may_open(app_id):
        raise HTTPException(404)
    return _saved_state(session, app_id)


@app.put("/api/players/state/{app_id}")
async def api_player_state_put(app_id: str, request: Request) -> JSONResponse:
    session = _bearer_session(request)
    if not _APP_ID_RE.match(app_id) or not session.may_open(app_id):
        raise HTTPException(404)
    return await _save_state(session, app_id, request, bearer=True)


async def _remote_multiplayer_base(request: Request, app_id: str) -> str | JSONResponse:
    session = _bearer_session(request)
    if not session.may_open(app_id):
        return _multiplayer_reply(404, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", "You are not signed up for this game on this server."))
    app_obj = _multiplayer_app(app_id)
    if app_obj is None:
        return _multiplayer_reply(503, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", "This server does not host that game."))
    try:
        return await _multiplayer.ensure(app_id, Path(app_obj.root), app_obj.multiplayer)
    except MultiplayerUnavailable as exc:
        return _multiplayer_reply(503, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", exc.message))


@app.post("/api/players/{app_id}/command")
async def api_player_command(app_id: str, request: Request) -> JSONResponse:
    """A room command from a signed-in player's own game client, anywhere on the internet."""
    session = _bearer_session(request)
    if not _APP_ID_RE.fullmatch(app_id):
        raise HTTPException(404)
    if not session.may_open(app_id):
        return _multiplayer_reply(404, multiplayer_failure("MULTIPLAYER_UNAVAILABLE", "You are not signed up for this game on this server."))
    raw = await request.body()
    if len(raw) > MULTIPLAYER_MAX_BODY:
        return _multiplayer_reply(413, multiplayer_failure("INVALID_REQUEST", "Request is too large."))
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError):
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("op"), str):
        return _multiplayer_reply(400, multiplayer_failure("INVALID_REQUEST", "A command operation is required."))
    base = await _remote_multiplayer_base(request, app_id)
    if isinstance(base, JSONResponse):
        return base
    session = _bearer_session(request)
    status, result = await _multiplayer.relay(base, raw, request.headers.get("x-app-multiplayer-credential"), player=session.subject_id)
    return _multiplayer_reply(status, result)


@app.get("/api/players/{app_id}/health")
async def api_player_health(app_id: str, request: Request) -> JSONResponse:
    if not _APP_ID_RE.match(app_id):
        raise HTTPException(404)
    base = await _remote_multiplayer_base(request, app_id)
    if isinstance(base, JSONResponse):
        return base
    status, result = await _multiplayer.health(base)
    if status == 200 and isinstance(result, dict):
        # Who the host already knows this page as, so a game served by a public engine
        # need not ask for a username and password it has no use for.
        # Bearer, never the cookie: a remote game client has none.
        session = _bearer_session(request)
        result["host"] = {"server": _SERVER_NAME, "public": bool(_PUBLIC), "you": {"name": session.name, "role": session.role}}
    return _multiplayer_reply(status, result)


@app.get("/admin/players")
async def admin_players(request: Request) -> JSONResponse:
    _require_public()
    _require_owner(request)
    return JSONResponse({"players": _accounts.players(), "apps": sorted(discover())})


@app.post("/admin/players")
async def admin_players_create(request: Request) -> JSONResponse:
    _require_public()
    _require_owner_action(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("expected an object")
        unknown = [a for a in body.get("apps", []) if isinstance(a, str) and a not in discover()]
        if unknown:
            raise ValueError(f"unknown app: {', '.join(unknown)}")
        player, code = _accounts.create_player(str(body.get("username", "")), body.get("apps", []), body.get("name"))
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    _audit.record("player.invited", player=player["id"], username=player["username"], apps=player["apps"])
    return JSONResponse({"player": player, "invite": invite_link(_PUBLIC, code)}, status_code=201)


@app.post("/admin/players/{player_id}/invite")
async def admin_players_invite(player_id: str, request: Request) -> JSONResponse:
    _require_public()
    _require_owner_action(request)
    code = _accounts.regenerate_invite(player_id)
    if code is None:
        raise HTTPException(404, "player not found")
    _audit.record("player.reinvited", player=player_id)
    return JSONResponse({"invite": invite_link(_PUBLIC, code)})


@app.post("/admin/players/{player_id}/email")
async def admin_players_email(player_id: str, request: Request) -> JSONResponse:
    """Mint a fresh invitation and email it — or hand back the draft for the owner's own mail
    program when the server has no SMTP. Owner only; metered; audited."""
    _require_public()
    _require_owner_action(request)
    try:
        body = await request.json()
    except Exception:
        body = None
    to = clean_address(body.get("to")) if isinstance(body, dict) else None
    if not to:
        raise HTTPException(400, "give one plain email address")
    player = next((p for p in _accounts.players() if p["id"] == player_id), None)
    if player is None:
        raise HTTPException(404, "player not found")
    game_ids = [a for a in player["apps"] if a in discover()]
    game = ", ".join(discover()[a].label for a in game_ids) or "the game"
    inviter = str(body.get("from_name") or "").strip()[:60] or "Your friend"
    if _mailer.configured:
        refusal = _mailer.budget.reason_to_refuse(to)
        if refusal:
            _audit.record("invitation.email.refused", player=player_id, to=to, reason=refusal)
            return JSONResponse({"detail": refusal}, status_code=429, headers={"Retry-After": "3600"})
    code = _accounts.regenerate_invite(player_id)
    link = invite_link(_PUBLIC, code)
    subject, text = invitation_email(server_name=_SERVER_NAME, origin=_PUBLIC.origin, username=player["username"], link=link, game=game, inviter=inviter)
    if not _mailer.configured:
        _audit.record("invitation.email.drafted", player=player_id, to=to)
        return JSONResponse({"sent": False, "to": to, "subject": subject, "body": text, "mailto": mailto_link(to, subject, text)})
    try:
        await _mailer.send(to, subject, text, _SERVER_NAME)
    except PermissionError as exc:
        _audit.record("invitation.email.refused", player=player_id, to=to, reason=str(exc))
        return JSONResponse({"detail": str(exc)}, status_code=429, headers={"Retry-After": "3600"})
    except Exception as exc:  # smtplib and socket errors: report, never crash
        _audit.record("invitation.email.failed", player=player_id, to=to, error=type(exc).__name__)
        return JSONResponse({"detail": f"The mail server refused the message ({type(exc).__name__}). The invitation link is still valid: {link}", "mailto": mailto_link(to, subject, text)}, status_code=502)
    _audit.record("invitation.email.sent", player=player_id, to=to)
    return JSONResponse({"sent": True, "to": to, "subject": subject})


@app.post("/admin/players/{player_id}")
async def admin_players_update(player_id: str, request: Request) -> JSONResponse:
    _require_public()
    _require_owner_action(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("expected an object")
        apps = body.get("apps")
        if apps is not None:
            unknown = [a for a in apps if isinstance(a, str) and a not in discover()]
            if unknown:
                raise ValueError(f"unknown app: {', '.join(unknown)}")
        player = _accounts.update_player(player_id, disabled=body.get("disabled"), apps=apps, name=body.get("name"))
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if player is None:
        raise HTTPException(404, "player not found")
    _audit.record("player.updated", player=player_id, disabled=player["disabled"], apps=player["apps"])
    return JSONResponse({"player": player})


@app.delete("/admin/players/{player_id}", status_code=204)
async def admin_players_delete(player_id: str, request: Request) -> Response:
    _require_public()
    _require_owner_action(request)
    if not _accounts.remove_player(player_id):
        raise HTTPException(404, "player not found")
    _audit.record("player.removed", player=player_id)
    return Response(status_code=204)


@app.get("/admin", response_class=HTMLResponse)
async def admin_sign_in(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    if request.scope.get("state", {}).get("session"):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(sign_in_page(), headers={"Content-Security-Policy": "frame-ancestors 'none'", "Cache-Control": "no-store"})


@app.post("/admin/sign-in")
async def admin_sign_in_submit(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    address = request.client.host if request.client else ""
    if not _sign_in_limiter.allow(address):
        return HTMLResponse(sign_in_page("Too many attempts. Wait a minute."), status_code=429)
    form = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    secret = (form.get("secret") or [""])[0]
    token = _accounts.sign_in_admin(secret)
    if token is None:
        _audit.record("owner.sign_in.failed", address=address)
        return HTMLResponse(sign_in_page("That secret is not right."), status_code=403)
    _audit.record("owner.sign_in", address=address)
    response = RedirectResponse("/", status_code=303)
    set_session_cookie(response, token, _PUBLIC)
    return response


@app.post("/admin/sign-out")
async def admin_sign_out(request: Request) -> Response:
    _require_public()
    _require_launcher_host(request)
    _accounts.revoke_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/admin", status_code=303)
    clear_session_cookie(response, _PUBLIC)
    return response


if __name__ == "__main__":
    bind_host = os.environ.get("APP_ENGINE_HOST", "127.0.0.1")
    refusal = bind_is_allowed(bind_host, _PUBLIC, _accounts)
    if refusal:
        raise SystemExit(f"app-engine: {refusal}")
    asgi_mode = os.environ.get("APP_ENGINE_ASGI_ADAPTER", "0")
    if asgi_mode not in {"0", "1"}:
        raise SystemExit("app-engine: APP_ENGINE_ASGI_ADAPTER must be 0 or 1")
    from app_engine.http3_lab_settings import resolve_http3_lab

    lab = resolve_http3_lab(
        os.environ, listen_host=bind_host, asgi_mode=asgi_mode,
        public_origin=bool(_PUBLIC), mcp_proxy=bool(_MCP_PROXY_SECRET), trust_proxy=_TRUST_PROXY,
    )
    serving_app = app
    if _signals is not None:
        if lab is not None:
            lab["diagnostics"] = _signals
        else:
            serving_app = _signals.wrap(app, "asgi" if asgi_mode == "1" else "direct")
    if asgi_mode == "1":
        from app_engine.transport import wrap_asgi

        serving_app = wrap_asgi(serving_app)
        print("app-engine -> ASGI adapter enabled", flush=True)
    print(f"app-engine -> apps from {APPS_DIR}")
    print(f"            state in {STATE_DIR}")
    print(f"            Local AI at {_config.load().ollama_endpoint} ({_config.load().selected_profile})")
    if lab is not None:
        from app_engine.http3_lab import run_lab

        run_lab(serving_app, **lab)
    else:
        from app_engine.transport_logging import access_log_config

        uvicorn.run(
            serving_app,
            log_config=access_log_config(),
            host=bind_host,
            port=int(os.environ.get("APP_ENGINE_PORT", "8770")),
            # A loopback reverse proxy may report the real scheme and client; nobody else.
            proxy_headers=_TRUST_PROXY,
            forwarded_allow_ips="127.0.0.1,::1" if _TRUST_PROXY else None,
            # An open stream (events, a proxied app response) must not hold the
            # lifespan shutdown back until the service manager kills the engine:
            # that shutdown is what stops the app servers.
            timeout_graceful_shutdown=3,
        )
