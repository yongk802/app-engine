"""Portable static-asset and managed-process gateway for app-engine."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import ipaddress
import math
import os
import stat
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode, urlparse

import httpx

from .contracts import (
    PROXY_TOKEN_HEADER,
    AppCatalog,
    AppGateway,
    AppManifest,
    AppSession,
    AppSessionId,
    AssetRequest,
    AssetResponse,
    CatalogKey,
    LaunchId,
    LaunchStatus,
    OpenAppRequest,
    ProcessScope,
    ProxyRequest,
    ProxyResponse,
    RuntimeState,
    ScopeKey,
    StopReason,
    TargetEndpoint,
    TargetProviderError,
    TargetSpec,
)
from .media_types import asset_media_type
from .proxy_headers import forward_app_headers

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


@dataclass(frozen=True)
class _SessionRecord:
    public: AppSession
    manifest: AppManifest
    target: TargetSpec
    endpoint: TargetEndpoint | None
    scope_key: ScopeKey | None
    generation: LaunchStatus | None
    work: _SessionWork = field(default_factory=lambda: _SessionWork(), compare=False, repr=False)


# How long a proxied application may take to start its response. The body that
# follows is not timed: it may be a long-lived stream.
PROXY_RESPONSE_START_TIMEOUT = 30.0
# Match the existing provider I/O timeout, only once disposal has begun.
PROXY_CLOSE_TIMEOUT = 5.0


async def _proxy_request_content(chunks):
    """Keep real bodies streaming without inventing a chunked empty request.

    Some HTTP/1.0 backends close after responding to a bodyless GET without
    draining a fabricated chunk terminator, which can reset the response.
    """
    iterator = chunks.__aiter__()
    async for first in iterator:
        if first:
            async def content(first=first):
                yield first
                async for chunk in iterator:
                    yield chunk
            return content()
        # Keep the response-start timeout effective for an empty-chunk trickle.
        await asyncio.sleep(0)
    return None


@dataclass
class _ScopeState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    launch_ids: set[LaunchId] = field(default_factory=set)


class GatewayCleanupError(RuntimeError):
    """Retain all concurrent failures on every supported Python, including 3.10."""

    def __init__(self, failures):
        self.exceptions = tuple(failures)
        super().__init__(f"{len(self.exceptions)} gateway cleanup operations failed")


def _check_cleanup(results) -> None:
    failures = []
    for result in results:
        if isinstance(result, GatewayCleanupError):
            failures.extend(result.exceptions)
        elif isinstance(result, BaseException):
            failures.append(result)
    if len(failures) == 1:
        raise failures[0]
    if failures:
        raise GatewayCleanupError(failures)


async def _finish_cleanup(operation, *, cancelled: asyncio.CancelledError | None = None):
    """Join the owned close even if the caller is cancelled during cleanup."""
    worker = asyncio.create_task(operation)
    try:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                cancelled = exc
        result = worker.result()
    except Exception as failure:
        if cancelled is not None:
            raise cancelled from failure
        raise
    if cancelled is not None:
        raise cancelled
    return result


class _SessionWork:
    """Track only active upstream operations. No queue, polling or body copies."""

    def __init__(self) -> None:
        self.opening: set[asyncio.Task] = set()
        self.bodies: set[_ProxyBody] = set()
        self.idle = asyncio.Event()
        self.idle.set()
        self.closing = False
        self.close_deadline: float | None = None
        self.close_errors: list[BaseException] = []
        self._disposal: asyncio.Task | None = None

    def check_idle(self) -> None:
        if not self.opening and not self.bodies:
            self.idle.set()

    async def send(self, client: httpx.AsyncClient, request: httpx.Request) -> ProxyResponse:
        # The gateway just validated this session, with no intervening await.
        task = asyncio.current_task()
        self.opening.add(task)
        self.idle.clear()
        try:
            response = await client.send(request, stream=True)
            body = _ProxyBody(response, self)
            self.bodies.add(body)
            if self.closing:
                await body.aclose()
                raise asyncio.CancelledError()
            headers = _strip_hop_headers(response.headers.multi_items())
            return ProxyResponse(response.status_code, headers, body)
        finally:
            self.opening.discard(task)
            self.check_idle()

    def begin_close(self, deadline: float | None = None) -> asyncio.Task | None:
        """One disposal owner for overlapping DELETE and gateway shutdown."""
        if self.closing:
            return self._disposal
        self.closing = True
        if self.idle.is_set():
            return None
        self.close_deadline = (asyncio.get_running_loop().time() + PROXY_CLOSE_TIMEOUT
                               if deadline is None else deadline)
        self._disposal = asyncio.create_task(self._dispose())
        return self._disposal

    async def _dispose(self) -> None:
        for task in tuple(self.opening):
            task.cancel()
        abandoned = []
        for body in tuple(self.bodies):
            if body.reader is not None:
                body.reader.cancel()
            else:
                abandoned.append(body.aclose())
        results = await asyncio.gather(*abandoned, return_exceptions=True)
        # Active readers run their own finally. Join their upstream work,
        # never unrelated work the caller may do after the body finishes.
        await self.idle.wait()
        failures, self.close_errors = self.close_errors, []
        for result in results:
            if isinstance(result, BaseException) and not any(result is error for error in failures):
                failures.append(result)
        _check_cleanup(failures)


class _ProviderStream(httpx.AsyncByteStream):
    """Join both explicit disposal and HTTPX's automatic close at EOF."""

    def __init__(self, stream: httpx.AsyncByteStream, work: _SessionWork):
        self._stream = stream
        self._work = work

    def __aiter__(self):
        return self._stream.__aiter__()

    async def aclose(self) -> None:
        # HTTPX marks its Response closed *before* awaiting the inner stream.
        # Retrying Response.aclose() after cancellation cannot finish that work.
        await _finish_cleanup(self._close())

    async def _close(self) -> None:
        # Enforce the remaining time inside the shield. Timing out the
        # waiter alone would leave provider cleanup running past teardown.
        timeout = PROXY_CLOSE_TIMEOUT
        if self._work.close_deadline is not None:
            timeout = min(timeout, self._work.close_deadline - asyncio.get_running_loop().time())
        try:
            if timeout <= 0:
                # A late reader may use the entire window while unwinding.
                # A zero timeout on a fresh coroutine would skip disposal.
                # Give close one turn, then cancel and join any remainder.
                closing = asyncio.create_task(self._stream.aclose())
                await asyncio.sleep(0)
                await asyncio.wait_for(closing, 0)
                raise asyncio.TimeoutError("Provider disposal missed the shared deadline")
            await asyncio.wait_for(self._stream.aclose(), timeout)
        except BaseException as exc:
            if self._work.closing:
                self._work.close_errors.append(exc)
            raise


