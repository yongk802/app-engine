"""Standalone composition root and local host adapter for app-engine."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import __version__
from .catalog import ImmutableAppCatalog
from .contracts import (
    AppEngineRuntime,
    AppId,
    AppSource,
    AppStateStore,
    Authorization,
    CatalogKey,
    ConfigurationResult,
    ConfigurationValue,
    HostAdapter,
    HostCapabilityProviders,
    HostSubject,
    LaunchRequest,
    ResolvedConfiguration,
    RuntimeEvent,
    ShutdownReport,
    StudioRoot,
)
from .gateway import DefaultAppGateway, _finish_cleanup
from .lifecycle import ProcessLifecycleManager
from .managed_execution import GrantedPlan
from .manifest import APP_ID_RE
from .providers import ProviderRegistry
from .studio import PortableStudioService


class _NoCapabilities(HostCapabilityProviders):
    def names(self) -> tuple[str, ...]:
        return ()


class _FileStateStore(AppStateStore):
    def __init__(self, path: Path, *, maximum_bytes: int = 1024 * 1024) -> None:
        self._path = path
        self._maximum_bytes = maximum_bytes

    async def load(self) -> bytes:
        try:
            return await asyncio.to_thread(self._path.read_bytes)
        except FileNotFoundError:
            return b"{}"

    async def save(self, content: bytes) -> None:
        if len(content) > self._maximum_bytes:
            raise ValueError("app state exceeds the configured size limit")
        await asyncio.to_thread(self._save, content)

    def _save(self, content: bytes) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # A private, exclusive inode from creation, even for a permissive umask.
        fd, name = tempfile.mkstemp(dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
            os.replace(temporary, self._path)
        finally:
            temporary.unlink(missing_ok=True)


class LocalHostAdapter(HostAdapter):
    """Single-user file-backed host used by the distributable standalone app."""

    def __init__(
        self,
        *,
        apps_roots: tuple[Path, ...],
        state_root: Path,
        subject: HostSubject | None = None,
        trusted_roots: tuple[Path, ...] = (),
        studio_roots: tuple[StudioRoot, ...] | None = None,
        subject_policy: Callable[[HostSubject], bool] | None = None,
        approved_code: Callable[[str], bool] | None = None,
        approved_package: Callable[[str], bool] | None = None,
        event_sink: Callable[[RuntimeEvent], None] | None = None,
    ) -> None:
        self.subject = subject or HostSubject("local", "admin")
        self._subject_policy = subject_policy
        self._approved_code = approved_code
        self._approved_package = approved_package
        self._apps_roots = tuple(Path(root).expanduser().resolve(strict=False) for root in apps_roots)
        self._state_root = Path(state_root).expanduser().resolve(strict=False)
        self._trusted_roots = tuple(Path(root).expanduser().resolve(strict=False) for root in trusted_roots)
        default_studio = tuple(
            StudioRoot(root=root, inspect=True, create=True, write=True)
            for root in self._apps_roots
        )
        self._studio_roots = studio_roots if studio_roots is not None else default_studio
        self.recorded_events: deque[RuntimeEvent] = deque(maxlen=256)
        self._event_sink = event_sink

    async def sources(self, subject: HostSubject) -> tuple[AppSource, ...]:
        self._require_subject(subject)
        count = len(self._apps_roots)
        return tuple(
            AppSource(
                kind="trusted" if self._contained(root, self._trusted_roots) else "external",
                root=root,
                priority=count - index,
            )
            for index, root in enumerate(self._apps_roots)
        )

    async def configuration(
        self, subject: HostSubject, app_id: AppId
    ) -> ResolvedConfiguration:
        self._require_subject(subject)
        path = self._configuration_path(subject, app_id)
        try:
            raw = await asyncio.to_thread(path.read_text, "utf-8")
            payload = json.loads(raw)
        except FileNotFoundError:
            return ResolvedConfiguration(app_id=app_id, values=())
        except (OSError, json.JSONDecodeError, TypeError):
            return ResolvedConfiguration(app_id=app_id, values=())
        items = payload.get("values") if isinstance(payload, dict) else None
        # Malformed entries cannot satisfy a required secret, even after a
        # partial save. In particular the string "false" must not become True.
        values = tuple(
            ConfigurationValue(item["key"], item["value"], item.get("secret", False))
            for item in (items if isinstance(items, list) else ())
            if isinstance(item, dict) and isinstance(item.get("key"), str)
            and isinstance(item.get("value"), str) and isinstance(item.get("secret", False), bool)
        )
        return ResolvedConfiguration(app_id=app_id, values=values)

    async def save_configuration(
        self,
        subject: HostSubject,
        app_id: AppId,
        values: tuple[ConfigurationValue, ...],
    ) -> ConfigurationResult:
        self._require_subject(subject)
        path = self._configuration_path(subject, app_id)
        payload = {
            "values": [
                {"key": value.key, "value": value.value, "secret": value.secret}
                for value in values
            ]
        }
        # Keep the studio's per-subject merge lock until the writer is quiescent.
        await _finish_cleanup(asyncio.to_thread(
            _FileStateStore(path)._save,
            (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"),
        ))
        return ConfigurationResult(
            app_id=app_id, saved_keys=tuple(value.key for value in values)
        )

    async def authorize(self, subject: HostSubject, plan) -> Authorization:
        self._require_subject(subject)
        if not plan.steps:
            return Authorization(allowed=True, approval_required=False)
        trusted = all(
            self._contained(step.cwd, self._trusted_roots) for step in plan.steps
        )
        if not trusted and isinstance(plan, GrantedPlan):
            if self._approved_package is not None:
                trusted = await asyncio.to_thread(self._approved_package, plan.code_approval_key)
        elif not trusted and self._approved_code is not None:
            trusted = await asyncio.to_thread(self._approved_code, str(plan.request.app_id))
        return Authorization(
            allowed=True,
            approval_required=not trusted,
            reason="External process plans require approval." if not trusted else "",
        )

    async def record_event(self, event: RuntimeEvent) -> None:
        self.recorded_events.append(event)
        if self._event_sink is not None:
            self._event_sink(event)

    async def resolve_app_state(
        self, subject: HostSubject, app_id: AppId
    ) -> AppStateStore:
        self._require_subject(subject)
        self._validate_app_id(app_id)
        return _FileStateStore(
            self._state_root / "app-state" / self._subject_key(subject) / f"{app_id}.json"
        )

    async def studio_roots(self, subject: HostSubject) -> tuple[StudioRoot, ...]:
        self._require_subject(subject)
        return self._studio_roots

    def capability_providers(self) -> HostCapabilityProviders:
        return _NoCapabilities()

    def _configuration_path(self, subject: HostSubject, app_id: AppId) -> Path:
        self._validate_app_id(app_id)
        return self._state_root / "configuration" / self._subject_key(subject) / f"{app_id}.json"

    @staticmethod
    def _subject_key(subject: HostSubject) -> str:
        return hashlib.sha256(subject.subject_id.encode("utf-8")).hexdigest()

    def _require_subject(self, subject: HostSubject) -> None:
        if subject != self.subject and not (self._subject_policy and self._subject_policy(subject)):
            raise PermissionError("standalone app-engine subject mismatch")

    @staticmethod
    def _validate_app_id(app_id: AppId) -> None:
        if APP_ID_RE.fullmatch(str(app_id)) is None:
            raise ValueError("invalid app id")

    @staticmethod
    def _contained(path: Path, roots: tuple[Path, ...]) -> bool:
        resolved = Path(path).resolve(strict=False)
        for root in roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False


class DefaultAppEngineRuntime(AppEngineRuntime):
    """One in-process kernel shared by standalone hosts and Atrium."""

    def __init__(
        self,
        *,
        host: HostAdapter,
        subject: HostSubject,
        runtime_root: Path,
        catalog_key: CatalogKey = CatalogKey("default"),
        providers: ProviderRegistry | None = None,
        authorize_backend=None,
        reviewer=None,
        max_active_executions_per_app: int | None = None,
    ) -> None:
        self.host = host
        self.subject = subject
        self.catalog_key = catalog_key
        self.providers = providers or ProviderRegistry()
        self.catalog = ImmutableAppCatalog(reviewer=reviewer)
        self.lifecycle = ProcessLifecycleManager(
            catalog=self.catalog,
            catalog_key=catalog_key,
            host=host,
            runtime_root=runtime_root,
            max_active_executions_per_app=max_active_executions_per_app,
        )
        self.gateway = DefaultAppGateway(
            catalog=self.catalog,
            lifecycle=self.lifecycle,
            catalog_key=catalog_key,
            authorize_backend=authorize_backend,
        )
        self.studio = PortableStudioService(
            host=host,
            catalog=self.catalog,
            catalog_key=catalog_key,
            providers=self.providers,
        )
        self._started = False
        self._closed = False
        self.reaped_on_start = 0

    async def start(self) -> None:
        if self._started:
            return
        if self._closed:
            raise RuntimeError("app-engine runtime is closed")
        await self.catalog.configure(
            self.catalog_key, await self.host.sources(self.subject)
        )
        self._started = True
        self.reaped_on_start = len(await self.lifecycle.recover())
        for app in self.catalog.snapshot(self.catalog_key).apps:
            for target in app.manifest.targets:
                if target.runtime is None or not target.runtime.autostart:
                    continue
                request = LaunchRequest(
                    app_id=app.manifest.app_id,
                    target_id=target.target_id,
                    subject=self.subject,
                )
                plan = await self.lifecycle.preview(request)
                if not plan.approval_required:
                    await self.lifecycle.launch(request, approval=None)

    async def close(self, grace_seconds: float) -> ShutdownReport:
        if self._closed:
            return ShutdownReport((), ())
        try:
            stopped = await self.gateway.shutdown(grace_seconds=grace_seconds)
        finally:
            # Autostarts have no gateway lease. Always join their shutdown
            # before propagating a gateway error or caller cancellation.
            remaining = await _finish_cleanup(self.lifecycle.shutdown())
        stopped += tuple(item for item in remaining if item not in stopped)
        active = self.lifecycle.active_launch_ids()
        incomplete = tuple(item for item in active if item not in stopped)
        self._closed = not incomplete
        return ShutdownReport(stopped_launch_ids=stopped, incomplete_launch_ids=incomplete)

    def diagnostics(self) -> dict[str, object]:
        generation = 0
        if self._started:
            generation = self.catalog.snapshot(self.catalog_key).generation
        return {
            "package_version": __version__,
            "module_path": str(Path(__file__).resolve()),
            "catalog_generation": generation,
            "active_launch_count": len(self.lifecycle.active_launch_ids()),
            "provider_kinds": self.providers.kinds(),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }


__all__ = ["DefaultAppEngineRuntime", "LocalHostAdapter"]
