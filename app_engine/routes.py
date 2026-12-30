"""Reusable FastAPI routes for an embedded app-engine runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from .contracts import (
    AppEngineError,
    AppId,
    ApprovalReceipt,
    AppSession,
    AppSessionId,
    AssetRequest,
    ConfigurationValue,
    CreateProjectRequest,
    HostSubject,
    InstanceId,
    LaunchId,
    LaunchPlan,
    LaunchRequest,
    ManifestChange,
    OpenAppRequest,
    PlanFingerprint,
    ProxyRequest,
    StopReason,
    TargetId,
)
from .gateway import _finish_cleanup
from .lifecycle import AppCapacityError
from .managed_execution import GrantedPlan
from .public_origin import http_origin
from .request_limits import MANAGED_PROXY_ADMISSION
from .response_headers import nonce_page, proxied_defaults
from .runtime import DefaultAppEngineRuntime
from .search import category_counts, search_apps

Authenticate = Callable[[], HostSubject | Awaitable[HostSubject]]


class _ProxyStreamingResponse(StreamingResponse):
    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A send can fail before iteration starts or while a chunk is held.
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                await close()


def _streaming_proxy_response(
    result, html_csp: str | None = None, *, host_server_headers: bool = False
) -> StreamingResponse:
    """Build a streaming response without collapsing repeated HTTP headers.

    A host that supplies Date and Server owns those two fields. Preserve
    repeated application fields. Add nosniff and the HTML framing policy
    only where the backend sent none.
    """
    response = _ProxyStreamingResponse(result.body, status_code=result.status_code)
    response.raw_headers = proxied_defaults([
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in result.headers
        if not host_server_headers or name.lower() not in ("date", "server")
    ], html_csp)
    return response


def _catalog_app(item) -> dict[str, object]:
    manifest = item.manifest
    return {
        "id": str(manifest.app_id),
        "label": manifest.label,
        "icon": manifest.icon,
        "version": manifest.metadata.version,
        "description": manifest.metadata.description,
        "categories": list(manifest.metadata.categories),
        "author": manifest.metadata.author,
        "default_target": str(manifest.default_target),
        "targets": [
            {
                "id": str(target.target_id),
                "kind": target.kind,
                "managed": target.runtime is not None,
            }
            for target in manifest.targets
        ],
        "browser": {
            "sandbox": manifest.browser.sandbox,
            "permissions": list(manifest.browser.permissions),
            "allow": manifest.browser.allow,
        },
        "source": item.source.kind,
        "compatible": item.compatible,
        "warnings": [asdict(warning) for warning in item.warnings],
    }


AuthorizeApp = Callable[[HostSubject, str], bool]
StandingApproval = Callable[[str], bool]
RecordApproval = Callable[[str], None]
MayRebuild = Callable[[Request], bool]


@dataclass(frozen=True)
class _RouteSession:
    principal: str
    session: AppSession
    origin: tuple[str, str, int] | None


class _SessionAccess:
    """Keep browser identity and origin checks separate from runtime identity."""

    def __init__(self, principal, origin, authorize):
        self.sessions: dict[AppSessionId, _RouteSession] = {}
        self.resolve_principal = principal
        self.resolve_origin = origin
        self.authorize = authorize

    def principal(self, request: Request, subject: HostSubject) -> str:
        return self.resolve_principal(request, subject) if self.resolve_principal else subject.subject_id

    def admit_proxy(self, request: Request, subject: HostSubject) -> None:
        admit = request.scope.get(MANAGED_PROXY_ADMISSION)
        if admit is not None and not admit(self.principal(request, subject)):
            raise HTTPException(429, detail={
                "code": "identity_concurrency_limit",
                "message": "Too many requests are active for this identity. Retry after one completes.",
            })

    def proxy_refusal(self, session: AppSession, exc: AppEngineError) -> HTTPException:
        if exc.code == "stale_app_session":
            self.sessions.pop(session.session_id, None)
        status = {"upstream_unavailable": 502, "stale_app_session": 409}.get(exc.code, 400)
        return HTTPException(status, detail={"code": exc.code, "message": str(exc)})

    async def add(self, runtime, session: AppSession, request: Request, subject: HostSubject) -> None:
        origin = http_origin(self.resolve_origin(request, str(session.app_id))) if self.resolve_origin else None
        if self.resolve_origin is not None and origin is None:
            await runtime.gateway.close(session.session_id)
            raise HTTPException(500, "app session origin is not configured")
        self.sessions[session.session_id] = _RouteSession(self.principal(request, subject), session, origin)

    def owned(self, session_id: AppSessionId, request: Request,
              subject: HostSubject, *, content: bool = False) -> AppSession:
        owned = self.sessions.get(session_id)
        if owned is None or owned.principal != self.principal(request, subject):
            raise HTTPException(404, "app session not found")
        if content:
            if self.authorize is not None and not self.authorize(request, owned.session):
                raise HTTPException(404, "app session not found")
            actual = http_origin(f"{request.url.scheme}://{request.url.netloc}")
            if owned.origin is not None and actual != owned.origin:
                raise HTTPException(403, "app session origin denied")
            supplied = request.headers.get("origin")
            if owned.origin is not None and supplied is not None and http_origin(supplied) != owned.origin:
                raise HTTPException(403, "app session origin denied")
        return owned.session


async def _approve_current_plan(runtime, launch, fingerprint, scoped: bool = False) -> LaunchPlan:
    try:
        fresh = await runtime.lifecycle.preview(launch)
    except AppEngineError as exc:
        if not scoped:
            raise
        raise HTTPException(409, "previewed plan is stale") from exc
    if fresh.fingerprint != fingerprint:
        raise HTTPException(409, "previewed plan is stale")
    return fresh


def _require_profile_access(runtime: DefaultAppEngineRuntime, authorize_app: AuthorizeApp | None,
                            subject: HostSubject, app_id: str) -> bool:
    apps = runtime.catalog.snapshot(runtime.catalog_key).apps
    scoped = any(a.manifest.app_id == app_id and a.manifest.manifest_version == 3 for a in apps)
    if scoped and authorize_app is not None and not authorize_app(subject, app_id):
        raise HTTPException(404, "app not found")
    return scoped


def _execution_declaration(plan) -> dict:
    if isinstance(plan, GrantedPlan):
        return {"execution": asdict(plan.grant.execution)}
    return {}


def _record_app_approval(plan: LaunchPlan, legacy_callback, package_callback) -> None:
    if isinstance(plan, GrantedPlan):
        if package_callback is not None:
            package_callback(plan.code_approval_key)
    elif legacy_callback is not None:
        legacy_callback(str(plan.request.app_id))


async def _json_object(request: Request) -> dict:
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "the request body must be a JSON object") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "the request body must be a JSON object")
    return payload


def _field(payload: dict, key: str) -> str:
    if key not in payload:
        raise HTTPException(400, detail={"code": "invalid_request", "message": f"missing {key}"})
    return str(payload[key])


def _refused(exc: AppEngineError) -> HTTPException:
    return HTTPException(400, detail={"code": exc.code, "message": str(exc)})


def _dispatch_guard(revalidate, request, app_id):
    if revalidate is None:
        return None

    def check():
        # Entry authorization is a snapshot. A player may have lost access
        # while we waited for the request body or the upstream session.
        if not revalidate(request, app_id):
            raise HTTPException(404, "app session not found")

    return check


def _open_refusal(exc: AppEngineError) -> HTTPException:
    if exc.code == "launch_authorization_changed":
        return HTTPException(404, "app not found")
    if isinstance(exc, AppCapacityError):
        return HTTPException(503, detail={"code": exc.code, "message": str(exc)})
    return _refused(exc)


async def _save_and_invalidate(
    runtime: DefaultAppEngineRuntime, subject: HostSubject, app_id: AppId, values: tuple[ConfigurationValue, ...]
):
    result = await _studio(runtime.studio.save_configuration(subject, app_id, values))
    await runtime.lifecycle.invalidate_configuration(subject, app_id)
    return result


async def _studio(call: Awaitable):
    """Await a studio operation; a refused change is a 400, not a crash."""
    try:
        return await call
    except AppEngineError as exc:
        raise _refused(exc) from exc


def _project(payload: dict, subject: HostSubject) -> CreateProjectRequest:
    return CreateProjectRequest(
        subject=subject,
        root=Path(_field(payload, "root")),
        directory_name=_field(payload, "directory_name"),
        template_id=_field(payload, "template_id"),
        app_id=AppId(_field(payload, "app_id")),
        label=_field(payload, "label"),
        icon=_field(payload, "icon"),
    )


def _manifest_change(payload: dict, subject: HostSubject) -> ManifestChange:
    return ManifestChange(
        subject=subject,
        app_root=Path(_field(payload, "app_root")),
        content=_field(payload, "content"),
    )


async def _configuration_form(runtime, subject: HostSubject, app_id: str):
    try:
        return await runtime.studio.configuration_form(subject, AppId(app_id))
    except AppEngineError as exc:
        raise HTTPException(404, detail={"code": exc.code, "message": str(exc)}) from exc


def _configuration_values(payload: dict, *, scoped: bool = False) -> tuple[ConfigurationValue, ...]:
    items = payload.get("values", ())
    if not isinstance(items, list) or not all(isinstance(item, dict) and "key" in item for item in items):
        raise HTTPException(400, "values must be a list of objects with a key")
    if scoped and any(item.get("secret") is not True or not isinstance(item["key"], str)
                      or not isinstance(item.get("value"), str) for item in items):
        raise HTTPException(400, "managed secrets require a name, a string value and secret=true")
    return tuple(
        ConfigurationValue(
            key=str(item["key"]),
            value=str(item.get("value", "")),
            secret=bool(item.get("secret", False)),
        )
        for item in items
    )


def create_app_engine_router(
    runtime: DefaultAppEngineRuntime,
    *,
    authenticate: Authenticate,
    prefix: str = "/api/app-engine",
    authorize_app: AuthorizeApp | None = None,
    standing_approval: StandingApproval | None = None,
    record_approval: RecordApproval | None = None,
    may_rebuild: MayRebuild | None = None,
    proxy_html_csp: str | None = None,
    host_server_headers: bool = False,
    session_principal: Callable[[Request, HostSubject], str] | None = None,
    session_origin: Callable[[Request, str], str] | None = None,
    authorize_session: Callable[[Request, AppSession], bool] | None = None,
    record_app_approval: Callable[[str], None] | None = None,
    revalidate_app: Callable[[Request, str], bool] | None = None,
    record_package_approval: Callable[[str], None] | None = None,
) -> APIRouter:
    """Build a host-authenticated router without starting another server.

    ``authorize_app`` decides whether a subject may open an app at all (a host with
    player accounts answers from its allow-lists; absent, every subject may).
    ``standing_approval``/``record_approval`` let a host keep the owner's launch-plan
    approvals across opens and subjects; absent, approvals stay single-use per subject.
    ``may_rebuild`` says whether this request may ask for ``force_rebuild`` (a host with
    players reserves restarting the shared backend for the owner); absent, anyone may.
    ``proxy_html_csp`` is the ``Content-Security-Policy`` (the host's framing policy)
    given to a proxied HTML page whose backend sent none; absent, none is added.
    Set ``host_server_headers`` when the host already emits Date and Server.
    ``session_principal`` preserves the real browser user when a host maps users
    to one runtime subject. ``session_origin`` binds content to the app origin
    chosen at open, and ``authorize_session`` checks content access on entry.
    ``revalidate_app`` resolves current authority at the dispatch boundary. Hosts
    using isolated app origins must supply these boundaries; absent, reusable
    routes retain the embedding host's subject/origin policy.
    """

    router = APIRouter(prefix=prefix, tags=["app-engine"])
    access = _SessionAccess(session_principal, session_origin, authorize_session)
    sessions = access.sessions
    launch_owners: dict[LaunchId, str] = {}
    previewed: dict[PlanFingerprint, tuple[str, LaunchRequest, bool]] = {}
    approved: set[tuple[str, PlanFingerprint]] = set()

    def _launch_request(app_id: str, subject: HostSubject, payload: dict) -> LaunchRequest:
        target = payload.get("target_id")
        instance = payload.get("instance_id")
        return LaunchRequest(
            app_id=AppId(app_id),
            target_id=TargetId(str(target)) if target else None,
            subject=subject,
            instance_id=InstanceId(str(instance)) if instance else None,
            force_rebuild=bool(payload.get("force_rebuild", False)),
        )

    def _managed_target(launch: LaunchRequest) -> bool:
        for item in runtime.catalog.snapshot(runtime.catalog_key).apps:
            if item.manifest.app_id != launch.app_id:
                continue
            target_id = launch.target_id or item.manifest.default_target
            return any(
                target.target_id == target_id and target.runtime is not None
                for target in item.manifest.targets
            )
        return False

    def _require_launch_owner(launch_id: LaunchId, subject: HostSubject) -> None:
        if launch_owners.get(launch_id) != subject.subject_id:
            raise HTTPException(404, "launch not found")

    @router.get("/catalog")
    async def catalog(
        q: str = "",
        category: list[str] = Query(default=[]),
        subject: HostSubject = Depends(authenticate),
    ):
        del subject
        snapshot = runtime.catalog.snapshot(runtime.catalog_key)
        apps = [_catalog_app(item) for item in snapshot.apps]
        return {
            "generation": snapshot.generation,
            "apps": search_apps(apps, q, category),
            "rejections": [asdict(item) for item in snapshot.rejections],
        }

    @router.get("/categories")
    async def categories(subject: HostSubject = Depends(authenticate)):
        del subject
        snapshot = runtime.catalog.snapshot(runtime.catalog_key)
        return category_counts(_catalog_app(item) for item in snapshot.apps)

    @router.post("/catalog/refresh")
    async def refresh(subject: HostSubject = Depends(authenticate)):
        snapshot = await runtime.catalog.configure(
            runtime.catalog_key, await runtime.host.sources(subject)
        )
        return {"generation": snapshot.generation}

    @router.get("/diagnostics")
    async def diagnostics(subject: HostSubject = Depends(authenticate)):
        del subject
        return runtime.diagnostics()

    @router.post("/apps/{app_id}/preview")
    async def preview(app_id: str, request: Request, subject: HostSubject = Depends(authenticate)):
        _require_profile_access(runtime, authorize_app, subject, app_id)
        payload = await _json_object(request) if await request.body() else {}
        launch = _launch_request(app_id, subject, payload)
        try:
            plan = await runtime.lifecycle.preview(launch)
        except AppEngineError as exc:
            raise HTTPException(400, detail={"code": exc.code, "message": str(exc)}) from exc
        previewed[plan.fingerprint] = (subject.subject_id, launch, isinstance(plan, GrantedPlan))
        return {
            **_execution_declaration(plan),
            "fingerprint": str(plan.fingerprint),
            "approval_required": plan.approval_required,
            "cache_status": plan.cache_status.value,
            "scope": asdict(plan.scope_key),
            "steps": [
                {"phase": step.phase, "argv": list(step.command.argv), "cwd": str(step.cwd)}
                for step in plan.steps
            ],
        }

    @router.post("/plans/{fingerprint}/approve", status_code=204)
    async def approve(fingerprint: str, subject: HostSubject = Depends(authenticate)):
        typed = PlanFingerprint(fingerprint)
        owner = previewed.get(typed)
        if owner is None or owner[0] != subject.subject_id:
            raise HTTPException(404, "previewed plan not found")
        _require_profile_access(runtime, authorize_app, subject, owner[1].app_id)
        fresh = await _approve_current_plan(runtime, owner[1], typed, owner[2])
        _record_app_approval(fresh, record_app_approval, record_package_approval)
        approved.add((subject.subject_id, typed))
        if record_approval is not None:
            record_approval(str(typed))
        return Response(status_code=204)

    @router.post("/apps/{app_id}/open")
    async def open_app(app_id: str, request: Request, subject: HostSubject = Depends(authenticate)):
        body = await request.body()
        payload = await _json_object(request) if body else {}
        if payload.get("force_rebuild") and may_rebuild is not None and not may_rebuild(request):
            payload = {**payload, "force_rebuild": False}
        launch = _launch_request(app_id, subject, payload)
        if authorize_app is not None and not authorize_app(subject, app_id):
            raise HTTPException(404, "app not found")
        try:
            plan = await runtime.lifecycle.preview(launch) if _managed_target(launch) else None
            receipt = None
            if plan is not None and plan.approval_required:
                key = (subject.subject_id, plan.fingerprint)
                standing = standing_approval is not None and standing_approval(str(plan.fingerprint))
                if key not in approved and not standing:
                    previewed[plan.fingerprint] = (subject.subject_id, launch, isinstance(plan, GrantedPlan))
                    raise HTTPException(
                        409,
                        detail={
                            "code": "approval_required",
                            "fingerprint": str(plan.fingerprint),
                            **_execution_declaration(plan),
                        },
                    )
                approved.discard(key)
                receipt = ApprovalReceipt(
                    fingerprint=plan.fingerprint,
                    subject_id=subject.subject_id,
                    approved_at=datetime.now(timezone.utc),
                )
            session = await runtime.gateway.open(OpenAppRequest(
                launch, receipt, authorize_launch=_dispatch_guard(revalidate_app, request, app_id)
            ))
        except HTTPException:
            raise
        except AppEngineError as exc:
            raise _open_refusal(exc) from exc
        await access.add(runtime, session, request, subject)
        if session.launch_id is not None:
            launch_owners[session.launch_id] = subject.subject_id
        return {
            "session_id": str(session.session_id),
            "app_id": str(session.app_id),
            "launch_id": str(session.launch_id) if session.launch_id else None,
            "entry_url": session.entry_url,
        }

    @router.delete("/sessions/{session_id}", status_code=204)
    async def close_session(session_id: str, request: Request, subject: HostSubject = Depends(authenticate)):
        typed = AppSessionId(session_id)
        if typed in sessions:
            access.owned(typed, request, subject)
            sessions.pop(typed)
            await runtime.gateway.close(typed)
        return Response(status_code=204)

    @router.get("/sessions/{session_id}/assets/{asset_path:path}")
    async def asset(session_id: str, asset_path: str, request: Request, subject: HostSubject = Depends(authenticate)):
        session = access.owned(AppSessionId(session_id), request, subject, content=True)
        try:
            result = await runtime.gateway.serve_asset(
                session,
                AssetRequest(asset_path, request.headers.get("if-none-match")),
            )
        except AppEngineError as exc:
            raise HTTPException(404, detail={"code": exc.code}) from exc
        return Response(
            content=result.body,
            status_code=result.status_code,
            media_type=result.media_type,
            headers=dict(result.headers),
        )

    @router.api_route(
        "/sessions/{session_id}/proxy/{proxy_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def proxy(session_id: str, proxy_path: str, request: Request, subject: HostSubject = Depends(authenticate)):
        session = access.owned(AppSessionId(session_id), request, subject, content=True)

        access.admit_proxy(request, subject)

        async def request_body():
            async for chunk in request.stream():
                yield chunk

        try:
            result = await runtime.gateway.proxy(
                session,
                ProxyRequest(
                    method=request.method,
                    path=proxy_path,
                    query=tuple(request.query_params.multi_items()),
                    headers=tuple(request.headers.items()),
                    body=request_body(),
                    authorize_dispatch=_dispatch_guard(revalidate_app, request, str(session.app_id)),
                ),
            )
        except AppEngineError as exc:
            raise access.proxy_refusal(session, exc) from exc
        return _streaming_proxy_response(result, proxy_html_csp, host_server_headers=host_server_headers)

    @router.get("/launches/{launch_id}")
    async def launch_status(launch_id: str, subject: HostSubject = Depends(authenticate)):
        typed = LaunchId(launch_id)
        _require_launch_owner(typed, subject)
        return asdict(await runtime.lifecycle.status(typed))

    @router.get("/launches/{launch_id}/logs")
    async def launch_logs(
        launch_id: str,
        after: int | None = None,
        limit: int = 200,
        subject: HostSubject = Depends(authenticate),
    ):
        typed = LaunchId(launch_id)
        _require_launch_owner(typed, subject)
        page = await runtime.lifecycle.logs(typed, after, min(limit, 1000))
        return asdict(page)

    @router.post("/launches/{launch_id}/stop")
    async def stop_launch(launch_id: str, subject: HostSubject = Depends(authenticate)):
        typed = LaunchId(launch_id)
        _require_launch_owner(typed, subject)
        result = await runtime.lifecycle.stop(typed, StopReason.USER)
        if result.stopped:
            launch_owners.pop(typed, None)
        return asdict(result)

    @router.get("/studio/templates")
    async def studio_templates(subject: HostSubject = Depends(authenticate)):
        del subject
        return [asdict(item) for item in await runtime.studio.templates()]

    @router.get("/studio/toolchains")
    async def studio_toolchains(subject: HostSubject = Depends(authenticate)):
        del subject
        return asdict(await runtime.studio.toolchains())

    @router.get("/studio/roots")
    async def studio_roots(subject: HostSubject = Depends(authenticate)):
        return [
            {
                "root": str(item.root),
                "inspect": item.inspect,
                "create": item.create,
                "write": item.write,
            }
            for item in await runtime.host.studio_roots(subject)
        ]

    @router.post("/studio/create/preview")
    async def studio_create_preview(request: Request, subject: HostSubject = Depends(authenticate)):
        payload = await _json_object(request)
        plan = await _studio(runtime.studio.preview_create(_project(payload, subject)))
        return {
            "fingerprint": str(plan.fingerprint),
            "destination": str(plan.destination),
            "files": [
                {"path": str(item.path), "content_sha256": item.content_sha256}
                for item in plan.files
            ],
            "lifecycle_commands": [list(item.argv) for item in plan.lifecycle_commands],
        }

    @router.post("/studio/create")
    async def studio_create(request: Request, subject: HostSubject = Depends(authenticate)):
        payload = await _json_object(request)
        try:
            created = await runtime.studio.create(
                _project(payload, subject), PlanFingerprint(_field(payload, "accepted_plan"))
            )
            await runtime.catalog.refresh(runtime.catalog_key)
        except AppEngineError as exc:
            raise _refused(exc) from exc
        return {"root": str(created.root), "app_id": str(created.manifest.app_id)}

    @router.post("/studio/import")
    async def studio_import(request: Request, subject: HostSubject = Depends(authenticate)):
        payload = await _json_object(request)
        proposal = await _studio(runtime.studio.inspect_import(
            Path(_field(payload, "path")), subject=subject
        ))
        return {
            "root": str(proposal.root),
            "fingerprint": str(proposal.fingerprint),
            "suggested_template_id": proposal.suggested_template_id,
            "suggested_app_id": (
                str(proposal.suggested_manifest.app_id)
                if proposal.suggested_manifest else None
            ),
            "evidence": list(proposal.evidence),
        }

    @router.post("/studio/manifest/preview")
    async def studio_manifest_preview(request: Request, subject: HostSubject = Depends(authenticate)):
        payload = await _json_object(request)
        plan = await _studio(runtime.studio.preview_manifest(_manifest_change(payload, subject)))
        return {
            "fingerprint": str(plan.fingerprint),
            "valid": plan.inspection.manifest is not None,
            "errors": [asdict(item) for item in plan.inspection.errors],
            "warnings": [asdict(item) for item in plan.inspection.warnings],
        }

    @router.post("/studio/manifest/apply")
    async def studio_manifest_apply(request: Request, subject: HostSubject = Depends(authenticate)):
        payload = await _json_object(request)
        try:
            inspection = await runtime.studio.apply_manifest(
                _manifest_change(payload, subject), PlanFingerprint(_field(payload, "accepted_plan"))
            )
            await runtime.catalog.refresh(runtime.catalog_key)
        except AppEngineError as exc:
            raise _refused(exc) from exc
        return {
            "valid": inspection.manifest is not None,
            "errors": [asdict(item) for item in inspection.errors],
            "warnings": [asdict(item) for item in inspection.warnings],
        }

    @router.get("/apps/{app_id}/configuration")
    async def configuration_form(app_id: str, subject: HostSubject = Depends(authenticate)):
        _require_profile_access(runtime, authorize_app, subject, app_id)
        form = await _configuration_form(runtime, subject, app_id)
        return {
            "app_id": str(form.app_id),
            "fields": [
                {
                    **asdict(field),
                    "value_type": field.value_type.value,
                    "scope": field.scope.value,
                }
                for field in form.fields
            ],
            "values": [
                {"key": item.key, "value": "" if item.secret else item.value, "configured": True, "secret": item.secret}
                for item in form.values
            ],
        }

    @router.put("/apps/{app_id}/configuration")
    async def save_configuration(app_id: str, request: Request, subject: HostSubject = Depends(authenticate)):
        scoped = _require_profile_access(runtime, authorize_app, subject, app_id)
        await _configuration_form(runtime, subject, app_id)
        values = _configuration_values(await _json_object(request), scoped=scoped)
        # A lost HTTP response must not leave an old process using a rotated secret.
        result = await _finish_cleanup(_save_and_invalidate(runtime, subject, AppId(app_id), values))
        return {"app_id": str(result.app_id), "saved_keys": list(result.saved_keys)}

    @router.get("/studio/", response_class=HTMLResponse)
    async def studio_ui(subject: HostSubject = Depends(authenticate)):
        del subject
        html, page_headers = nonce_page(files("app_engine").joinpath("studio/index.html").read_text("utf-8"))
        return HTMLResponse(html, headers={"Cache-Control": "no-cache", **page_headers})

    return router


__all__ = ["create_app_engine_router"]