class _ProxyBody:
    """A response that can be closed even before the first body read."""

    def __init__(self, upstream: httpx.Response, work: _SessionWork) -> None:
        self._upstream = upstream
        upstream.stream = _ProviderStream(upstream.stream, work)
        self._chunks = upstream.aiter_raw()
        self._closed = False
        self._work = work
        self.reader: asyncio.Task | None = None
        self.interrupted = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        if self._closed:
            raise StopAsyncIteration
        self.reader = asyncio.current_task()
        try:
            chunk = await anext(self._chunks)
            if self._work.closing:
                raise asyncio.CancelledError()
            return chunk
        except StopAsyncIteration:
            self._closed = True  # HTTPX closed the exhausted raw stream.
            self.interrupted = self._work.closing
            self._finished()
            raise
        except httpx.HTTPError:
            # Preserve the existing end-of-stream behavior for HTTP clients.
            # A finite tool result must also check whether it was interrupted.
            self.interrupted = True
            await self.aclose()
            raise StopAsyncIteration from None
        except BaseException:
            await self.aclose()
            raise
        finally:
            self.reader = None

    def _finished(self) -> None:
        self._work.bodies.discard(self)
        self._work.check_idle()

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            self.interrupted = True
            try:
                await self._upstream.aclose()
            finally:
                self._finished()


