"""Safe managed-process lifecycle for app-engine web targets.

The supervisor deliberately owns only the portable process boundary.  Host
policy, identity, configuration storage, and approvals remain behind the
``HostAdapter`` contract.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import managed_execution
from .code_approval import tree_digest
from .contracts import (
    PROXY_TOKEN_ENV,
    PROXY_TOKEN_HEADER,
    AppCatalog,
    AppEngineError,
    AppId,
    AppManifest,
    ApprovalReceipt,
    AuthorizationError,
    CacheStatus,
    CatalogKey,
    CommandStep,
    ConfigurationError,
    ConfigurationType,
    EnvironmentSource,
    HealthCheckError,
    HostAdapter,
    HostSubject,
    LaunchError,
    LaunchHandle,
    LaunchId,
    LaunchPlan,
    LaunchRequest,
    LaunchStatus,
    LifecycleManager,
    LogPage,
    LogRecord,
    PlanFingerprint,
    PreparationError,
    ProcessScope,
    ResolvedConfiguration,
    ResolvedStep,
    RuntimeEvent,
    RuntimeFailure,
    RuntimeState,
    ScopeKey,
    StopReason,
    StopResult,
    TargetEndpoint,
    TargetId,
    TargetSpec,
    ToolchainError,
)
from .isolation_client import IsolatedProcess, command_request, managed_request
from .managed_execution import GrantedPlan
from .process_isolation import IsolationMode, ProcessIsolationPolicy

_SAFE_PARENT_ENVIRONMENT = (
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "WINDIR",
)

_isolation_log = logging.getLogger("app_engine.process_isolation")
_log = logging.getLogger("app_engine.lifecycle")
_FORCE_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)
APP_CAPACITY_ERROR = "app_capacity_limit"


class AppCapacityError(LaunchError):
    """The app already has the maximum number of active managed executions."""

    def __init__(
        self,
        message: str = "The app has reached its active execution limit.",
        *,
        remediation: str | None = None,
        context: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__(
            APP_CAPACITY_ERROR,
            message,
            remediation=remediation,
            context=context,
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _process_started(pid: int) -> str | None:
    """Return when the live process ``pid`` started, or None.

    A PID alone is recycled by the operating system; a PID together with its
    start time names one process.  The clock and locale are pinned so the same
    process always reports the same text.
    """
    if os.name == "nt":
        return None
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/bin:/usr/bin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


@dataclass
class _LaunchRecord:
    launch_id: LaunchId
    scope_key: ScopeKey
    fingerprint: PlanFingerprint
    plan: LaunchPlan
    manifest: AppManifest
    target: TargetSpec
    configuration: ResolvedConfiguration = field(repr=False)
    approval: ApprovalReceipt | None = None
    execution_deadline: float | None = None
    process: asyncio.subprocess.Process | IsolatedProcess | None = None
    process_group_id: int | None = None
    state: RuntimeState = RuntimeState.STARTING
    endpoint: TargetEndpoint | None = None
    started_at: datetime | None = None
    failure: RuntimeFailure | None = None
    logs: deque[LogRecord] = field(default_factory=deque)
    events: list[RuntimeEvent] = field(default_factory=list)
    log_sequence: int = 0
    log_bytes: int = 0
    event_sequence: int = 0
    restart_count: int = 0
    leases: int = 0
    execution_reserved: bool = False
    idle_armed: bool = False
    stream_tasks: list[asyncio.Task[None]] = field(default_factory=list)
    watcher: asyncio.Task[None] | None = None
    idle_task: asyncio.Task[None] | None = None
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    stop_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _check_launch(authorize: Callable[[], None] | None) -> None:
    if authorize is not None:
        try:
            authorize()
        except Exception:
            raise AuthorizationError(
                "launch_authorization_changed", "Launch authorization no longer applies."
            ) from None


async def _start_isolated(request, authorize):
    if authorize is None:
        return await IsolatedProcess.start(request)
    # Connecting can block. Recheck on this event loop once the broker peer
    # has been validated, just before the first command byte is written.
    return await IsolatedProcess.start(request, authorize=lambda: _check_launch(authorize))


class ProcessLifecycleManager(LifecycleManager):
    """Prepare, launch, reuse, observe, and stop loopback app processes.

    Catalog-wide ``autostart`` is intentionally a composition concern: this
    request-scoped manager has no host subject with which to authorize or
    configure an app until the embedding runtime supplies one.
    """

    def __init__(
        self,
        *,
        catalog: AppCatalog,
        catalog_key: CatalogKey,
        host: HostAdapter,
        runtime_root: Path,
        max_log_records: int = 1000,
        max_log_bytes: int = 1024 * 1024,
        stop_grace_seconds: float = 5.0,
        max_crash_restarts: int = 1,
        isolation_policy: ProcessIsolationPolicy | None = None,
        max_active_executions_per_app: int | None = None,
    ) -> None:
        if max_log_records < 1:
            raise ValueError("max_log_records must be positive")
        if stop_grace_seconds <= 0:
            raise ValueError("stop_grace_seconds must be positive")
        if max_log_bytes < 1:
            raise ValueError("max_log_bytes must be positive")
        if max_crash_restarts < 0:
            raise ValueError("max_crash_restarts cannot be negative")
        if (
            max_active_executions_per_app is not None
            and max_active_executions_per_app < 1
        ):
            raise ValueError("max_active_executions_per_app must be positive")
        self._catalog = catalog
        self._catalog_key = catalog_key
        self._host = host
        self._runtime_root = runtime_root.resolve(strict=False)
        self._max_log_records = max_log_records
        self._max_log_bytes = max_log_bytes
        self._max_log_record_bytes = min(64 * 1024, max_log_bytes)
        self._stop_grace_seconds = stop_grace_seconds
        self.recovery_attempts = 0
        self._max_crash_restarts = max_crash_restarts
        self._max_active_executions_per_app = max_active_executions_per_app
        self._isolation_policy = (
            isolation_policy or ProcessIsolationPolicy.from_environment()
        )
        self._records: dict[LaunchId, _LaunchRecord] = {}
        self._active: dict[ScopeKey, LaunchId] = {}
        self._active_executions: dict[AppId, int] = {}
        self._scope_locks: dict[ScopeKey, asyncio.Lock] = {}
        self._prepare_locks: dict[PlanFingerprint, asyncio.Lock] = {}
        self._prepared: set[PlanFingerprint] = set()
        self._latest_fingerprint: dict[tuple[str, str], PlanFingerprint] = {}
        # Process groups this engine started, by leader PID and start time. The
        # next engine reads the file to stop them if this one dies uncleanly.
        self._engine_started = _process_started(os.getpid())
        self._ledger: dict[int, str] = {}
        self._ledger_path = (
            self._runtime_root / "processes" / f"{uuid.uuid4().hex}.json"
        )

    @property
    def max_active_executions_per_app(self) -> int | None:
        """The configured per-app managed execution ceiling, if any."""
        return self._max_active_executions_per_app

    async def recover(self) -> tuple[int, ...]:
        """Stop app processes left behind by an engine that never shut down.

        A recorded group is signalled only when its leader is still the same
        process (same PID and start time) and the engine that recorded it is
        gone. Returns the process groups that were stopped.
        """
        self.recovery_attempts = 0
        if os.name == "nt":
            return ()
        reaped: list[int] = []
        for path in sorted(self._ledger_path.parent.glob("*.json")):
            if path == self._ledger_path:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                owner_pid = int(payload["engine"]["pid"])
                owner_started = str(payload["engine"]["started"])
                recorded = {
                    int(group_id): str(started)
                    for group_id, started in payload["groups"].items()
                }
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                path.unlink(missing_ok=True)
                continue
            if await asyncio.to_thread(_process_started, owner_pid) == owner_started:
                continue  # That engine is still running and owns its apps.
            orphans = [
                group_id
                for group_id, started in recorded.items()
                if group_id > 1
                and await asyncio.to_thread(_process_started, group_id) == started
            ]
            self.recovery_attempts += len(orphans)
            for group_id in orphans:
                _log.warning("Stopping app process group %d left by a previous engine", group_id)
                self._signal_group_id(group_id, signal.SIGTERM)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._stop_grace_seconds
            while (
                any(self._group_alive(group_id) for group_id in orphans)
                and loop.time() < deadline
            ):
                await asyncio.sleep(0.02)
            for group_id in orphans:
                if self._group_alive(group_id):
                    self._signal_group_id(group_id, _FORCE_SIGNAL)
            # Sending a signal is not evidence of termination. Keep an
            # unresolved ledger so a later startup can recheck ownership.
            pending = await self._pending_groups(orphans)
            if not pending:
                path.unlink(missing_ok=True)
            reaped.extend(group for group in orphans if group not in pending)
        return tuple(reaped)

    async def _pending_groups(self, groups: list[int]) -> set[int]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(0.5, self._stop_grace_seconds)
        pending = set(groups)
        while pending:
            pending = {group for group in pending if self._group_alive(group)}
            if not pending or loop.time() >= deadline:
                break
            await asyncio.sleep(0.02)
        return pending

    async def shutdown(self) -> tuple[LaunchId, ...]:
        """Join every supervised stop before exposing errors or cancellation."""
        from .gateway import _check_cleanup, _finish_cleanup

        async def stop_all():
            results = await asyncio.gather(*(
                self.stop(launch_id, StopReason.SHUTDOWN) for launch_id in self.active_launch_ids()
            ), return_exceptions=True)
            # Each successful stop has already removed its active launch.
            _check_cleanup(results)
            return tuple(result.launch_id for result in results if result.stopped)

        return await _finish_cleanup(stop_all())

    def _save_ledger(self) -> None:
        if os.name == "nt" or self._engine_started is None:
            return
        path = self._ledger_path
        try:
            if not self._ledger:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.tmp")
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "engine": {
                            "pid": os.getpid(),
                            "started": self._engine_started,
                        },
                        "groups": {
                            str(group_id): started
                            for group_id, started in self._ledger.items()
                        },
                    },
                    handle,
                )
            os.replace(temporary, path)
        except OSError:
            _log.warning("Could not record app processes in %s", path, exc_info=True)

    def _cache_status(self, request: LaunchRequest, scope: ScopeKey, root: Path,
                      fingerprint: PlanFingerprint, steps: tuple[ResolvedStep, ...]) -> CacheStatus:
        if request.force_rebuild:
            return CacheStatus.DIRTY
        if fingerprint in self._prepared and self._outputs_exist(root, steps):
            return CacheStatus.HIT
        if (str(scope.app_id), str(scope.target_id)) in self._latest_fingerprint:
            return CacheStatus.DIRTY
        return CacheStatus.MISS

    async def preview(self, request: LaunchRequest) -> LaunchPlan:
        if self._isolation_policy.is_blocked(str(request.app_id)):
            raise LaunchError(
                "app_launch_blocked",
                "This app is blocked by the operator.",
                remediation="Ask the operator to remove the app launch block.",
            )
        manifest, target = self._resolve_target(request)
        runtime = target.runtime
        if runtime is None or runtime.driver != "process":
            raise LaunchError(
                "unsupported_runtime",
                "The selected target does not declare a managed process runtime.",
                remediation="Choose a target with a process runtime provider.",
            )

        scope_key = self._scope_key(request, target.target_id, runtime.scope)
        grant = None
        if manifest.manifest_version == 3:
            grant = await asyncio.to_thread(
                managed_execution.current_grant, request, manifest, target, self._isolation_policy,
            )
        configuration = await self._host.configuration(
            request.subject, manifest.app_id
        )
        if grant:
            configuration = managed_execution.scoped_configuration(grant, configuration)
        if configuration.missing_required:
            raise ConfigurationError(
                "missing_configuration",
                "Required app configuration is missing.",
                remediation="Configure the required fields before launching the app.",
                context=(("app_id", str(manifest.app_id)),),
            )

        steps: list[ResolvedStep] = []
        for phase, commands in (
            ("install", runtime.install),
            ("build", runtime.build),
            ("start", (runtime.start,)),
        ):
            for command in commands:
                cwd = self._resolve_cwd(manifest.root, command)
                executable = self._resolve_executable(manifest.root, cwd, command)
                self._validate_declared_paths(manifest.root, command)
                steps.append(
                    ResolvedStep(
                        phase=phase,
                        command=command,
                        executable=executable,
                        cwd=cwd,
                    )
                )

        fingerprint = self._fingerprint(
            manifest, target, scope_key, configuration, tuple(steps)
        )
        if grant:
            fingerprint = PlanFingerprint(hashlib.sha256(
                (str(fingerprint) + grant.package_sha256).encode()).hexdigest())
        cache_status = self._cache_status(request, scope_key, manifest.root, fingerprint, tuple(steps))

        provisional = LaunchPlan(
            request=request,
            fingerprint=fingerprint,
            scope_key=scope_key,
            steps=tuple(steps),
            required_configuration=manifest.configuration,
            requested_capabilities=(managed_execution.capabilities(grant)
                                    if grant else manifest.browser.permissions),
            cache_status=cache_status,
            approval_required=False,
        )
        if grant:
            provisional = GrantedPlan(**vars(provisional), grant=grant, manifest=manifest)
        authorization = await self._host.authorize(request.subject, provisional)
        if not authorization.allowed:
            raise AuthorizationError(
                "launch_denied",
                authorization.reason or "The host denied this launch plan.",
                remediation="Review host policy or choose a permitted app.",
            )
        if authorization.approval_required and not grant:
            try:
                content = await asyncio.to_thread(tree_digest, manifest.root)
            except (OSError, ValueError) as exc:
                raise LaunchError("invalid_approval_content", str(exc),
                                  remediation="Use a bounded app package without links.") from exc
            fingerprint = PlanFingerprint(hashlib.sha256(
                (str(fingerprint) + content).encode()).hexdigest())
        return replace(provisional, fingerprint=fingerprint,
                       approval_required=authorization.approval_required)

    async def _recheck_grant(self, plan: LaunchPlan) -> None:
        if isinstance(plan, GrantedPlan):
            manifest, _ = self._resolve_target(plan.request)
            await asyncio.to_thread(managed_execution.recheck_grant, plan, manifest, self._isolation_policy)

    async def _reuse(self, existing: _LaunchRecord, plan: LaunchPlan,
                     configuration: ResolvedConfiguration, authorize=None) -> LaunchHandle | None:
        async with existing.stop_lock:
            if (self._observed_state(existing) is not RuntimeState.READY or existing.fingerprint != plan.fingerprint
                    or existing.configuration != configuration or plan.request.force_rebuild):
                return None
            await self._recheck_grant(plan)
            _check_launch(authorize)
            if self._observed_state(existing) is not RuntimeState.READY:
                return None
            self._disarm_idle(existing)
            return LaunchHandle(existing.launch_id, existing.scope_key, existing.state)

    async def launch(
        self, request: LaunchRequest, approval: ApprovalReceipt | None
    ) -> LaunchHandle:
        return await self.launch_authorized(request, approval, None)

    async def launch_authorized(
        self, request: LaunchRequest, approval: ApprovalReceipt | None, authorize: Callable[[], None] | None
    ) -> LaunchHandle:
        plan = await self.preview(request)
        self._validate_approval(plan, request, approval)
        lock = self._scope_locks.setdefault(plan.scope_key, asyncio.Lock())
        async with lock:
            # Re-preview under the single-flight lock so filesystem content and
            # approval binding cannot change between authorization and spawn.
            locked = await self.preview(request)
            if ((isinstance(plan, GrantedPlan) or isinstance(locked, GrantedPlan))
                    and plan.fingerprint != locked.fingerprint):
                raise AuthorizationError("execution_changed", "The managed plan changed during launch.")
            plan = locked
            self._validate_approval(plan, request, approval)
            configuration = await self._host.configuration(
                request.subject, plan.request.app_id
            )
            _check_launch(authorize)
            if isinstance(plan, GrantedPlan):
                configuration = managed_execution.scoped_configuration(plan.grant, configuration)
            existing_id = self._active.get(plan.scope_key)
            if existing_id is not None:
                existing = self._records.get(existing_id)
                if existing is not None:
                    reused = await self._reuse(existing, plan, configuration, authorize)
                    if reused is not None:
                        return reused
                    await self._stop_for_replacement(existing, authorize)

            manifest, target = self._resolve_target(request)
            if (manifest.manifest_version == 3) != isinstance(plan, GrantedPlan):
                raise AuthorizationError("execution_changed", "The managed contract changed during launch.")
            await self._recheck_grant(plan)
            _check_launch(authorize)
            reserved = self._reserve_execution(plan.scope_key.app_id)
            try:
                options = {} if authorize is None else {"authorize": authorize}
                await self._prepare(plan, manifest, configuration, **options)
                _check_launch(authorize)
            except BaseException:
                if reserved:
                    self._release_execution(plan.scope_key.app_id)
                raise

            launch_id = LaunchId(uuid.uuid4().hex)
            record = _LaunchRecord(
                launch_id=launch_id,
                scope_key=plan.scope_key,
                fingerprint=plan.fingerprint,
                plan=plan,
                manifest=manifest,
                target=target,
                configuration=configuration,
                approval=approval if isinstance(plan, GrantedPlan) else None,
                execution_reserved=reserved,
            )
            self._records[launch_id] = record
            self._active[plan.scope_key] = launch_id
            try:
                await self._transition(record, RuntimeState.STARTING, "Starting app")
                await self._activate(record, authorize)
                await self._transition(record, RuntimeState.READY, "App is ready")
            except asyncio.CancelledError:
                await self._terminate_process(record)
                await self._drain_streams(record)
                await self._fail(
                    record,
                    RuntimeFailure(
                        "launch_cancelled",
                        "The app launch was cancelled.",
                        "Launch the app again when ready.",
                    ),
                )
                self._remove_active(record)
                raise
            except AppEngineError as exc:
                await self._terminate_process(record)
                if not isinstance(exc, HealthCheckError):
                    failure = RuntimeFailure(exc.code, exc.message, exc.remediation)
                else:
                    failure = RuntimeFailure(
                        "health_check_failed",
                        "The app did not satisfy its startup health contract.",
                        "Check the app logs and health endpoint, then retry.",
                    )
                await self._fail(record, failure)
                self._remove_active(record)
                raise

            record.watcher = asyncio.create_task(self._watch(record))
            return LaunchHandle(
                launch_id=record.launch_id,
                scope_key=record.scope_key,
                initial_state=RuntimeState.READY,
            )

    async def invalidate_configuration(self, subject: HostSubject, app_id: AppId) -> None:
        """Stop affected launches after a configuration save has completed."""
        for scope_key, launch_id in tuple(self._active.items()):
            if scope_key.app_id != app_id or (scope_key.subject_id is not None and
                                                scope_key.subject_id != subject.subject_id):
                continue
            lock = self._scope_locks.setdefault(scope_key, asyncio.Lock())
            async with lock:
                if self._active.get(scope_key) != launch_id:
                    continue
                record = self._records.get(launch_id)
                configuration = await self._host.configuration(subject, app_id)
                if record is not None and record.configuration != configuration:
                    await self.stop(launch_id, StopReason.RESTART)

    async def stop(self, launch_id: LaunchId, reason: StopReason) -> StopResult:
        record = self._record(launch_id)
        async with record.stop_lock:
            return await self._stop_locked(record, reason)

    async def retain(self, launch_id: LaunchId) -> None:
        """Acquire a lease that suppresses idling for one exact launch."""
        record = self._record(launch_id)
        async with record.stop_lock:
            if self._observed_state(record) is not RuntimeState.READY:
                raise LaunchError(
                    "launch_not_ready",
                    "Only a ready launch can be retained.",
                    remediation="Launch the app again and retain its new identifier.",
                    context=(("launch_id", str(launch_id)),),
                )
            record.leases += 1
            record.idle_armed = False
            idle_task = record.idle_task
            record.idle_task = None
            if idle_task is not None and idle_task is not asyncio.current_task():
                idle_task.cancel()
                await asyncio.gather(idle_task, return_exceptions=True)

    async def release(self, launch_id: LaunchId) -> None:
        """Release one lease and apply idle policy when none remain."""
        record = self._record(launch_id)
        async with record.stop_lock:
            if record.leases <= 0:
                raise LaunchError(
                    "launch_not_retained",
                    "The launch has no session lease to release.",
                    context=(("launch_id", str(launch_id)),),
                )
            record.leases -= 1
            if record.leases == 0 and record.state is RuntimeState.READY:
                record.idle_armed = True
                self._schedule_idle(record)

    async def _stop_locked(
        self, record: _LaunchRecord, reason: StopReason
    ) -> StopResult:
        process = record.process
        if record.state is RuntimeState.STOPPED:
            return StopResult(
                launch_id=record.launch_id,
                stopped=True,
                exit_code=process.returncode if process else None,
            )
        idle_task = record.idle_task
        if idle_task is not None and idle_task is not asyncio.current_task():
            idle_task.cancel()
        if record.state is not RuntimeState.FAILED:
            await self._transition(record, RuntimeState.STOPPING, reason.value)
        await self._terminate_process(record)
        await self._drain_streams(record)
        stopped = process is None or process.returncode is not None
        if not stopped:
            if record.state is not RuntimeState.FAILED:
                await self._transition(
                    record,
                    RuntimeState.READY,
                    "Process cleanup incomplete; retaining launch for retry",
                )
            return StopResult(record.launch_id, False, None)
        if record.state is not RuntimeState.FAILED:
            await self._transition(record, RuntimeState.STOPPED, reason.value)
        record.idle_armed = False
        self._remove_active(record)
        return StopResult(
            launch_id=record.launch_id,
            stopped=True,
            exit_code=process.returncode if process else None,
        )

    @staticmethod
    def _observed_state(record: _LaunchRecord) -> RuntimeState:
        # Dispatch can run before the watcher gets scheduled or takes its
        # stop lock. Never hand out an endpoint from that window.
        if record.state is RuntimeState.READY:
            deadline = record.execution_deadline
            if (record.process is None or record.process.returncode is not None
                    or (deadline is not None and asyncio.get_running_loop().time() >= deadline)):
                return RuntimeState.STOPPING
        return record.state

    async def status(self, launch_id: LaunchId) -> LaunchStatus:
        record = self._record(launch_id)
        state = self._observed_state(record)
        return LaunchStatus(
            launch_id=record.launch_id,
            state=state,
            endpoint=record.endpoint if state is RuntimeState.READY else None,
            started_at=record.started_at,
            failure=record.failure,
        )

    async def events(
        self, launch_id: LaunchId, after: int | None = None
    ) -> AsyncIterator[RuntimeEvent]:
        record = self._record(launch_id)
        cursor = after or 0
        while True:
            available = tuple(
                event for event in record.events if event.sequence > cursor
            )
            for event in available:
                cursor = event.sequence
                yield event
            if record.state in {RuntimeState.STOPPED, RuntimeState.FAILED}:
                return
            async with record.changed:
                await record.changed.wait_for(
                    lambda: any(e.sequence > cursor for e in record.events)
                    or record.state in {RuntimeState.STOPPED, RuntimeState.FAILED}
                )

    async def logs(
        self, launch_id: LaunchId, after: int | None, limit: int
    ) -> LogPage:
        record = self._record(launch_id)
        if limit < 1:
            return LogPage(records=(), next_cursor=after)
        cursor = after or 0
        selected = tuple(
            item for item in record.logs if item.sequence > cursor
        )[:limit]
        next_cursor = selected[-1].sequence if selected else after
        return LogPage(records=selected, next_cursor=next_cursor)

    def active_launch_ids(self) -> tuple[LaunchId, ...]:
        """Return currently supervised launch ids for diagnostics/shutdown."""
        return tuple(
            record.launch_id
            for record in self._records.values()
            if record.execution_reserved
            or record.state not in {RuntimeState.STOPPED, RuntimeState.FAILED}
        )

    def _resolve_target(
        self, request: LaunchRequest
    ) -> tuple[AppManifest, TargetSpec]:
        snapshot = self._catalog.snapshot(self._catalog_key)
        app = next(
            (item for item in snapshot.apps if item.manifest.app_id == request.app_id),
            None,
        )
        if app is None:
            raise LaunchError(
                "app_not_found",
                f"App {request.app_id!s} is not in the current catalog.",
                remediation="Refresh the app catalog and try again.",
            )
        target_id = request.target_id or app.manifest.default_target
        target = next(
            (item for item in app.manifest.targets if item.target_id == target_id),
            None,
        )
        if target is None:
            raise LaunchError(
                "target_not_found",
                f"Target {target_id!s} is not declared by the app.",
                remediation="Choose one of the app's declared targets.",
            )
        if target.kind != "web":
            raise LaunchError(
                "unsupported_target",
                f"Target kind {target.kind!r} has no registered lifecycle provider.",
                remediation="Install a provider for this target kind.",
            )
        return app.manifest, target

    @staticmethod
    def _scope_key(
        request: LaunchRequest, target_id: TargetId, scope: ProcessScope
    ) -> ScopeKey:
        if scope is ProcessScope.SHARED:
            return ScopeKey(request.app_id, target_id, None, None)
        if scope is ProcessScope.PER_USER:
            return ScopeKey(
                request.app_id,
                target_id,
                request.subject.subject_id,
                None,
            )
        if request.instance_id is None:
            raise LaunchError(
                "instance_required",
                "This app requires an instance identifier.",
                remediation="Supply an instance identifier when launching the app.",
            )
        return ScopeKey(
            request.app_id,
            target_id,
            request.subject.subject_id,
            request.instance_id,
        )

    @staticmethod
    def _resolve_cwd(root: Path, command: CommandStep) -> Path:
        resolved_root = root.resolve(strict=True)
        cwd = (resolved_root / command.cwd).resolve(strict=False)
        if not _inside(cwd, resolved_root):
            raise LaunchError(
                "cwd_outside_app",
                "A lifecycle command cwd escapes the app root.",
                remediation="Use a cwd contained within the app directory.",
            )
        if not cwd.is_dir():
            raise LaunchError(
                "cwd_missing",
                "A lifecycle command cwd does not exist.",
                remediation="Create the declared cwd inside the app directory.",
            )
        return cwd

    @staticmethod
    def _resolve_executable(root: Path, cwd: Path, command: CommandStep) -> Path:
        if not command.argv or not command.argv[0]:
            raise ToolchainError(
                "missing_executable",
                "A lifecycle command has no executable.",
                remediation="Declare an argv array whose first item is an executable.",
            )
        declared = command.argv[0]
        candidate = Path(declared)
        if candidate.is_absolute():
            executable = candidate.resolve(strict=False)
        elif "/" in declared or (os.altsep and os.altsep in declared):
            executable = (cwd / candidate).resolve(strict=False)
            if not _inside(executable, root.resolve(strict=True)):
                raise LaunchError(
                    "executable_outside_app",
                    "A relative lifecycle executable escapes the app root.",
                    remediation="Use a contained relative executable or an absolute toolchain path.",
                )
        else:
            found = shutil.which(declared)
            if found is None:
                raise ToolchainError(
                    "executable_not_found",
                    f"Lifecycle executable {declared!r} is unavailable.",
                    remediation="Install the executable and ensure it is available on PATH.",
                )
            executable = Path(found).resolve(strict=False)
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ToolchainError(
                "executable_unavailable",
                f"Lifecycle executable {declared!r} is not executable.",
                remediation="Install it or grant executable permission, then retry.",
            )
        return executable

    @staticmethod
    def _validate_declared_paths(root: Path, command: CommandStep) -> None:
        resolved_root = root.resolve(strict=True)
        for declared in (*command.inputs, *command.outputs):
            # Validate the non-glob prefix as well as every current match.
            prefix = declared.split("*")[0].split("?")[0].split("[")[0]
            probe = (resolved_root / (prefix or ".")).resolve(strict=False)
            if not _inside(probe, resolved_root):
                raise LaunchError(
                    "declared_path_outside_app",
                    "A lifecycle input or output escapes the app root.",
                    remediation="Use input and output paths contained in the app directory.",
                )
            for match in resolved_root.glob(declared):
                candidates = (match, *match.rglob("*")) if match.is_dir() else (match,)
                if any(
                    not _inside(candidate.resolve(strict=False), resolved_root)
                    for candidate in candidates
                ):
                    raise LaunchError(
                        "declared_path_outside_app",
                        "A lifecycle input or output escapes the app root.",
                        remediation="Remove symlinks or paths that leave the app directory.",
                    )

    @staticmethod
    def _fingerprint(
        manifest: AppManifest,
        target: TargetSpec,
        scope_key: ScopeKey,
        configuration: ResolvedConfiguration,
        steps: tuple[ResolvedStep, ...],
    ) -> PlanFingerprint:
        digest = hashlib.sha256()
        structural = {
            "manifest": asdict(manifest),
            "target": asdict(target),
            "scope": asdict(scope_key),
            "configuration": ProcessLifecycleManager._configuration_fingerprint(
                manifest, configuration, steps
            ),
            "steps": [asdict(step) for step in steps],
        }
        digest.update(
            json.dumps(
                _json_value(structural), sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        )
        root = manifest.root.resolve(strict=True)
        for step in steps:
            for declared in step.command.inputs:
                matches = sorted(root.glob(declared), key=lambda item: str(item))
                digest.update(b"input\0" + declared.encode("utf-8") + b"\0")
                if not matches:
                    digest.update(b"missing\0")
                for match in matches:
                    resolved = match.resolve(strict=False)
                    relative = match.relative_to(root).as_posix()
                    digest.update(relative.encode("utf-8") + b"\0")
                    if resolved.is_file():
                        digest.update(resolved.read_bytes())
                    elif resolved.is_dir():
                        for child in sorted(resolved.rglob("*"), key=lambda item: str(item)):
                            child_resolved = child.resolve(strict=False)
                            if not _inside(child_resolved, root):
                                raise LaunchError(
                                    "declared_path_outside_app",
                                    "A nested lifecycle input escapes the app root.",
                                    remediation="Remove symlinks that leave the app directory.",
                                )
                            if not child_resolved.is_file():
                                continue
                            digest.update(
                                child.relative_to(root).as_posix().encode("utf-8")
                                + b"\0"
                            )
                            digest.update(child_resolved.read_bytes())
        return PlanFingerprint(digest.hexdigest())

    @staticmethod
    def _configuration_fingerprint(
        manifest: AppManifest,
        configuration: ResolvedConfiguration,
        steps: tuple[ResolvedStep, ...],
    ) -> list[dict[str, object]]:
        relevant = {field.key for field in manifest.configuration}
        relevant.update(
            binding.value
            for step in steps
            for binding in step.command.environment
            if binding.source is EnvironmentSource.CONFIGURATION
        )
        secret_keys = {
            field.key
            for field in manifest.configuration
            if field.value_type is ConfigurationType.SECRET
        }
        result: list[dict[str, object]] = []
        for value in sorted(configuration.values, key=lambda item: item.key):
            if value.key not in relevant:
                continue
            secret = value.secret or value.key in secret_keys
            result.append(
                {
                    "key": value.key,
                    # Secret material never enters an approval fingerprint.
                    # The marker still binds the plan to its presence.
                    "value": "<configured-secret>" if secret else value.value,
                    "secret": secret,
                }
            )
        return result

    @staticmethod
    def _outputs_exist(root: Path, steps: tuple[ResolvedStep, ...]) -> bool:
        outputs = [output for step in steps for output in step.command.outputs]
        return all(any(root.glob(declared)) for declared in outputs)

    @staticmethod
    def _validate_approval(
        plan: LaunchPlan,
        request: LaunchRequest,
        approval: ApprovalReceipt | None,
    ) -> None:
        if not plan.approval_required:
            return
        if approval is None:
            raise AuthorizationError(
                "approval_required",
                "This launch plan requires approval.",
                remediation="Review and approve the exact launch plan before retrying.",
            )
        expires_at = approval.expires_at
        if (
            approval.fingerprint != plan.fingerprint
            or approval.subject_id != request.subject.subject_id
            or (expires_at is not None and expires_at <= _now())
        ):
            raise AuthorizationError(
                "stale_approval",
                "The approval does not match this launch plan and subject.",
                remediation="Review and approve the current launch plan.",
            )

    async def _prepare(
        self,
        plan: LaunchPlan,
        manifest: AppManifest,
        configuration: ResolvedConfiguration,
        *, authorize=None,
    ) -> None:
        lock = self._prepare_locks.setdefault(plan.fingerprint, asyncio.Lock())
        async with lock:
            if (
                not plan.request.force_rebuild
                and plan.fingerprint in self._prepared
                and self._outputs_exist(manifest.root, plan.steps)
            ):
                return
            await self._run_preparation_steps(plan, manifest, configuration, authorize)

    async def _run_preparation_steps(
        self,
        plan: LaunchPlan,
        manifest: AppManifest,
        configuration: ResolvedConfiguration,
        authorize=None,
    ) -> None:
        for resolved in plan.steps:
            if resolved.phase == "start":
                continue
            _check_launch(authorize)
            self._check_isolation(plan, resolved.phase)
            environment = self._environment(
                resolved.command, configuration, reserved={}
            )
            try:
                if self._isolation_policy.mode_for(str(manifest.app_id)) is IsolationMode.ENFORCE:
                    data_dir, build_dir = self._runtime_dirs(plan, manifest)
                    process = await _start_isolated(command_request(
                        app_id=str(manifest.app_id), phase=resolved.phase,
                        app_root=manifest.root, data_dir=data_dir,
                        build_dir=build_dir, executable=resolved.executable,
                        argv=resolved.command.argv, cwd=resolved.cwd,
                        env=environment,
                    ), authorize)
                else:
                    process = await asyncio.create_subprocess_exec(
                        str(resolved.executable),
                        *resolved.command.argv[1:],
                        cwd=str(resolved.cwd),
                        env=environment,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=True,
                    )
                try:
                    _stdout, _stderr = await asyncio.wait_for(
                        process.communicate(), timeout=resolved.command.timeout_seconds
                    )
                except asyncio.TimeoutError as exc:
                    if isinstance(process, IsolatedProcess):
                        await process.stop()
                    else:
                        self._signal_group(process, _FORCE_SIGNAL)
                    await process.wait()
                    raise PreparationError(
                        "preparation_timeout",
                        f"The {resolved.phase} step timed out.",
                        remediation="Increase its timeout or make the step complete sooner.",
                    ) from exc
                except asyncio.CancelledError:
                    if isinstance(process, IsolatedProcess):
                        await process.stop()
                    else:
                        self._signal_group(process, _FORCE_SIGNAL)
                    await process.wait()
                    raise
            except (OSError, RuntimeError, ValueError) as exc:
                isolated = self._isolation_policy.mode_for(str(manifest.app_id)) is IsolationMode.ENFORCE
                raise PreparationError(
                    "isolated_runner_unavailable" if isolated else "preparation_spawn_failed",
                    ("The isolated runner could not start the " + resolved.phase + " step."
                     if isolated else f"The {resolved.phase} step could not start."),
                    remediation=("Check the broker socket, policy, and scoped paths."
                                 if isolated else "Check the executable, argv, and working directory."),
                ) from exc
            if process.returncode != 0:
                raise PreparationError(
                    "preparation_failed",
                    f"The {resolved.phase} step exited with code {process.returncode}.",
                    remediation="Run the step locally and correct the reported error.",
                    context=(("phase", resolved.phase),),
                )
            for declared in resolved.command.outputs:
                if not any(manifest.root.glob(declared)):
                    raise PreparationError(
                        "preparation_output_missing",
                        f"The {resolved.phase} step did not create a declared output.",
                        remediation="Correct the output declaration or build command.",
                    )
        self._prepared.add(plan.fingerprint)
        self._latest_fingerprint[
            (str(plan.scope_key.app_id), str(plan.scope_key.target_id))
        ] = plan.fingerprint

    async def _spawn(
        self,
        record: _LaunchRecord,
        plan: LaunchPlan,
        manifest: AppManifest,
        target: TargetSpec,
        configuration: ResolvedConfiguration,
        *, authorize=None,
    ) -> None:
        self._check_isolation(plan, "start")
        await self._recheck_grant(plan)
        _check_launch(authorize)
        runtime = target.runtime
        assert runtime is not None
        start = next(step for step in plan.steps if step.phase == "start")
        port = self._free_port()
        data_dir, build_dir = self._runtime_dirs(plan, manifest)
        base_url = f"http://127.0.0.1:{port}/"
        proxy_token = secrets.token_urlsafe(32)
        reserved = {
            PROXY_TOKEN_ENV: proxy_token,
            "PORT": str(port),
            "APP_ID": str(manifest.app_id),
            "APP_INSTANCE_ID": str(plan.scope_key.instance_id or ""),
            "APP_DATA_DIR": str(data_dir),
            "APP_BUILD_DIR": str(build_dir),
            "APP_BASE_URL": base_url,
        }
        try:
            if isinstance(plan, GrantedPlan):
                process = await _start_isolated(managed_request(
                    grant=plan.grant, app_root=manifest.root, data_dir=data_dir, build_dir=build_dir,
                    argv=start.command.argv, port=port, proxy_token=proxy_token,
                    secret_values={item.key: item.value for item in configuration.values},
                ), authorize)
            elif self._isolation_policy.mode_for(str(manifest.app_id)) is IsolationMode.ENFORCE:
                process = await _start_isolated(command_request(
                    app_id=str(manifest.app_id), phase="start", app_root=manifest.root,
                    data_dir=data_dir, build_dir=build_dir,
                    executable=start.executable, argv=start.command.argv,
                    cwd=start.cwd, env=self._environment(start.command, configuration, reserved),
                ), authorize)
            else:
                process = await asyncio.create_subprocess_exec(
                    str(start.executable),
                    *start.command.argv[1:],
                    cwd=str(start.cwd),
                    env=self._environment(start.command, configuration, reserved),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            isolated = self._isolation_policy.mode_for(str(manifest.app_id)) is IsolationMode.ENFORCE
            raise LaunchError(
                "isolated_runner_unavailable" if isolated else "process_spawn_failed",
                ("The isolated runner could not start the app process."
                 if isolated else "The app process could not be started."),
                remediation=("Check the broker socket, policy, and scoped paths."
                             if isolated else "Check its executable, argv, and working directory."),
            ) from exc
        record.process = process
        record.process_group_id = (None if isinstance(process, IsolatedProcess)
                                   else process.pid)
        if record.process_group_id is not None:
            started = await asyncio.to_thread(_process_started, process.pid)
            if started is not None:
                self._ledger[process.pid] = started
                self._save_ledger()
        record.started_at = _now()
        record.endpoint = TargetEndpoint(
            "http", "127.0.0.1", port, "/", proxy_token=proxy_token
        )
        assert process.stdout is not None and process.stderr is not None
        record.stream_tasks = [
            asyncio.create_task(self._capture(record, "stdout", process.stdout)),
            asyncio.create_task(self._capture(record, "stderr", process.stderr)),
        ]

    async def _activate(self, record: _LaunchRecord, authorize=None) -> None:
        if not isinstance(record.plan, GrantedPlan):
            await self._activate_once(record, authorize)
            return
        loop = asyncio.get_running_loop()
        if record.execution_deadline is None:
            record.execution_deadline = loop.time() + record.plan.grant.execution.deadline_seconds
        try:
            await asyncio.wait_for(self._activate_once(record, authorize), record.execution_deadline - loop.time())
        except asyncio.TimeoutError:
            raise LaunchError("execution_deadline", "The managed execution deadline expired.") from None

    async def _activate_once(self, record: _LaunchRecord, authorize=None) -> None:
        if record.restart_count:
            await self._authorize_restart(record)
        try:
            await self._spawn(record, record.plan, record.manifest, record.target, record.configuration,
                              authorize=authorize)
        except (OSError, RuntimeError, ValueError):
            # Setup can fail before the runner is invoked, including during
            # loopback port allocation. Both launch paths own a reserved slot.
            raise LaunchError(
                "process_setup_failed", "The app process could not be prepared.",
                remediation="Check loopback socket availability and app state directories.",
            ) from None
        await self._wait_for_health(record, record.target)
        await self._recheck_grant(record.plan)
        await self._check_startup_process(record)
        _check_launch(authorize)
        if record.execution_deadline is not None and asyncio.get_running_loop().time() >= record.execution_deadline:
            raise LaunchError("execution_deadline", "The managed execution deadline expired.")

    def _check_isolation(self, plan: LaunchPlan, phase: str) -> None:
        decision = self._isolation_policy.decide(phase, str(plan.scope_key.app_id))
        if decision.mode is not IsolationMode.LEGACY:
            _isolation_log.warning(
                "managed_process_isolation %s",
                json.dumps(
                    {
                        "app_id": str(plan.scope_key.app_id),
                        "target_id": str(plan.scope_key.target_id),
                        "phase": phase,
                        "mode": decision.mode.value,
                        "decision": decision.execution_class,
                    },
                    sort_keys=True,
                ),
            )
        if not decision.allowed:
            error_type = LaunchError if phase == "start" else PreparationError
            if decision.execution_class == "blocked":
                raise error_type(
                    "app_launch_blocked",
                    "This app is blocked by the operator.",
                    remediation="Ask the operator to remove the app launch block.",
                    context=(("phase", phase),),
                )
            raise error_type(
                "isolated_runner_unavailable",
                "A verified isolated runner is required for managed app commands.",
                remediation="Configure a verified isolated runner.",
                context=(("phase", phase),),
            )

    def _runtime_dirs(self, plan: LaunchPlan,
                      manifest: AppManifest) -> tuple[Path, Path]:
        if isinstance(plan, GrantedPlan):
            return managed_execution.runtime_dirs(self._runtime_root, plan.grant)
        scope_digest = hashlib.sha256(repr(plan.scope_key).encode()).hexdigest()[:16]
        data_dir = self._runtime_root / "data" / str(manifest.app_id) / scope_digest
        build_dir = self._runtime_root / "build" / str(manifest.app_id) / scope_digest
        data_dir.mkdir(parents=True, exist_ok=True)
        build_dir.mkdir(parents=True, exist_ok=True)
        if self._isolation_policy.mode_for(str(manifest.app_id)) is IsolationMode.ENFORCE:
            # DynamicUser changes on every unit. Persisted state must remain
            # writable by the broker's stable, appengine-owned group.
            data_dir.chmod(0o770)
            build_dir.chmod(0o770)
        return data_dir, build_dir

    @staticmethod
    def _environment(
        command: CommandStep,
        configuration: ResolvedConfiguration,
        reserved: dict[str, str],
    ) -> dict[str, str]:
        environment = {
            key: os.environ[key]
            for key in _SAFE_PARENT_ENVIRONMENT
            if key in os.environ
        }
        configured = {item.key: item.value for item in configuration.values}
        for binding in command.environment:
            if binding.source is EnvironmentSource.LITERAL:
                value = binding.value
            else:
                try:
                    value = configured[binding.value]
                except KeyError as exc:
                    raise ConfigurationError(
                        "environment_value_missing",
                        f"Configuration for environment variable {binding.name!r} is missing.",
                        remediation="Configure the declared value before launching the app.",
                    ) from exc
            environment[binding.name] = value
        # Engine-owned variables cannot be overridden by the manifest.
        environment.update(reserved)
        return environment

    async def _check_startup_process(self, record: _LaunchRecord) -> None:
        process = record.process
        if process is not None and process.returncode is not None:
            await self._drain_streams(record)
            raise LaunchError(
                "process_exited_during_startup",
                f"The app process exited with code {process.returncode} before readiness.",
                remediation="Check the app logs and start command.",
            )

    async def _wait_for_health(
        self, record: _LaunchRecord, target: TargetSpec
    ) -> None:
        runtime = target.runtime
        assert runtime is not None and record.endpoint is not None
        health = runtime.health
        if health.kind != "http":
            raise HealthCheckError(
                "unsupported_health_check",
                f"Health check kind {health.kind!r} is unsupported.",
                remediation="Use an HTTP health check for a web target.",
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + health.timeout_seconds
        if record.execution_deadline is not None:
            deadline = min(deadline, record.execution_deadline)
        path = health.path if health.path.startswith("/") else f"/{health.path}"
        url = f"http://127.0.0.1:{record.endpoint.port}{path}"
        last_result = "no response"
        while (remaining := deadline - loop.time()) > 0:
            await self._check_startup_process(record)
            try:
                status = await asyncio.wait_for(
                    asyncio.to_thread(self._health_status, url, record.endpoint.proxy_token, min(0.2, remaining)),
                    timeout=remaining,
                )
                last_result = f"HTTP {status}"
                if 200 <= status < 300 and loop.time() < deadline:
                    return
            except (asyncio.TimeoutError, OSError, http.client.HTTPException) as exc:
                # A malformed HTTP status line may contain untrusted secrets.
                last_result = type(exc).__name__
            remaining = deadline - loop.time()
            if remaining > 0:
                await asyncio.sleep(min(remaining, max(0.001, health.interval_seconds)))
        if record.execution_deadline is not None and loop.time() >= record.execution_deadline:
            raise LaunchError("execution_deadline", "The managed execution deadline expired.")
        logging.getLogger(__name__).warning(
            "managed health timeout: pid=%s returncode=%s last_result=%s",
            getattr(record.process, "pid", None),
            record.process.returncode if record.process else None,
            last_result,
        )
        raise HealthCheckError(
            "health_timeout",
            "The app health check did not succeed before its timeout.",
            remediation="Check the health path and app logs, or increase the timeout.",
        )

    @staticmethod
    def _health_status(url: str, proxy_token: str | None = None, timeout: float = 0.2) -> int:
        # Use a direct socket so OS proxy discovery cannot redirect or stall
        # an engine-managed loopback health probe.
        parsed = urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port is None:
            raise ValueError("Managed health probes require a loopback HTTP URL")
        path = parsed.path or "/"
        if parsed.query:
            path += f"?{parsed.query}"
        connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=timeout)
        try:
            headers = {PROXY_TOKEN_HEADER: proxy_token} if proxy_token else {}
            connection.request("GET", path, headers=headers)
            return connection.getresponse().status
        finally:
            connection.close()

    async def _capture(
        self,
        record: _LaunchRecord,
        stream_name: str,
        reader: asyncio.StreamReader,
    ) -> None:
        if isinstance(record.plan, GrantedPlan):
            # A managed service can print credentials split across chunks.
            # Keep draining for backpressure, but never retain its raw output.
            while await reader.read(16 * 1024):
                pass
            return
        pending = bytearray()
        while True:
            chunk = await reader.read(16 * 1024)
            if not chunk:
                if pending:
                    self._append_log(record, stream_name, bytes(pending))
                return
            pending.extend(chunk)
            while True:
                newline = pending.find(b"\n")
                if newline >= 0:
                    payload = bytes(pending[: newline + 1])
                    del pending[: newline + 1]
                    self._append_log(record, stream_name, payload)
                elif len(pending) >= self._max_log_record_bytes:
                    payload = bytes(pending[: self._max_log_record_bytes])
                    del pending[: self._max_log_record_bytes]
                    self._append_log(record, stream_name, payload)
                else:
                    break

    def _append_log(
        self, record: _LaunchRecord, stream_name: str, payload: bytes
    ) -> None:
        payload = payload[-self._max_log_record_bytes :]
        text = payload.decode("utf-8", "replace")
        size = len(text.encode("utf-8"))
        while record.logs and (
            len(record.logs) >= self._max_log_records
            or record.log_bytes + size > self._max_log_bytes
        ):
            removed = record.logs.popleft()
            record.log_bytes -= len(removed.text.encode("utf-8"))
        record.log_sequence += 1
        record.logs.append(
            LogRecord(
                sequence=record.log_sequence,
                stream=stream_name,
                text=text,
                occurred_at=_now(),
            )
        )
        record.log_bytes += size

    async def _authorize_restart(self, record: _LaunchRecord) -> None:
        if not isinstance(record.plan, GrantedPlan):
            return
        request = record.plan.request
        try:
            fresh = await self.preview(request)
            self._validate_approval(fresh, request, record.approval)
            if not isinstance(fresh, GrantedPlan) or fresh.fingerprint != record.fingerprint:
                raise AuthorizationError("execution_changed", "The launch plan changed.")
            configuration = await self._host.configuration(request.subject, request.app_id)
            if managed_execution.scoped_configuration(fresh.grant, configuration) != record.configuration:
                raise AuthorizationError("execution_changed", "The configuration changed.")
        except (AppEngineError, OSError, ValueError):
            raise LaunchError("restart_denied", "The managed launch requires fresh authorization.") from None

    async def _watch(self, record: _LaunchRecord) -> None:
        process = record.process
        if process is None:
            return
        deadline = record.execution_deadline
        if deadline is None:
            return_code = await process.wait()
        else:
            try:
                return_code = await asyncio.wait_for(process.wait(), deadline - asyncio.get_running_loop().time())
            except asyncio.TimeoutError:
                return_code = None
        async with record.stop_lock:
            if record.state in {RuntimeState.STOPPING, RuntimeState.STOPPED}:
                return
            await self._transition(record, RuntimeState.STOPPING, "Cleaning up the supervised process")
            await self._terminate_process(record)
            await self._drain_streams(record)
            idle_task = record.idle_task
            if idle_task is not None and idle_task is not asyncio.current_task():
                idle_task.cancel()
            if deadline is not None and (return_code is None or asyncio.get_running_loop().time() >= deadline):
                await self._fail(record, RuntimeFailure("execution_deadline", "The managed execution deadline expired."))
                self._remove_active(record)
                return
            if (
                record.restart_count < self._max_crash_restarts
                and self._active.get(record.scope_key) == record.launch_id
            ):
                record.restart_count += 1
                record.failure = None
                await self._transition(
                    record,
                    RuntimeState.STARTING,
                    f"Restarting app after unexpected exit {return_code}",
                )
                try:
                    await self._activate(record)
                except AppEngineError as exc:
                    await self._terminate_process(record)
                    await self._drain_streams(record)
                    await self._fail(
                        record,
                        RuntimeFailure(
                            exc.code,
                            exc.message,
                            exc.remediation,
                        ),
                    )
                    self._remove_active(record)
                    return
                await self._transition(record, RuntimeState.READY, "App is ready")
                record.watcher = asyncio.create_task(self._watch(record))
                self._schedule_idle(record)
                return
            failure = RuntimeFailure(
                "process_exited",
                f"The app process exited unexpectedly with code {return_code}.",
                "Check the app logs and restart it.",
            )
            await self._fail(record, failure)
            self._remove_active(record)

    def _schedule_idle(self, record: _LaunchRecord) -> None:
        runtime = record.target.runtime
        previous = record.idle_task
        if previous is not None and previous is not asyncio.current_task():
            previous.cancel()
        record.idle_task = None
        if (
            runtime is None
            or runtime.idle_timeout_seconds <= 0
            or record.leases > 0
            or not record.idle_armed
            or record.state is not RuntimeState.READY
        ):
            return
        record.idle_task = asyncio.create_task(
            self._idle_stop(record, runtime.idle_timeout_seconds)
        )

    async def _idle_stop(self, record: _LaunchRecord, delay: float) -> None:
        current = asyncio.current_task()
        retry = False
        try:
            await asyncio.sleep(delay)
            async with record.stop_lock:
                if (
                    record.leases != 0
                    or record.state is not RuntimeState.READY
                    or self._active.get(record.scope_key) != record.launch_id
                ):
                    return
                result = await self._stop_locked(record, StopReason.IDLE)
                retry = not result.stopped
        except asyncio.CancelledError:
            return
        finally:
            if record.idle_task is current:
                record.idle_task = None
        if retry:
            self._schedule_idle(record)

    @staticmethod
    def _disarm_idle(record: _LaunchRecord) -> None:
        record.idle_armed = False
        idle_task = record.idle_task
        record.idle_task = None
        if idle_task is not None and idle_task is not asyncio.current_task():
            idle_task.cancel()

    async def _transition(
        self, record: _LaunchRecord, state: RuntimeState, message: str
    ) -> None:
        record.state = state
        record.event_sequence += 1
        event = RuntimeEvent(
            sequence=record.event_sequence,
            launch_id=record.launch_id,
            state=state,
            occurred_at=_now(),
            message=message,
            failure=record.failure,
        )
        record.events.append(event)
        try:
            await self._host.record_event(event)
        except Exception:
            # Observability is best-effort.  A host event sink outage must not
            # strand or duplicate supervised operating-system processes.
            pass
        finally:
            async with record.changed:
                record.changed.notify_all()

    async def _fail(
        self, record: _LaunchRecord, failure: RuntimeFailure
    ) -> None:
        record.failure = failure
        await self._transition(record, RuntimeState.FAILED, failure.message)

    async def _terminate_process(self, record: _LaunchRecord) -> None:
        process = record.process
        if isinstance(process, IsolatedProcess):
            await process.stop()
            return
        group_id = record.process_group_id
        if process is None or group_id is None:
            return
        self._signal_group_id(group_id, signal.SIGTERM)
        deadline = asyncio.get_running_loop().time() + self._stop_grace_seconds
        while self._group_alive(group_id):
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                self._signal_group_id(group_id, _FORCE_SIGNAL)
                break
            await asyncio.sleep(min(0.02, remaining))
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), self._stop_grace_seconds)
            except asyncio.TimeoutError:
                self._signal_group_id(group_id, _FORCE_SIGNAL)
        if group_id in self._ledger and not self._group_alive(group_id):
            del self._ledger[group_id]
            self._save_ledger()

    @staticmethod
    def _signal_group(process: asyncio.subprocess.Process, sig: signal.Signals) -> None:
        ProcessLifecycleManager._signal_group_id(process.pid, sig)

    @staticmethod
    def _signal_group_id(group_id: int, sig: signal.Signals) -> None:
        if os.name == "nt":
            # Windows has no killpg. taskkill /T terminates descendants as well
            # as the leader, including preparation commands that time out.
            subprocess.run(
                ["taskkill", "/PID", str(group_id), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
            return
        try:
            os.killpg(group_id, sig)
        except ProcessLookupError:
            return

    @staticmethod
    def _group_alive(group_id: int) -> bool:
        try:
            if os.name == "nt":
                os.kill(group_id, 0)
            else:
                os.killpg(group_id, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as exc:
            # Windows reports a nonexistent PID as ERROR_INVALID_PARAMETER
            # rather than mapping it to ProcessLookupError.
            if os.name == "nt" and getattr(exc, "winerror", None) in {6, 87, 1168}:
                return False
            raise
        return True

    async def _drain_streams(self, record: _LaunchRecord) -> None:
        current = asyncio.current_task()
        loop = asyncio.get_running_loop()
        # A test client or embedded host can dispose its event loop between
        # runtime lifespans. Finished readers from that loop cannot be awaited
        # by this loop (Python 3.10/3.11 reject the cross-loop future).
        tasks = [task for task in record.stream_tasks
                 if task is not current and task.get_loop() is loop]
        if tasks:
            gathering = asyncio.gather(*tasks, return_exceptions=True)
            try:
                await asyncio.wait_for(
                    gathering, timeout=max(0.1, self._stop_grace_seconds)
                )
            except asyncio.TimeoutError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _stop_for_replacement(self, record: _LaunchRecord, authorize=None) -> None:
        async with record.stop_lock:
            _check_launch(authorize)
            result = await self._stop_locked(record, StopReason.RESTART)
        if record.execution_reserved and not result.stopped:
            raise AppCapacityError(
                "The existing execution for this scope could not be stopped.",
                remediation="Retry after the existing execution has stopped.",
            )

    def _reserve_execution(self, app_id: AppId) -> bool:
        limit = self._max_active_executions_per_app
        if limit is None:
            return False
        active = self._active_executions.get(app_id, 0)
        if active >= limit:
            raise AppCapacityError(
                remediation="Wait for an active app session to stop, then retry.",
                context=(("app_id", str(app_id)), ("limit", str(limit))),
            )
        self._active_executions[app_id] = active + 1
        return True

    def _release_execution(self, app_id: AppId) -> None:
        active = self._active_executions.get(app_id, 0)
        if active <= 1:
            self._active_executions.pop(app_id, None)
        else:
            self._active_executions[app_id] = active - 1

    def _release_record_execution(self, record: _LaunchRecord) -> None:
        if record.execution_reserved:
            record.execution_reserved = False
            self._release_execution(record.scope_key.app_id)

    def _remove_active(self, record: _LaunchRecord) -> None:
        if record.execution_reserved and record.process is not None and record.process.returncode is None:
            # A failed cleanup still occupies this slot and must remain
            # discoverable by the next stop or shutdown attempt.
            return
        if self._active.get(record.scope_key) == record.launch_id:
            self._active.pop(record.scope_key, None)
        if isinstance(record.plan, GrantedPlan):
            # Completed records remain available for status and events.
            record.configuration = ResolvedConfiguration(record.scope_key.app_id, ())
            if record.endpoint is not None:
                record.endpoint = replace(record.endpoint, proxy_token=None)
        self._release_record_execution(record)

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def _record(self, launch_id: LaunchId) -> _LaunchRecord:
        try:
            return self._records[launch_id]
        except KeyError:
            raise LaunchError(
                "launch_not_found",
                f"Launch {launch_id!s} is unknown.",
                remediation="Use a launch identifier returned by this runtime.",
            ) from None


__all__ = ["APP_CAPACITY_ERROR", "AppCapacityError", "ProcessLifecycleManager"]