class DefaultAppGateway(AppGateway):
    """Serve static apps and proxy managed web apps through one safe surface."""

    def __init__(
        self,
        *,
        catalog: AppCatalog,
        lifecycle,
        catalog_key: CatalogKey,
        transport: httpx.AsyncBaseTransport | None = None,
        authorize_backend=None,
    ) -> None:
        self._authorize_backend = authorize_backend
        self._catalog = catalog
        self._lifecycle = lifecycle
        self._catalog_key = catalog_key
        # No read timeout: an app's event stream may stay quiet for minutes, and
        # httpx's default of five seconds ended it. ``proxy`` bounds the wait for
        # the response to start instead.
        self._client = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            timeout=httpx.Timeout(5.0, read=None),
        )
        self._sessions: dict[AppSessionId, _SessionRecord] = {}
        self._scopes: dict[ScopeKey, _ScopeState] = {}
        self._session_lock = asyncio.Lock()
        self._map_lock = asyncio.Lock()
        self._shutdown = False

    async def open(self, request: OpenAppRequest) -> AppSession:
        manifest, target = self._resolve_target(request)
        if target.kind != "web":
            raise TargetProviderError(
                "unsupported_gateway_target",
                "The default application gateway only serves web targets.",
                remediation="Use the registered provider for this target kind.",
                context=(("kind", target.kind),),
            )

        runtime = target.runtime
        if target.entry_point is not None:
            self._require_backend_binding(manifest, target)
            endpoint = _entry_point_endpoint(target.entry_point)
            async with self._map_lock:
                self._require_open_gateway()
                return await self._register_session(
                    manifest, target, None, endpoint, None
                )
        if runtime is None:
            async with self._map_lock:
                self._require_open_gateway()
                return await self._register_session(
                    manifest, target, None, None, None
                )

        scope_key = _scope_key(request, target, runtime.scope)
        async with self._map_lock:
            self._require_open_gateway()
            state = self._scopes.setdefault(scope_key, _ScopeState())
        async with state.lock:
            self._require_open_gateway()
            if request.authorize_launch is None:
                handle = await self._lifecycle.launch(request.launch, request.approval)
            else:
                request.authorize_launch()
                handle = await self._lifecycle.launch_authorized(
                    request.launch, request.approval, request.authorize_launch
                )
            launch_id = handle.launch_id
            state.launch_ids.add(launch_id)
            try:
                status = await self._lifecycle.status(launch_id)
            except BaseException:
                await self._cleanup_rejected_launch(state, launch_id)
                raise
            if (status.launch_id != launch_id or status.state is not RuntimeState.READY
                    or status.endpoint is None):
                await self._cleanup_rejected_launch(state, launch_id)
                raise TargetProviderError(
                    "target_not_ready",
                    "The managed target did not provide a ready endpoint.",
                    remediation="Inspect the target status and process logs.",
                    context=(("launch_id", str(launch_id)),),
                )
            try:
                endpoint = _normalize_loopback_endpoint(status.endpoint)
            except TargetProviderError:
                await self._cleanup_rejected_launch(state, launch_id)
                raise

            await self._lifecycle.retain(launch_id)
            try:
                return await self._register_session(
                    manifest, target, launch_id, endpoint, scope_key, status
                )
            except BaseException:
                await self._lifecycle.release(launch_id)
                raise

    async def close(self, session_id: AppSessionId) -> None:
        await _finish_cleanup(self._close_session(session_id))

    async def _close_session(self, session_id: AppSessionId) -> None:
        async with self._map_lock:
            async with self._session_lock:
                record = self._sessions.get(session_id)
            state = (
                self._scopes.get(record.scope_key)
                if record is not None and record.scope_key is not None
                else None
            )
        if record is None:
            return
        # Keep the closing record visible to shutdown, but reject dispatch.
        # Only the final lease removal needs the shared launch lock.
        try:
            disposal = record.work.begin_close()
            if disposal is not None:
                await disposal
        finally:
            if state is None:
                async with self._session_lock:
                    self._sessions.pop(session_id, None)
            else:
                async with state.lock:
                    async with self._session_lock:
                        removed = self._sessions.pop(session_id, None)
                    if removed is not None:
                        assert removed.public.launch_id is not None
                        await self._lifecycle.release(removed.public.launch_id)

    async def serve_asset(
        self, session: AppSession, request: AssetRequest
    ) -> AssetResponse:
        record = await self._session_record(session)
        if record.endpoint is not None:
            raise TargetProviderError(
                "managed_target_asset",
                "Backend targets must serve content through the application proxy.",
            )

        root = record.manifest.root.resolve(strict=True)
        relative = PurePosixPath(request.relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise _asset_escape(request.relative_path)

        parts = tuple(part for part in relative.parts if part not in {"", "."})
        body = await asyncio.to_thread(
            _read_contained_regular, root, parts, request.relative_path
        )
        asset_name = parts[-1] if parts else "index.html"
        if body is None:
            if relative.suffix:
                return _asset_not_found()
            body = await asyncio.to_thread(
                _read_contained_regular, root, ("index.html",), "index.html"
            )
            if body is None:
                return _asset_not_found()
            asset_name = "index.html"

        etag = f'"{hashlib.sha256(body).hexdigest()}"'
        media_type = asset_media_type(asset_name)
        headers = (
            ("X-Content-Type-Options", "nosniff"),
            ("ETag", etag),
        )
        if request.if_none_match == etag:
            return AssetResponse(304, media_type, headers, b"")
        return AssetResponse(200, media_type, headers, body)

    async def proxy(
        self, session: AppSession, request: ProxyRequest
    ) -> ProxyResponse:
        record = await self._session_record(session)
        self._require_backend_binding(record.manifest, record.target)
        endpoint = record.endpoint
        if endpoint is None:
            raise TargetProviderError(
                "static_target_proxy",
                "Static targets do not expose a managed proxy endpoint.",
            )
        if not _is_loopback(endpoint.host):
            raise TargetProviderError(
                "non_loopback_endpoint",
                "Managed targets may only be proxied from a loopback endpoint.",
                context=(("host", endpoint.host),),
            )

        if _is_websocket_upgrade(request.headers):
            raise TargetProviderError(
                "websocket_route_required",
                "WebSocket upgrades require the host's bidirectional route adapter.",
                remediation=(
                    "Use websocket_endpoint() to obtain the pinned loopback target "
                    "for the reusable WebSocket route bridge."
                ),
            )

        url = _proxy_url(endpoint, request.path, request.query)
        headers = _with_proxy_token(
            forward_app_headers(_strip_hop_headers(request.headers, remove_host=True)),
            endpoint,
        )
        try:
            upstream_request = self._client.build_request(
                request.method,
                url,
                headers=headers,
                content=None,
            )
        except httpx.InvalidURL as exc:
            # A path with a NUL or another character no URL may carry.
            raise TargetProviderError(
                "invalid_request_target",
                "The request path cannot be forwarded to the application.",
            ) from exc
        async def open_upstream():
            content = await _proxy_request_content(request.body)
            forwarded = upstream_request
            if content is not None:
                forwarded = self._client.build_request(
                    request.method, url, headers=headers, content=content)
            # Reading the first chunk can outlive a lease or a process.
            await self._require_current(record)
            if request.authorize_dispatch is not None:
                request.authorize_dispatch()
            return await record.work.send(self._client, forwarded)

        try:
            return await asyncio.wait_for(
                open_upstream(),
                PROXY_RESPONSE_START_TIMEOUT,
            )
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            raise TargetProviderError(
                "upstream_unavailable",
                "The managed application did not respond. The execution outcome is unknown.",
                remediation="Check the application for completed effects before deciding on another write.",
                context=(("detail", str(exc)),),
            ) from exc

    def _require_backend_binding(self, manifest, target) -> None:
        if target.entry_point is not None and not (
            self._authorize_backend and self._authorize_backend(manifest, target.entry_point)
        ):
            raise TargetProviderError("backend_binding_required", "The owner must approve this legacy backend binding.")

    async def _require_current(self, record: _SessionRecord) -> None:
        """Check the pinned child at dispatch. A crash restart can retain the launch ID."""
        expected = record.generation
        if expected is not None:
            status = await self._lifecycle.status(expected.launch_id)
            # TargetEndpoint equality intentionally excludes the per-child token.
            if (status.launch_id != expected.launch_id or status.state is not RuntimeState.READY
                    or status.started_at != expected.started_at or status.endpoint is None
                    or status.endpoint != expected.endpoint
                    or status.endpoint.proxy_token != expected.endpoint.proxy_token):
                await self.close(record.public.session_id)
                raise TargetProviderError(
                    "stale_app_session",
                    "The managed app stopped or changed. Reopen it before starting new work.",
                )
        self._require_open_gateway()
        await self._session_record(record.public)
        self._require_backend_binding(record.manifest, record.target)

    async def websocket_endpoint(self, session: AppSession) -> TargetEndpoint:
        """Return the pinned target for a host-owned WebSocket route bridge.

        ``ProxyRequest`` is an HTTP byte-stream DTO and cannot represent
        bidirectional WebSocket frames.  Route adapters must authenticate the
        public session, call this seam, then bridge frames to the returned
        loopback endpoint without performing another DNS lookup.
        """
        record = await self._session_record(session)
        await self._require_current(record)
        if record.endpoint is None:
            raise TargetProviderError(
                "static_target_websocket",
                "Static targets do not expose a WebSocket endpoint.",
            )
        return record.endpoint

    async def shutdown(self, grace_seconds: float = 0.0) -> tuple[LaunchId, ...]:
        """Stop retained launches and close the gateway's HTTP resources.

        This concrete composition seam complements the frozen per-session
        ``AppGateway.close`` contract.  ``AppEngineRuntime.close`` should call
        it so zero-idle targets remain warm only for the runtime's lifetime.
        """
        if not math.isfinite(grace_seconds):
            raise ValueError("A finite gateway drain period is required")
        async with self._map_lock:
            self._shutdown = True
            scopes = tuple(self._scopes.items())

        cancelled = None
        try:
            # One shared drain period. Requests that have not dispatched
            # cannot open an upstream once shutdown begins.
            if grace_seconds > 0:
                loop = asyncio.get_running_loop()
                deadline = loop.time() + grace_seconds
                for record in tuple(self._sessions.values()):
                    if not record.work.idle.is_set():
                        try:
                            await asyncio.wait_for(record.work.idle.wait(), deadline - loop.time())
                        except asyncio.TimeoutError:
                            break
        except asyncio.CancelledError as exc:
            cancelled = exc
        finally:
            stopped = await _finish_cleanup(self._close_gateway(scopes), cancelled=cancelled)
        return stopped

    async def _close_gateway(self, scopes) -> tuple[LaunchId, ...]:
        stopped: list[LaunchId] = []
        # Join all independent providers under one deadline. LIFO then
        # releases every lease before stopping the associated launches.
        async with AsyncExitStack() as stack:
            stack.push_async_callback(self._client.aclose)
            stack.push_async_callback(self._forget_stopped, scopes)
            for _, state in scopes:
                await stack.enter_async_context(state.lock)

            async with self._session_lock:
                sessions = tuple(self._sessions.values())
                self._sessions.clear()
            stack.push_async_callback(self._stop_launches, scopes, stopped)
            for record in reversed(sessions):
                if record.public.launch_id is not None:
                    stack.push_async_callback(self._lifecycle.release, record.public.launch_id)
            deadline = asyncio.get_running_loop().time() + PROXY_CLOSE_TIMEOUT
            disposals = [record.work.begin_close(deadline) for record in sessions]
            results = await asyncio.gather(*(job for job in disposals if job is not None), return_exceptions=True)
            _check_cleanup(results)
        return tuple(stopped)

    async def _stop_launches(self, scopes, stopped: list[LaunchId]) -> None:
        # Stop every launch at once within the service manager's exit budget.
        pending = [(state, launch_id) for _, state in scopes for launch_id in tuple(state.launch_ids)]
        results = await asyncio.gather(*(
            self._lifecycle.stop(launch_id, StopReason.SHUTDOWN) for _, launch_id in pending
        ), return_exceptions=True)
        for (state, launch_id), result in zip(pending, results):
            if not isinstance(result, BaseException) and result.stopped:
                state.launch_ids.discard(launch_id)
                stopped.append(launch_id)
        # Retire successes before reporting failures so a shutdown retry
        # targets only the launches still owned by the gateway.
        _check_cleanup(results)

    async def _forget_stopped(self, scopes) -> None:
        async with self._map_lock:
            for scope_key, state in scopes:
                if not state.launch_ids and self._scopes.get(scope_key) is state:
                    self._scopes.pop(scope_key, None)

    async def _register_session(
        self,
        manifest: AppManifest,
        target: TargetSpec,
        launch_id: LaunchId | None,
        endpoint: TargetEndpoint | None,
        scope_key: ScopeKey | None,
        generation: LaunchStatus | None = None,
    ) -> AppSession:
        session_id = AppSessionId(uuid.uuid4().hex)
        public = AppSession(
            session_id=session_id,
            app_id=manifest.app_id,
            launch_id=launch_id,
            origin=f"app-engine://{session_id}",
            entry_url=f"/apps/{manifest.app_id}/sessions/{session_id}/",
            capabilities=(),
        )
        async with self._session_lock:
            self._sessions[session_id] = _SessionRecord(
                public, manifest, target, endpoint, scope_key, generation
            )
        return public

    async def _cleanup_rejected_launch(
        self, state: _ScopeState, launch_id: LaunchId
    ) -> None:
        result = await self._lifecycle.stop(launch_id, StopReason.FAILURE)
        if result.stopped:
            state.launch_ids.discard(launch_id)

    def _require_open_gateway(self) -> None:
        if self._shutdown:
            raise TargetProviderError(
                "gateway_shutdown",
                "The application gateway has already shut down.",
            )

    def _resolve_target(self, request: OpenAppRequest) -> tuple[AppManifest, TargetSpec]:
        snapshot = self._catalog.snapshot(self._catalog_key)
        manifest = next(
            (
                app.manifest
                for app in snapshot.apps
                if app.manifest.app_id == request.launch.app_id
            ),
            None,
        )
        if manifest is None:
            raise TargetProviderError(
                "app_not_found",
                f"App {request.launch.app_id!s} is not present in the catalog.",
                remediation="Refresh the app catalog and try again.",
            )
        target_id = request.launch.target_id or manifest.default_target
        target = next(
            (target for target in manifest.targets if target.target_id == target_id),
            None,
        )
        if target is None:
            raise TargetProviderError(
                "target_not_found",
                f"Target {target_id!s} is not declared by the app.",
                context=(("app_id", str(manifest.app_id)),),
            )
        return manifest, target

    async def _session_record(self, session: AppSession) -> _SessionRecord:
        async with self._session_lock:
            record = self._sessions.get(session.session_id)
        if record is None or record.work.closing or record.public != session:
            raise TargetProviderError(
                "invalid_app_session",
                "The app session is closed or does not belong to this gateway.",
            )
        return record


def _read_contained_regular(
    root: Path, parts: tuple[str, ...], display_path: str
) -> bytes | None:
    """Read an asset through no-follow descriptors rooted at ``root``.

    Validation and reading use the same final descriptor, closing the usual
    resolve/check/reopen race.  Each intermediate component is opened relative
    to its already-verified parent descriptor.
    """
    if not parts:
        return None
    if os.name == "nt":
        return _read_contained_regular_windows(root, parts, display_path)
    common_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    directory_flags = (
        common_flags
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    file_flags = (
        common_flags
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    descriptors: list[int] = []
    try:
        descriptors.append(os.open(root, directory_flags))
        parent_fd = descriptors[-1]
        for component in parts[:-1]:
            descriptors.append(
                os.open(component, directory_flags, dir_fd=parent_fd)
            )
            parent_fd = descriptors[-1]
        descriptors.append(os.open(parts[-1], file_flags, dir_fd=parent_fd))
        asset_fd = descriptors[-1]
        if not stat.S_ISREG(os.fstat(asset_fd).st_mode):
            return None
        chunks: list[bytes] = []
        while chunk := os.read(asset_fd, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise _asset_escape(display_path) from exc
        raise TargetProviderError(
            "asset_unavailable",
            "The requested asset could not be opened safely.",
            context=(("path", display_path), ("detail", str(exc))),
        ) from exc
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _read_contained_regular_windows(
    root: Path, parts: tuple[str, ...], display_path: str
) -> bytes | None:
    """Check the final Windows handle path after opening, including reparse points.

    Python's Windows ``os.open`` lacks ``dir_fd``. Checking the path before
    opening would permit a junction or symlink swap, so containment is checked
    against the already-open file handle instead.
    """
    import ctypes
    import msvcrt

    if any("\\" in part or ":" in part or "\x00" in part for part in parts):
        raise _asset_escape(display_path)
    asset_fd: int | None = None
    try:
        trusted_root = root.resolve(strict=True)
        asset_fd = os.open(root.joinpath(*parts), os.O_RDONLY | os.O_BINARY)
        if not stat.S_ISREG(os.fstat(asset_fd).st_mode):
            return None
        handle = msvcrt.get_osfhandle(asset_fd)
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetFinalPathNameByHandleW(
            handle, buffer, len(buffer), 0
        )
        if not length or length >= len(buffer):
            raise OSError("Could not verify the opened asset path")
        final_path = buffer.value.removeprefix("\\\\?\\")
        try:
            Path(final_path).relative_to(trusted_root)
        except ValueError as exc:
            raise _asset_escape(display_path) from exc
        chunks: list[bytes] = []
        while chunk := os.read(asset_fd, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    except FileNotFoundError:
        return None
    except TargetProviderError:
        raise
    except OSError as exc:
        raise TargetProviderError(
            "asset_unavailable",
            "The requested asset could not be opened safely.",
            context=(("path", display_path), ("detail", str(exc))),
        ) from exc
    finally:
        if asset_fd is not None:
            os.close(asset_fd)


def _asset_escape(relative_path: str) -> TargetProviderError:
    return TargetProviderError(
        "asset_path_escape",
        "The requested asset resolves outside the application root.",
        context=(("path", relative_path),),
    )


def _asset_not_found() -> AssetResponse:
    return AssetResponse(
        404,
        "text/plain; charset=utf-8",
        (("X-Content-Type-Options", "nosniff"),),
        b"Not Found",
    )


def _is_loopback(host: str) -> bool:
    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _entry_point_endpoint(value: str) -> TargetEndpoint:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
        raise TargetProviderError(
            "invalid_entry_point", "The legacy entry point is not an HTTP URL."
        )
    if parsed.port is None:
        port = 443 if parsed.scheme == "https" else 80
    else:
        port = parsed.port
    endpoint = TargetEndpoint(
        scheme=parsed.scheme,
        host=parsed.hostname,
        port=port,
        base_path=parsed.path or "/",
    )
    return _normalize_loopback_endpoint(endpoint)


def _normalize_loopback_endpoint(endpoint: TargetEndpoint) -> TargetEndpoint:
    normalized = endpoint.host.strip().strip("[]").lower()
    if normalized == "localhost":
        host = "127.0.0.1"
    else:
        try:
            address = ipaddress.ip_address(normalized)
        except ValueError:
            address = None
        if address is None or not address.is_loopback:
            raise TargetProviderError(
                "non_loopback_endpoint",
                "Managed targets may only be proxied from a loopback endpoint.",
                remediation="Bind the application to the assigned loopback host.",
                context=(("host", endpoint.host),),
            )
        host = address.compressed
    return replace(endpoint, host=host)


def _scope_key(
    request: OpenAppRequest, target: TargetSpec, scope: ProcessScope
) -> ScopeKey:
    launch = request.launch
    if scope is ProcessScope.SHARED:
        return ScopeKey(launch.app_id, target.target_id, None, None)
    if scope is ProcessScope.PER_USER:
        return ScopeKey(
            launch.app_id, target.target_id, launch.subject.subject_id, None
        )
    if launch.instance_id is None:
        raise TargetProviderError(
            "instance_required",
            "This app target requires an instance identifier.",
        )
    return ScopeKey(
        launch.app_id,
        target.target_id,
        launch.subject.subject_id,
        launch.instance_id,
    )


def _is_websocket_upgrade(headers) -> bool:
    upgrade = False
    connection_tokens: set[str] = set()
    for key, value in headers:
        lowered = key.lower()
        if lowered == "upgrade" and value.strip().lower() == "websocket":
            upgrade = True
        elif lowered == "connection":
            connection_tokens.update(
                token.strip().lower() for token in value.split(",") if token.strip()
            )
    return upgrade or "upgrade" in connection_tokens


def _proxy_url(
    endpoint: TargetEndpoint,
    request_path: str,
    query: tuple[tuple[str, str], ...],
) -> str:
    if endpoint.scheme not in {"http", "https"}:
        raise TargetProviderError(
            "unsupported_endpoint_scheme",
            "The web gateway only proxies HTTP and HTTPS endpoints.",
            context=(("scheme", endpoint.scheme),),
        )
    host = endpoint.host.strip("[]")
    authority_host = f"[{host}]" if ":" in host else host
    base = "/" + endpoint.base_path.strip("/") if endpoint.base_path.strip("/") else ""
    path = "/" + request_path.lstrip("/")
    encoded_query = urlencode(query)
    suffix = f"?{encoded_query}" if encoded_query else ""
    return f"{endpoint.scheme}://{authority_host}:{endpoint.port}{base}{path}{suffix}"


def _with_proxy_token(
    headers: tuple[tuple[str, str], ...], endpoint: TargetEndpoint
) -> tuple[tuple[str, str], ...]:
    """Replace any caller-supplied proxy token with the launch's own."""
    kept = tuple(
        (key, value) for key, value in headers
        if key.lower() != PROXY_TOKEN_HEADER.lower()
    )
    if endpoint.proxy_token is None:
        return kept
    return kept + ((PROXY_TOKEN_HEADER, endpoint.proxy_token),)


def _strip_hop_headers(
    headers, *, remove_host: bool = False
) -> tuple[tuple[str, str], ...]:
    materialized = tuple((str(key), str(value)) for key, value in headers)
    connection_tokens: set[str] = set()
    for key, value in materialized:
        if key.lower() == "connection":
            connection_tokens.update(
                token.strip().lower() for token in value.split(",") if token.strip()
            )
    blocked = set(_HOP_BY_HOP) | connection_tokens
    if remove_host:
        blocked.add("host")
    return tuple(
        (key, value) for key, value in materialized if key.lower() not in blocked
    )
