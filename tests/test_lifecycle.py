"""Behavioral contract for the managed-process lifecycle supervisor.

These tests intentionally use real, short-lived Python child processes.  The
only fakes are the host boundary and the immutable catalog boundary; process
execution, HTTP readiness, log capture, cache invalidation, and shutdown are
observed end to end.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app_engine.contracts import (
    AppCatalog,
    AppId,
    AppManifest,
    AppMetadata,
    ApprovalReceipt,
    AppSource,
    AppStateStore,
    Authorization,
    AuthorizationError,
    BrowserPolicy,
    CacheStatus,
    CatalogApp,
    CatalogEvent,
    CatalogKey,
    CatalogSnapshot,
    CommandStep,
    ConfigurationField,
    ConfigurationType,
    ConfigurationValue,
    EnvironmentBinding,
    EnvironmentSource,
    HealthCheckError,
    HealthSpec,
    HostAdapter,
    HostCapabilityProviders,
    HostSubject,
    InstanceId,
    LaunchError,
    LaunchHandle,
    LaunchId,
    LaunchRequest,
    ManifestInspection,
    PlanFingerprint,
    PreparationError,
    ProcessScope,
    ResolvedConfiguration,
    RuntimeSpec,
    RuntimeState,
    StopReason,
    StudioRoot,
    TargetId,
    TargetSpec,
    ToolchainError,
)


class _MemoryState(AppStateStore):
    def __init__(self) -> None:
        self.content = b""

    async def load(self) -> bytes:
        return self.content

    async def save(self, content: bytes) -> None:
        self.content = content


class _NoCapabilities(HostCapabilityProviders):
    def names(self) -> tuple[str, ...]:
        return ()


class _Host(HostAdapter):
    def __init__(self, *, approval_required: bool = False) -> None:
        self.approval_required = approval_required
        self.recorded_events = []

    async def sources(self, subject: HostSubject) -> tuple[AppSource, ...]:
        return ()

    async def configuration(
        self, subject: HostSubject, app_id: AppId
    ) -> ResolvedConfiguration:
        return ResolvedConfiguration(app_id=app_id, values=())

    async def authorize(self, subject: HostSubject, plan) -> Authorization:
        return Authorization(
            allowed=True,
            approval_required=self.approval_required,
            reason="External app commands require approval"
            if self.approval_required
            else "",
        )

    async def record_event(self, event) -> None:
        self.recorded_events.append(event)

    async def resolve_app_state(
        self, subject: HostSubject, app_id: AppId
    ) -> AppStateStore:
        return _MemoryState()

    async def studio_roots(
        self, subject: HostSubject
    ) -> tuple[StudioRoot, ...]:
        return ()

    def capability_providers(self) -> HostCapabilityProviders:
        return _NoCapabilities()


class _Catalog(AppCatalog):
    def __init__(self, *manifests: AppManifest) -> None:
        self.key = CatalogKey("test")
        self.current = CatalogSnapshot(
            key=self.key,
            generation=1,
            apps=tuple(
                CatalogApp(
                    manifest=manifest,
                    source=AppSource(
                        kind="test", root=manifest.root.parent, priority=index
                    ),
                    compatible=True,
                )
                for index, manifest in enumerate(manifests)
            ),
            rejections=(),
            created_at=datetime.now(timezone.utc),
        )

    async def configure(
        self, catalog_key: CatalogKey, sources: tuple[AppSource, ...]
    ) -> CatalogSnapshot:
        return self.current

    def snapshot(self, catalog_key: CatalogKey) -> CatalogSnapshot:
        assert catalog_key == self.key
        return self.current

    async def inspect(self, app_root: Path) -> ManifestInspection:
        raise AssertionError("lifecycle must read the catalog snapshot")

    async def refresh(self, catalog_key: CatalogKey) -> CatalogSnapshot:
        return self.current

    async def events(self, catalog_key: CatalogKey):
        if False:
            yield CatalogEvent(catalog_key, 1, ())


def _manager_type():
    try:
        from app_engine.lifecycle import ProcessLifecycleManager
    except ImportError as exc:
        pytest.fail(
            "app_engine.lifecycle.ProcessLifecycleManager is not implemented: "
            f"{exc}"
        )
    return ProcessLifecycleManager


def _write_server(root: Path) -> None:
    (root / "server.py").write_text(
        """
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingTCPServer

delay = float(os.environ.get("READY_DELAY", "0"))
if delay:
    time.sleep(delay)

record = os.environ.get("ARGV_RECORD")
if record:
    Path(record).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
port_record = os.environ.get("PORT_RECORD")
if port_record:
    Path(port_record).write_text(os.environ["PORT"], encoding="utf-8")
env_record = os.environ.get("ENV_RECORD")
if env_record:
    Path(env_record).write_text(json.dumps(sorted(os.environ)), encoding="utf-8")
child_record = os.environ.get("CHILD_PID_RECORD")
if child_record:
    child = subprocess.Popen([
        sys.executable,
        "-c",
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
    ])
    Path(child_record).write_text(str(child.pid), encoding="utf-8")
crash_record = os.environ.get("CRASH_RECORD")
if crash_record and not Path(crash_record).exists():
    Path(crash_record).write_text("first", encoding="utf-8")
    # The first health probe must observe READY before the planned crash.
    # Busy macOS CI runners can need more than 150 ms to issue that probe.
    threading.Timer(0.75, lambda: os._exit(7)).start()

for number in range(int(os.environ.get("LOG_LINES", "0"))):
    print(f"stdout-{number}", flush=True)
if os.environ.get("LOG_BYTES"):
    print("x" * int(os.environ["LOG_BYTES"]), flush=True)
if int(os.environ.get("LOG_LINES", "0")):
    time.sleep(0.05)
print("stderr-final", file=sys.stderr, flush=True)

token_record = os.environ.get("TOKEN_RECORD")
if token_record:
    Path(token_record).write_text(os.environ["APP_PROXY_TOKEN"], encoding="utf-8")

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if token_record and self.headers.get("X-App-Proxy-Token") != os.environ["APP_PROXY_TOKEN"]:
            self.send_error(403)
        elif self.path == "/health":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        return

server = ThreadingTCPServer(("127.0.0.1", int(os.environ["PORT"])), Handler)

def stop(signum, frame):
    marker = os.environ.get("STOP_RECORD")
    if marker:
        Path(marker).write_text("stopped", encoding="utf-8")
    threading.Thread(target=server.shutdown, daemon=True).start()

signal.signal(signal.SIGTERM, stop)
server.serve_forever()
server.server_close()
""".lstrip(),
        encoding="utf-8",
    )


def _write_counter(root: Path) -> None:
    (root / "counter.py").write_text(
        """
import sys
from pathlib import Path

counter = Path(sys.argv[1])
value = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
counter.write_text(str(value + 1), encoding="utf-8")
Path(sys.argv[2]).write_text("prepared", encoding="utf-8")
""".lstrip(),
        encoding="utf-8",
    )


def _manifest(
    root: Path,
    *,
    app_id: str = "demo",
    scope: ProcessScope = ProcessScope.PER_USER,
    start: CommandStep | None = None,
    install: tuple[CommandStep, ...] = (),
    build: tuple[CommandStep, ...] = (),
    health_timeout: float = 2.0,
) -> AppManifest:
    root.mkdir(parents=True, exist_ok=True)
    _write_server(root)
    runtime = RuntimeSpec(
        driver="process",
        scope=scope,
        install=install,
        build=build,
        start=start
        or CommandStep(argv=(sys.executable, "server.py"), cwd="."),
        health=HealthSpec(
            kind="http",
            path="/health",
            timeout_seconds=health_timeout,
            interval_seconds=0.02,
        ),
        idle_timeout_seconds=60,
        autostart=False,
    )
    return AppManifest(
        manifest_version=2,
        app_id=AppId(app_id),
        label="Demo",
        icon="D",
        root=root,
        default_target=TargetId("web"),
        targets=(
            TargetSpec(target_id=TargetId("web"), kind="web", runtime=runtime),
        ),
        configuration=(),
        metadata=AppMetadata(),
        browser=BrowserPolicy(),
    )


def _manager(
    tmp_path: Path,
    manifest: AppManifest,
    *,
    host: _Host | None = None,
    max_log_records: int = 100,
    isolation_policy=None,
    others: tuple[AppManifest, ...] = (),
    max_active_executions_per_app: int | None = None,
):
    catalog = _Catalog(manifest, *others)
    manager = _manager_type()(
        catalog=catalog,
        catalog_key=catalog.key,
        host=host or _Host(),
        runtime_root=tmp_path / "runtime",
        max_log_records=max_log_records,
        stop_grace_seconds=0.75,
        isolation_policy=isolation_policy,
        max_active_executions_per_app=max_active_executions_per_app,
    )
    return manager


def test_managed_health_probe_ignores_host_proxy_settings(monkeypatch):
    from app_engine.lifecycle import ProcessLifecycleManager

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        assert ProcessLifecycleManager._health_status(
            f"http://127.0.0.1:{server.server_port}/health"
        ) == 200
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_stream_cleanup_ignores_completed_readers_from_an_old_event_loop():
    from app_engine.lifecycle import ProcessLifecycleManager

    old_loop = asyncio.new_event_loop()
    try:
        async def finished_reader():
            return None

        old_task = old_loop.create_task(finished_reader())
        old_loop.run_until_complete(old_task)
    finally:
        old_loop.close()

    manager = SimpleNamespace(_stop_grace_seconds=0.1)
    record = SimpleNamespace(stream_tasks=[old_task])
    asyncio.run(ProcessLifecycleManager._drain_streams(manager, record))


@pytest.mark.asyncio
async def test_audit_mode_records_each_host_command_without_command_secrets(
    tmp_path, caplog
):
    from app_engine.process_isolation import ProcessIsolationPolicy

    root = tmp_path / "app"
    root.mkdir()
    _write_counter(root)
    install = CommandStep(
        argv=(sys.executable, "counter.py", "install.count", "install.out"),
        outputs=("install.out",),
    )
    build = CommandStep(
        argv=(sys.executable, "counter.py", "build.count", "build.out"),
        outputs=("build.out",),
    )
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "PRIVATE_VALUE", EnvironmentSource.LITERAL, "secret-canary"
            ),
        ),
    )
    manager = _manager(
        tmp_path,
        _manifest(root, install=(install,), build=(build,), start=start),
        isolation_policy=ProcessIsolationPolicy.from_value("audit"),
    )

    with caplog.at_level("WARNING", logger="app_engine.process_isolation"):
        handle = await manager.launch(_request(), approval=None)
        await manager.stop(handle.launch_id, StopReason.USER)

    evidence = [
        json.loads(record.message.removeprefix("managed_process_isolation "))
        for record in caplog.records
        if record.message.startswith("managed_process_isolation ")
    ]
    assert [item["phase"] for item in evidence] == ["install", "build", "start"]
    assert all(
        item["mode"] == "audit" and item["decision"] == "host_process"
        for item in evidence
    )
    assert all(
        item["app_id"] == "demo" and item["target_id"] == "web"
        for item in evidence
    )
    assert "secret-canary" not in caplog.text


@pytest.mark.asyncio
async def test_enforce_mode_refuses_install_before_any_host_command(tmp_path):
    from app_engine.process_isolation import ProcessIsolationPolicy

    root = tmp_path / "app"
    root.mkdir()
    _write_counter(root)
    install = CommandStep(
        argv=(sys.executable, "counter.py", "install.count", "install.out"),
        outputs=("install.out",),
    )
    manager = _manager(
        tmp_path,
        _manifest(root, install=(install,)),
        isolation_policy=ProcessIsolationPolicy.from_value("enforce"),
    )

    with pytest.raises(PreparationError, match="isolated runner") as caught:
        await manager.launch(_request(), approval=None)
    assert caught.value.code == "isolated_runner_unavailable"
    assert not (root / "install.count").exists()


@pytest.mark.asyncio
async def test_blocked_app_cannot_preview_or_launch(tmp_path):
    from app_engine.process_isolation import IsolationMode, ProcessIsolationPolicy

    root = tmp_path / "app"
    root.mkdir()
    _write_counter(root)
    manager = _manager(
        tmp_path,
        _manifest(root),
        isolation_policy=ProcessIsolationPolicy(
            IsolationMode.ENFORCE,
            blocked_app_ids=frozenset({"demo"}),
        ),
    )
    for operation in (manager.preview, lambda request: manager.launch(request, None)):
        with pytest.raises(LaunchError) as caught:
            await operation(_request())
        assert caught.value.code == "app_launch_blocked"
    assert manager.active_launch_ids() == ()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="Unix directory modes")
async def test_enforced_runtime_directories_are_group_scoped(tmp_path):
    from app_engine.process_isolation import ProcessIsolationPolicy

    root = tmp_path / "app"
    manifest = _manifest(root)
    manager = _manager(
        tmp_path, manifest,
        isolation_policy=ProcessIsolationPolicy.from_value("enforce"),
    )
    plan = await manager.preview(_request())
    data_dir, build_dir = manager._runtime_dirs(plan, manifest)
    assert data_dir.stat().st_mode & 0o777 == 0o770
    assert build_dir.stat().st_mode & 0o777 == 0o770


@pytest.mark.asyncio
async def test_enforce_mode_refuses_start_before_any_host_command(tmp_path):
    from app_engine.process_isolation import ProcessIsolationPolicy

    root = tmp_path / "app"
    argv_record = tmp_path / "started"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "ARGV_RECORD", EnvironmentSource.LITERAL, str(argv_record)
            ),
        ),
    )
    host = _Host()
    manager = _manager(
        tmp_path,
        _manifest(root, start=start),
        host=host,
        isolation_policy=ProcessIsolationPolicy.from_value("enforce"),
    )

    with pytest.raises(LaunchError, match="isolated runner") as caught:
        await manager.launch(_request(), approval=None)
    assert caught.value.code == "isolated_runner_unavailable"
    assert not argv_record.exists()
    assert host.recorded_events[-1].failure.code == "isolated_runner_unavailable"


@pytest.mark.asyncio
async def test_enforce_mode_never_falls_back_when_broker_fails(tmp_path, monkeypatch):
    from app_engine import lifecycle
    from app_engine.process_isolation import ProcessIsolationPolicy

    root = tmp_path / "app"
    root.mkdir()
    (root / "server.py").write_text("raise RuntimeError('must not execute')\n")
    manager = _manager(
        tmp_path,
        _manifest(root, start=CommandStep(argv=(sys.executable, "server.py"))),
        isolation_policy=ProcessIsolationPolicy.from_value("enforce"),
    )
    attempted = []

    async def broker_failure(request):
        attempted.append(request)
        raise ConnectionRefusedError("broker unavailable")

    async def forbidden_host_spawn(*args, **kwargs):
        pytest.fail("enforce used the host subprocess path")

    monkeypatch.setattr(lifecycle.IsolatedProcess, "start", broker_failure)
    monkeypatch.setattr(lifecycle.asyncio, "create_subprocess_exec", forbidden_host_spawn)
    with pytest.raises(LaunchError, match="isolated runner"):
        await manager.launch(_request(), approval=None)
    assert len(attempted) == 1
    assert attempted[0]["phase"] == "start"
    assert attempted[0]["plan"]["cwd"] == "/workspace"


def _request(
    *,
    app_id: str = "demo",
    user: str = "alice",
    instance: str | None = "window-1",
    force_rebuild: bool = False,
) -> LaunchRequest:
    return LaunchRequest(
        app_id=AppId(app_id),
        target_id=TargetId("web"),
        subject=HostSubject(subject_id=user, role="user"),
        instance_id=InstanceId(instance) if instance else None,
        force_rebuild=force_rebuild,
    )


async def _stop_distinct(manager, handles: tuple[LaunchHandle, ...]) -> None:
    seen: set[LaunchId] = set()
    for handle in handles:
        if handle.launch_id not in seen:
            seen.add(handle.launch_id)
            await manager.stop(handle.launch_id, StopReason.SHUTDOWN)


@pytest.mark.asyncio
async def test_launch_executes_argv_directly_without_shell_interpretation(tmp_path):
    root = tmp_path / "app"
    argv_record = tmp_path / "argv.json"
    injected = tmp_path / "shell-injected"
    start = CommandStep(
        argv=(
            sys.executable,
            "server.py",
            "$PORT",
            ";",
            "touch",
            str(injected),
        ),
        environment=(
            EnvironmentBinding(
                "ARGV_RECORD", EnvironmentSource.LITERAL, str(argv_record)
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(root, start=start))

    handle = await manager.launch(_request(), approval=None)
    try:
        assert handle.initial_state is RuntimeState.READY
        assert json.loads(argv_record.read_text(encoding="utf-8")) == [
            "$PORT",
            ";",
            "touch",
            str(injected),
        ]
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)

    assert not injected.exists()


@pytest.mark.asyncio
async def test_preview_rejects_cwd_that_escapes_the_app_root(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    start = CommandStep(argv=(sys.executable, "server.py"), cwd="../outside")
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    with pytest.raises(LaunchError) as raised:
        await manager.preview(_request())

    assert raised.value.code
    assert raised.value.remediation
    assert "cwd" in raised.value.message.lower()


@pytest.mark.asyncio
async def test_preview_rejects_relative_executable_that_escapes_app_root(tmp_path):
    outside_tool = tmp_path / "outside-tool"
    outside_tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    outside_tool.chmod(0o755)
    start = CommandStep(argv=("../outside-tool",), cwd=".")
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    with pytest.raises(LaunchError) as raised:
        await manager.preview(_request())

    assert raised.value.code
    assert raised.value.remediation
    assert "executable" in raised.value.message.lower()


@pytest.mark.asyncio
async def test_web_launch_assigns_a_free_port_and_reports_ready_endpoint(tmp_path):
    port_record = tmp_path / "port"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "PORT_RECORD", EnvironmentSource.LITERAL, str(port_record)
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    handle = await manager.launch(_request(), approval=None)
    try:
        status = await manager.status(handle.launch_id)
        assert handle.initial_state is RuntimeState.READY
        assert status.state is RuntimeState.READY
        assert status.endpoint is not None
        assert status.endpoint.host in {"127.0.0.1", "localhost", "::1"}
        assert status.endpoint.port > 0
        assert int(port_record.read_text(encoding="utf-8")) == status.endpoint.port
        response = await asyncio.to_thread(
            urllib.request.urlopen,
            f"http://127.0.0.1:{status.endpoint.port}/health",
            None,
            1,
        )
        assert response.read() == b"ok"
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_launch_hands_the_app_a_proxy_token_and_health_presents_it(tmp_path):
    token_record = tmp_path / "token"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "TOKEN_RECORD", EnvironmentSource.LITERAL, str(token_record)
            ),
            EnvironmentBinding(
                "APP_PROXY_TOKEN", EnvironmentSource.LITERAL, "manifest-chosen"
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    # The app refuses any request without the token, so READY proves the
    # health probe sent it.
    handle = await manager.launch(_request(), approval=None)
    try:
        status = await manager.status(handle.launch_id)
        assert status.state is RuntimeState.READY
        token = token_record.read_text(encoding="utf-8")
        assert len(token) >= 40 and token != "manifest-chosen"
        assert status.endpoint.proxy_token == token
        assert token not in repr(status)
        with pytest.raises(urllib.error.HTTPError) as refused:
            await asyncio.to_thread(
                urllib.request.urlopen,
                f"http://127.0.0.1:{status.endpoint.port}/health",
                None,
                1,
            )
        assert refused.value.code == 403
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_install_and_build_cache_is_invalidated_by_input_content(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    _write_counter(root)
    (root / "source.txt").write_text("one", encoding="utf-8")
    install = CommandStep(
        argv=(sys.executable, "counter.py", "install.count", "install.out"),
        step_id="install",
        inputs=("source.txt",),
        outputs=("install.out",),
    )
    build = CommandStep(
        argv=(sys.executable, "counter.py", "build.count", "build.out"),
        step_id="build",
        inputs=("source.txt",),
        outputs=("build.out",),
    )
    manager = _manager(
        tmp_path,
        _manifest(root, install=(install,), build=(build,)),
    )

    first_plan = await manager.preview(_request())
    assert first_plan.cache_status is CacheStatus.MISS
    first = await manager.launch(_request(), approval=None)
    await manager.stop(first.launch_id, StopReason.USER)

    cached_plan = await manager.preview(_request())
    assert cached_plan.cache_status is CacheStatus.HIT
    second = await manager.launch(_request(), approval=None)
    await manager.stop(second.launch_id, StopReason.USER)
    assert (root / "install.count").read_text(encoding="utf-8") == "1"
    assert (root / "build.count").read_text(encoding="utf-8") == "1"

    (root / "source.txt").write_text("two", encoding="utf-8")
    changed_plan = await manager.preview(_request())
    assert changed_plan.fingerprint != cached_plan.fingerprint
    assert changed_plan.cache_status in {CacheStatus.DIRTY, CacheStatus.MISS}
    third = await manager.launch(_request(), approval=None)
    await manager.stop(third.launch_id, StopReason.USER)
    assert (root / "install.count").read_text(encoding="utf-8") == "2"
    assert (root / "build.count").read_text(encoding="utf-8") == "2"


@pytest.mark.asyncio
async def test_shared_scope_reuses_one_warm_process_across_users(tmp_path):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", scope=ProcessScope.SHARED),
    )
    first = await manager.launch(_request(user="alice"), approval=None)
    second = await manager.launch(_request(user="bob"), approval=None)
    try:
        assert first.launch_id == second.launch_id
    finally:
        await _stop_distinct(manager, (first, second))


@pytest.mark.asyncio
async def test_per_user_scope_reuses_by_user_but_isolates_users(tmp_path):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", scope=ProcessScope.PER_USER),
    )
    first = await manager.launch(
        _request(user="alice", instance="window-1"), approval=None
    )
    same_user = await manager.launch(
        _request(user="alice", instance="window-2"), approval=None
    )
    other_user = await manager.launch(_request(user="bob"), approval=None)
    try:
        assert first.launch_id == same_user.launch_id
        assert other_user.launch_id != first.launch_id
    finally:
        await _stop_distinct(manager, (first, same_user, other_user))


@pytest.mark.asyncio
async def test_per_instance_scope_reuses_only_the_same_instance(tmp_path):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", scope=ProcessScope.PER_INSTANCE),
    )
    first = await manager.launch(_request(instance="window-1"), approval=None)
    same_instance = await manager.launch(
        _request(instance="window-1"), approval=None
    )
    other_instance = await manager.launch(
        _request(instance="window-2"), approval=None
    )
    try:
        assert first.launch_id == same_instance.launch_id
        assert other_instance.launch_id != first.launch_id
    finally:
        await _stop_distinct(manager, (first, same_instance, other_instance))


@pytest.mark.asyncio
async def test_execution_limit_contention_reserves_before_preparation(
    tmp_path, monkeypatch
):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=1,
    )
    entered = asyncio.Event()
    release = asyncio.Event()
    original_prepare = manager._prepare

    async def blocked_prepare(plan, manifest, configuration):
        entered.set()
        await release.wait()
        await original_prepare(plan, manifest, configuration)

    monkeypatch.setattr(manager, "_prepare", blocked_prepare)
    first_task = asyncio.create_task(
        manager.launch(_request(user="alice"), approval=None)
    )
    first = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        with pytest.raises(AppCapacityError) as refused:
            await asyncio.wait_for(
                manager.launch(_request(user="bob"), approval=None), timeout=2
            )
        assert refused.value.code == "app_capacity_limit"
        assert refused.value.remediation
        release.set()
        first = await asyncio.wait_for(first_task, timeout=5)
        assert (await manager.status(first.launch_id)).state is RuntimeState.READY
    finally:
        release.set()
        if not first_task.done():
            first_task.cancel()
        completed = await asyncio.gather(first_task, return_exceptions=True)
        handles = [first] if first is not None else []
        if completed and not isinstance(completed[0], BaseException):
            handles.append(completed[0])
        await _stop_distinct(manager, tuple(handles))


@pytest.mark.asyncio
async def test_execution_limit_is_per_app(tmp_path):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "demo"),
        others=(_manifest(tmp_path / "other", app_id="other"),),
        max_active_executions_per_app=1,
    )
    first = await manager.launch(_request(user="alice"), approval=None)
    other = None
    try:
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="bob"), approval=None)
        other = await manager.launch(
            _request(app_id="other", user="alice"), approval=None
        )
        assert (await manager.status(first.launch_id)).state is RuntimeState.READY
        assert (await manager.status(other.launch_id)).state is RuntimeState.READY
        assert other.launch_id != first.launch_id
    finally:
        handles = [first] if other is None else [first, other]
        await _stop_distinct(manager, tuple(handles))


@pytest.mark.asyncio
async def test_execution_limit_allows_matching_scope_reuse_at_capacity(tmp_path):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=1,
    )
    first = await manager.launch(_request(user="alice"), approval=None)
    replacement = None
    try:
        reused = await manager.launch(_request(user="alice"), approval=None)
        assert reused.launch_id == first.launch_id
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="bob"), approval=None)
        replacement = await manager.launch(
            _request(user="alice", force_rebuild=True), approval=None
        )
        assert replacement.launch_id != first.launch_id
        assert (
            await manager.status(first.launch_id)
        ).state is RuntimeState.STOPPED
        assert (
            await manager.status(replacement.launch_id)
        ).state is RuntimeState.READY
    finally:
        if replacement is not None:
            await manager.stop(replacement.launch_id, StopReason.USER)
        await manager.stop(first.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_execution_limit_enforces_sixteen_active_executions_per_app(tmp_path):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=16,
    )
    handles = []
    try:
        for index in range(16):
            handles.append(
                await manager.launch(
                    _request(user=f"user-{index}"), approval=None
                )
            )
        assert len({handle.launch_id for handle in handles}) == 16
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="overflow"), approval=None)
        await manager.stop(handles[0].launch_id, StopReason.USER)
        replacement = await manager.launch(
            _request(user="overflow"), approval=None
        )
        handles.append(replacement)
        assert replacement.launch_id != handles[0].launch_id
    finally:
        await _stop_distinct(manager, tuple(handles))


@pytest.mark.asyncio
async def test_execution_limit_reclaims_admission_after_preparation_error(tmp_path):
    marker = tmp_path / "installed-once"
    install_once = CommandStep(
        argv=(
            sys.executable,
            "-c",
            "import pathlib, sys\n"
            "marker = pathlib.Path(sys.argv[1])\n"
            "if not marker.exists():\n"
            "    marker.write_text('failed', encoding='utf-8')\n"
            "    raise SystemExit(3)\n",
            str(marker),
        )
    )
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", install=(install_once,)),
        max_active_executions_per_app=1,
    )
    with pytest.raises(PreparationError) as failed:
        await manager.launch(_request(user="alice"), approval=None)
    assert failed.value.code == "preparation_failed"
    assert manager.active_launch_ids() == ()
    assert marker.exists()
    handle = await manager.launch(_request(user="bob"), approval=None)
    try:
        assert (await manager.status(handle.launch_id)).state is RuntimeState.READY
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_execution_limit_reclaims_admission_after_launch_error(
    tmp_path, monkeypatch
):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=1,
    )
    original_spawn = manager._spawn
    attempts = 0

    async def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise LaunchError(
                "process_spawn_failed",
                "The app process could not be started.",
                remediation="Retry the launch.",
            )
        await original_spawn(*args, **kwargs)

    monkeypatch.setattr(manager, "_spawn", fail_once)
    with pytest.raises(LaunchError) as failed:
        await manager.launch(_request(user="alice"), approval=None)
    assert failed.value.code == "process_spawn_failed"
    assert manager.active_launch_ids() == ()
    [record] = manager._records.values()
    assert record.state is RuntimeState.FAILED
    assert record.failure is not None
    assert record.failure.code == "process_spawn_failed"
    handle = await manager.launch(_request(user="bob"), approval=None)
    try:
        assert (await manager.status(handle.launch_id)).state is RuntimeState.READY
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_execution_limit_reclaims_admission_after_preparation_cancellation(
    tmp_path, monkeypatch
):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=1,
    )
    entered = asyncio.Event()
    original_prepare = manager._prepare

    async def blocked_prepare(plan, manifest, configuration):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "_prepare", blocked_prepare)
    task = asyncio.create_task(
        manager.launch(_request(user="alice"), approval=None)
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(manager, "_prepare", original_prepare)
        assert manager.active_launch_ids() == ()
        assert manager._records == {}
        handle = await manager.launch(_request(user="bob"), approval=None)
        try:
            assert (
                await manager.status(handle.launch_id)
            ).state is RuntimeState.READY
        finally:
            await manager.stop(handle.launch_id, StopReason.USER)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_execution_limit_reclaims_admission_after_startup_cancellation(
    tmp_path, monkeypatch
):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        max_active_executions_per_app=1,
    )
    entered = asyncio.Event()
    original_health = manager._wait_for_health

    async def blocked_health(record, target):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "_wait_for_health", blocked_health)
    task = asyncio.create_task(
        manager.launch(_request(user="alice"), approval=None)
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        [record] = manager._records.values()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(manager, "_wait_for_health", original_health)
        assert record.state is RuntimeState.FAILED
        assert record.failure is not None
        assert record.failure.code == "launch_cancelled"
        assert manager.active_launch_ids() == ()
        handle = await manager.launch(_request(user="bob"), approval=None)
        try:
            assert (
                await manager.status(handle.launch_id)
            ).state is RuntimeState.READY
        finally:
            await manager.stop(handle.launch_id, StopReason.USER)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_execution_limit_stays_held_across_crash_restart(tmp_path):
    from app_engine.lifecycle import AppCapacityError

    crash_record = tmp_path / "crashed"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "CRASH_RECORD", EnvironmentSource.LITERAL, str(crash_record)
            ),
        ),
    )
    host = _Host()
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", start=start),
        host=host,
        max_active_executions_per_app=1,
    )
    handle = await manager.launch(_request(user="alice"), approval=None)
    try:
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="bob"), approval=None)
        for _ in range(100):
            events = [
                event
                for event in host.recorded_events
                if event.launch_id == handle.launch_id
            ]
            if sum(event.state is RuntimeState.READY for event in events) >= 2:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("process did not perform its bounded crash restart")
        assert (await manager.status(handle.launch_id)).state is RuntimeState.READY
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="bob"), approval=None)
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)
    replacement = await manager.launch(_request(user="bob"), approval=None)
    try:
        assert (
            await manager.status(replacement.launch_id)
        ).state is RuntimeState.READY
    finally:
        await manager.stop(replacement.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_approval_is_bound_to_exact_plan_fingerprint_and_subject(tmp_path):
    port_record = tmp_path / "started"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "PORT_RECORD", EnvironmentSource.LITERAL, str(port_record)
            ),
        ),
    )
    host = _Host(approval_required=True)
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", start=start),
        host=host,
    )
    request = _request(user="alice")
    plan = await manager.preview(request)
    assert plan.approval_required is True

    stale = ApprovalReceipt(
        fingerprint=PlanFingerprint("stale"),
        subject_id="alice",
        approved_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AuthorizationError):
        await manager.launch(request, stale)
    wrong_subject = ApprovalReceipt(
        fingerprint=plan.fingerprint,
        subject_id="bob",
        approved_at=datetime.now(timezone.utc),
    )
    with pytest.raises(AuthorizationError):
        await manager.launch(request, wrong_subject)
    assert not port_record.exists()

    accepted = ApprovalReceipt(
        fingerprint=plan.fingerprint,
        subject_id="alice",
        approved_at=datetime.now(timezone.utc),
    )
    handle = await manager.launch(request, accepted)
    try:
        assert handle.initial_state is RuntimeState.READY
        assert port_record.exists()
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_logs_are_bounded_and_preserve_stream_identity(tmp_path):
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding("LOG_LINES", EnvironmentSource.LITERAL, "10"),
        ),
    )
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", start=start),
        max_log_records=5,
    )

    handle = await manager.launch(_request(), approval=None)
    try:
        page = await manager.logs(handle.launch_id, after=None, limit=100)
        assert len(page.records) <= 5
        assert any(record.text.strip() == "stdout-9" for record in page.records)
        assert any(
            record.stream == "stderr" and record.text.strip() == "stderr-final"
            for record in page.records
        )
        assert all(record.text.strip() != "stdout-0" for record in page.records)
        assert tuple(record.sequence for record in page.records) == tuple(
            sorted(record.sequence for record in page.records)
        )
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no graceful POSIX SIGTERM")
@pytest.mark.asyncio
async def test_stop_is_graceful_and_idempotent(tmp_path):
    stop_record = tmp_path / "stop-record"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "STOP_RECORD", EnvironmentSource.LITERAL, str(stop_record)
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))
    handle = await manager.launch(_request(), approval=None)

    result = await manager.stop(handle.launch_id, StopReason.USER)
    repeated = await manager.stop(handle.launch_id, StopReason.USER)

    assert result.stopped is True
    assert result.exit_code == 0
    assert repeated.launch_id == handle.launch_id
    assert stop_record.read_text(encoding="utf-8") == "stopped"
    assert (await manager.status(handle.launch_id)).state is RuntimeState.STOPPED


@pytest.mark.asyncio
async def test_health_timeout_has_stable_actionable_failure(tmp_path):
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding("READY_DELAY", EnvironmentSource.LITERAL, "2"),
        ),
    )
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app", start=start, health_timeout=0.15),
    )

    with pytest.raises(HealthCheckError) as raised:
        await manager.launch(_request(), approval=None)

    assert raised.value.code
    assert raised.value.remediation
    assert "health" in raised.value.message.lower()


@pytest.mark.asyncio
async def test_missing_executable_has_toolchain_remediation(tmp_path):
    start = CommandStep(argv=("definitely-not-an-app-engine-toolchain",), cwd=".")
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    with pytest.raises(ToolchainError) as raised:
        await manager.preview(_request())

    assert raised.value.code
    assert raised.value.remediation
    assert "executable" in raised.value.message.lower()


def _replace_runtime(manifest: AppManifest, **changes) -> AppManifest:
    target = manifest.targets[0]
    assert target.runtime is not None
    return replace(
        manifest,
        targets=(replace(target, runtime=replace(target.runtime, **changes)),),
    )


class _ConfigHost(_Host):
    def __init__(self, values: tuple[ConfigurationValue, ...]) -> None:
        super().__init__()
        self.values = values

    async def configuration(
        self, subject: HostSubject, app_id: AppId
    ) -> ResolvedConfiguration:
        return ResolvedConfiguration(app_id=app_id, values=self.values)


class _BrokenEventHost(_Host):
    async def record_event(self, event) -> None:
        raise RuntimeError("event sink unavailable")


@pytest.mark.asyncio
async def test_child_environment_does_not_inherit_undeclared_host_secrets(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("APP_ENGINE_PARENT_SECRET", "must-not-leak")
    record = tmp_path / "environment.json"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "ENV_RECORD", EnvironmentSource.LITERAL, str(record)
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))

    handle = await manager.launch(_request(), approval=None)
    try:
        environment_keys = json.loads(record.read_text(encoding="utf-8"))
        assert "APP_ENGINE_PARENT_SECRET" not in environment_keys
        assert "APP_ID" in environment_keys
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_fingerprint_uses_declared_nonsecret_configuration_only(tmp_path):
    fields = (
        ConfigurationField(
            "endpoint", ConfigurationType.STRING, "Endpoint", required=True
        ),
        ConfigurationField(
            "token", ConfigurationType.SECRET, "Token", required=True
        ),
    )
    manifest = replace(_manifest(tmp_path / "app"), configuration=fields)
    host = _ConfigHost(
        (
            ConfigurationValue("endpoint", "https://one.example"),
            ConfigurationValue("token", "first-secret", secret=True),
            ConfigurationValue("unrelated", "first-extra"),
        )
    )
    manager = _manager(tmp_path, manifest, host=host)

    first = await manager.preview(_request())
    host.values = (
        ConfigurationValue("endpoint", "https://one.example"),
        ConfigurationValue("token", "different-secret", secret=True),
        ConfigurationValue("unrelated", "different-extra"),
    )
    opaque = await manager.preview(_request())
    assert opaque.fingerprint == first.fingerprint

    host.values = (
        ConfigurationValue("endpoint", "https://two.example"),
        ConfigurationValue("token", "different-secret", secret=True),
    )
    changed = await manager.preview(_request())
    assert changed.fingerprint != first.fingerprint


@pytest.mark.asyncio
async def test_warm_reuse_requires_exact_plan_and_force_rebuild_never_reuses(
    tmp_path,
):
    root = tmp_path / "app"
    manifest = _manifest(root)
    (root / "source.txt").write_text("one", encoding="utf-8")
    target = manifest.targets[0]
    assert target.runtime is not None
    start = replace(target.runtime.start, inputs=("source.txt",))
    manifest = _replace_runtime(manifest, start=start)
    manager = _manager(tmp_path, manifest)

    first = await manager.launch(_request(), approval=None)
    (root / "source.txt").write_text("two", encoding="utf-8")
    second = await manager.launch(_request(), approval=None)
    forced = await manager.launch(
        _request(force_rebuild=True), approval=None
    )
    try:
        assert second.launch_id != first.launch_id
        assert forced.launch_id != second.launch_id
        assert (await manager.status(first.launch_id)).state is RuntimeState.STOPPED
        assert (await manager.status(second.launch_id)).state is RuntimeState.STOPPED
    finally:
        await manager.stop(forced.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_concurrent_forced_launches_leave_newest_launch_active(tmp_path):
    manager = _manager(tmp_path, _manifest(tmp_path / "app"))
    first, second = await asyncio.gather(
        manager.launch(_request(force_rebuild=True), approval=None),
        manager.launch(_request(force_rebuild=True), approval=None),
    )
    latest = await manager.launch(_request(), approval=None)
    try:
        assert first.launch_id != second.launch_id
        assert latest.launch_id == second.launch_id
        assert (await manager.status(first.launch_id)).state is RuntimeState.STOPPED
    finally:
        await manager.stop(latest.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_event_sink_failure_does_not_break_supervision(tmp_path):
    manager = _manager(
        tmp_path,
        _manifest(tmp_path / "app"),
        host=_BrokenEventHost(),
    )
    handle = await manager.launch(_request(), approval=None)
    result = await manager.stop(handle.launch_id, StopReason.USER)
    assert result.stopped is True


@pytest.mark.asyncio
async def test_nested_input_symlink_cannot_escape_app_root(tmp_path):
    root = tmp_path / "app"
    manifest = _manifest(root)
    nested = root / "inputs" / "nested"
    nested.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (nested / "escape.txt").symlink_to(outside)
    target = manifest.targets[0]
    assert target.runtime is not None
    start = replace(target.runtime.start, inputs=("inputs",))
    manager = _manager(tmp_path, _replace_runtime(manifest, start=start))

    with pytest.raises(LaunchError) as raised:
        await manager.preview(_request())
    assert "input" in raised.value.message.lower()


@pytest.mark.asyncio
async def test_log_capture_is_byte_bounded_for_oversized_lines(tmp_path):
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding("LOG_BYTES", EnvironmentSource.LITERAL, "200000"),
        ),
    )
    manifest = _manifest(tmp_path / "app", start=start)
    catalog = _Catalog(manifest)
    manager = _manager_type()(
        catalog=catalog,
        catalog_key=catalog.key,
        host=_Host(),
        runtime_root=tmp_path / "runtime",
        max_log_records=100,
        max_log_bytes=4096,
        stop_grace_seconds=0.75,
    )

    handle = await manager.launch(_request(), approval=None)
    try:
        page = await manager.logs(handle.launch_id, after=None, limit=100)
        assert sum(len(item.text.encode("utf-8")) for item in page.records) <= 4096
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_stop_kills_descendants_after_process_leader_exits(tmp_path):
    child_record = tmp_path / "child.pid"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "CHILD_PID_RECORD", EnvironmentSource.LITERAL, str(child_record)
            ),
        ),
    )
    manager = _manager(tmp_path, _manifest(tmp_path / "app", start=start))
    handle = await manager.launch(_request(), approval=None)
    child_pid = int(child_record.read_text(encoding="utf-8"))

    await asyncio.wait_for(
        manager.stop(handle.launch_id, StopReason.USER), timeout=2.0
    )
    for _ in range(50):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) in {6, 87, 1168}:
                break
            raise
        await asyncio.sleep(0.02)
    else:
        pytest.fail("descendant survived process-group shutdown")


@pytest.mark.asyncio
async def test_ready_process_crash_restarts_once_with_same_launch_id(tmp_path):
    crash_record = tmp_path / "crashed"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "CRASH_RECORD", EnvironmentSource.LITERAL, str(crash_record)
            ),
        ),
    )
    host = _Host()
    manager = _manager(
        tmp_path, _manifest(tmp_path / "app", start=start), host=host
    )
    handle = await manager.launch(_request(), approval=None)
    try:
        for _ in range(100):
            events = [
                event
                for event in host.recorded_events
                if event.launch_id == handle.launch_id
            ]
            if sum(event.state is RuntimeState.READY for event in events) >= 2:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("process did not perform its bounded crash restart")
        status = await manager.status(handle.launch_id)
        assert status.state is RuntimeState.READY
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_idle_timeout_begins_only_after_launch_lease_release(tmp_path):
    manifest = _replace_runtime(
        _manifest(tmp_path / "app"), idle_timeout_seconds=0.1
    )
    manager = _manager(tmp_path, manifest)
    handle = await manager.launch(_request(), approval=None)

    await asyncio.sleep(0.15)
    assert (await manager.status(handle.launch_id)).state is RuntimeState.READY
    await manager.retain(handle.launch_id)
    await manager.release(handle.launch_id)

    for _ in range(100):
        if (await manager.status(handle.launch_id)).state is RuntimeState.STOPPED:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail("idle process was not stopped")


@pytest.mark.asyncio
async def test_retained_launch_does_not_idle_until_last_release(tmp_path):
    manifest = _replace_runtime(
        _manifest(tmp_path / "app"), idle_timeout_seconds=0.05
    )
    manager = _manager(tmp_path, manifest)
    handle = await manager.launch(_request(), approval=None)
    await manager.retain(handle.launch_id)
    await manager.retain(handle.launch_id)

    await asyncio.sleep(0.08)
    assert (await manager.status(handle.launch_id)).state is RuntimeState.READY
    await manager.release(handle.launch_id)
    await asyncio.sleep(0.08)
    assert (await manager.status(handle.launch_id)).state is RuntimeState.READY

    await manager.release(handle.launch_id)
    for _ in range(100):
        if (await manager.status(handle.launch_id)).state is RuntimeState.STOPPED:
            break
        await asyncio.sleep(0.01)
    else:
        pytest.fail("released process was not stopped after its idle timeout")


@pytest.mark.asyncio
async def test_idle_stop_retries_when_first_cleanup_is_incomplete(
    tmp_path, monkeypatch
):
    manifest = _replace_runtime(
        _manifest(tmp_path / "app"), idle_timeout_seconds=0.03
    )
    manager = _manager(tmp_path, manifest)
    original_terminate = manager._terminate_process
    attempts = 0

    async def flaky_terminate(record):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            await original_terminate(record)

    monkeypatch.setattr(manager, "_terminate_process", flaky_terminate)
    handle = await manager.launch(_request(), approval=None)
    await manager.retain(handle.launch_id)
    await manager.release(handle.launch_id)

    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        if (await manager.status(handle.launch_id)).state is RuntimeState.STOPPED:
            break
        await asyncio.sleep(0.02)
    else:
        await original_terminate(manager._records[handle.launch_id])
        pytest.fail("incomplete idle cleanup was not retried")

    assert attempts >= 2


@pytest.mark.asyncio
async def test_autostart_waits_for_runtime_composition_to_supply_subject(tmp_path):
    port_record = tmp_path / "should-not-start"
    start = CommandStep(
        argv=(sys.executable, "server.py"),
        environment=(
            EnvironmentBinding(
                "PORT_RECORD", EnvironmentSource.LITERAL, str(port_record)
            ),
        ),
    )
    manifest = _replace_runtime(
        _manifest(tmp_path / "app", start=start), autostart=True
    )
    _manager(tmp_path, manifest)

    await asyncio.sleep(0.05)
    assert not port_record.exists()


_posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")


def _wrapped_manifest(tmp_path: Path) -> tuple[AppManifest, Path]:
    """An app whose start command is a shell wrapper around the real server."""
    server_record = tmp_path / "server.pid"
    manifest = _manifest(
        tmp_path / "app",
        start=CommandStep(
            argv=("/bin/sh", "start.sh"),
            environment=(
                EnvironmentBinding("PYTHON", EnvironmentSource.LITERAL, sys.executable),
                EnvironmentBinding(
                    "SERVER_PID_RECORD", EnvironmentSource.LITERAL, str(server_record)
                ),
            ),
        ),
    )
    (tmp_path / "app" / "start.sh").write_text(
        '"$PYTHON" server.py &\necho $! > "$SERVER_PID_RECORD"\nwait\n',
        encoding="utf-8",
    )
    return manifest, server_record


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _wait_gone(pid: int) -> bool:
    for _ in range(150):
        if not _alive(pid):
            return True
        await asyncio.sleep(0.02)
    return False


def _ledgers(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "runtime" / "processes").glob("*.json"))


@_posix_only
@pytest.mark.asyncio
async def test_shutdown_stops_every_launch_and_the_server_behind_a_shell_wrapper(
    tmp_path,
):
    manifest, server_record = _wrapped_manifest(tmp_path)
    manager = _manager(tmp_path, manifest)
    first = await manager.launch(_request(user="alice"), approval=None)
    alice_server = int(server_record.read_text(encoding="utf-8"))
    second = await manager.launch(_request(user="bob"), approval=None)
    bob_server = int(server_record.read_text(encoding="utf-8"))
    wrappers = [
        manager._records[handle.launch_id].process.pid for handle in (first, second)
    ]
    assert len({alice_server, bob_server, *wrappers}) == 4
    (ledger,) = _ledgers(tmp_path)
    assert ledger.stat().st_mode & 0o777 == 0o600
    assert set(json.loads(ledger.read_text(encoding="utf-8"))["groups"]) == {
        str(pid) for pid in wrappers
    }

    stopped = await asyncio.wait_for(manager.shutdown(), timeout=5.0)

    assert set(stopped) == {first.launch_id, second.launch_id}
    for pid in (*wrappers, alice_server, bob_server):
        assert await _wait_gone(pid), "an app process survived engine shutdown"
    assert manager.active_launch_ids() == ()
    assert _ledgers(tmp_path) == [], "nothing is left for the next engine to sweep"


@_posix_only
@pytest.mark.asyncio
async def test_startup_sweep_stops_processes_left_by_a_dead_engine(tmp_path):
    manifest, server_record = _wrapped_manifest(tmp_path)
    previous = _manager(tmp_path, manifest)
    handle = await previous.launch(_request(), approval=None)
    try:
        wrapper = previous._records[handle.launch_id].process.pid
        server = int(server_record.read_text(encoding="utf-8"))
        (ledger,) = _ledgers(tmp_path)
        # The engine that wrote the record is gone: its PID now belongs to a
        # process with another start time (here, this still-running test).
        payload = json.loads(ledger.read_text(encoding="utf-8"))
        payload["engine"]["started"] = "Thu Jan  1 00:00:00 1970"
        ledger.write_text(json.dumps(payload), encoding="utf-8")

        current = _manager(tmp_path, manifest)
        reaped = await current.recover()

        assert reaped == (wrapper,)
        assert current.recovery_attempts == 1
        assert await _wait_gone(wrapper)
        assert await _wait_gone(server), "the real server outlived its wrapper"
        assert not ledger.exists()
    finally:
        await previous.shutdown()


@_posix_only
@pytest.mark.asyncio
async def test_startup_sweep_does_not_count_signals_as_confirmed_termination(tmp_path, monkeypatch):
    manifest, _ = _wrapped_manifest(tmp_path)
    current = _manager(tmp_path, manifest)
    ledger = current._ledger_path.parent / "former-owner.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"engine": {"pid": 111, "started": "former"}, "groups": {"222": "same"}}))
    signals = []
    monkeypatch.setattr("app_engine.lifecycle._process_started", lambda pid: {111: None, 222: "same"}[pid])
    monkeypatch.setattr(current, "_signal_group_id", lambda pid, sig: signals.append(pid))
    monkeypatch.setattr(current, "_group_alive", lambda _group: True)
    monkeypatch.setattr(current, "_stop_grace_seconds", 0)
    assert await current.recover() == ()
    assert signals == [222, 222]
    assert current.recovery_attempts == 1 and ledger.exists()


@_posix_only
@pytest.mark.asyncio
async def test_startup_sweep_never_signals_a_process_it_cannot_identify(tmp_path):
    manifest, server_record = _wrapped_manifest(tmp_path)
    owner = _manager(tmp_path, manifest)
    handle = await owner.launch(_request(), approval=None)
    try:
        wrapper = owner._records[handle.launch_id].process.pid
        server = int(server_record.read_text(encoding="utf-8"))
        (ledger,) = _ledgers(tmp_path)

        # A second engine on the same state directory: the first still runs.
        assert await _manager(tmp_path, manifest).recover() == ()
        assert ledger.exists()

        # A stale record whose PID has since been reused by another process:
        # the PID matches, the recorded start time does not.
        payload = json.loads(ledger.read_text(encoding="utf-8"))
        payload["engine"]["started"] = "Thu Jan  1 00:00:00 1970"
        payload["groups"][str(wrapper)] = "Thu Jan  1 00:00:00 1970"
        ledger.write_text(json.dumps(payload), encoding="utf-8")

        assert await _manager(tmp_path, manifest).recover() == ()
        assert not ledger.exists(), "the stale record is discarded"
        await asyncio.sleep(0.1)
        assert _alive(wrapper) and _alive(server)
        status = await owner.status(handle.launch_id)
        assert status.state is RuntimeState.READY
    finally:
        await owner.shutdown()
    assert await _wait_gone(server)

@pytest.mark.asyncio
async def test_rotated_secret_restarts_warm_process_and_invalidates_old_value(tmp_path):
    root = tmp_path / 'app'
    root.mkdir()
    (root / 'rotation.py').write_text('''
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (b'ok' if self.path == '/health' else os.environ['APP_SECRET'].encode())
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args): pass
HTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()
'''.lstrip())
    start = CommandStep(argv=(sys.executable, 'rotation.py'), environment=(
        EnvironmentBinding('APP_SECRET', EnvironmentSource.CONFIGURATION, 'token'),
    ))
    manifest = replace(_manifest(root, start=start), configuration=(
        ConfigurationField('token', ConfigurationType.SECRET, 'Token', required=True),
    ))
    host = _ConfigHost((ConfigurationValue('token', 'first-secret', secret=True),))
    manager = _manager(tmp_path, manifest, host=host)
    first = await manager.launch(_request(), approval=None)
    try:
        first_endpoint = manager._records[first.launch_id].endpoint
        assert first_endpoint is not None
        def secret_at(port):
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/token', timeout=2) as response:
                return response.read().decode()
        assert await asyncio.to_thread(secret_at, first_endpoint.port) == 'first-secret'
        host.values = (ConfigurationValue('token', 'second-secret', secret=True),)
        second = await manager.launch(_request(), approval=None)
        try:
            assert second.launch_id != first.launch_id
            assert (await manager.status(first.launch_id)).state is RuntimeState.STOPPED
            second_endpoint = manager._records[second.launch_id].endpoint
            assert second_endpoint is not None
            assert await asyncio.to_thread(secret_at, second_endpoint.port) == 'second-secret'
        finally:
            await manager.stop(second.launch_id, StopReason.USER)
    finally:
        await manager.stop(first.launch_id, StopReason.USER)

@pytest.mark.asyncio
async def test_configuration_invalidation_stops_running_process_without_reopen(tmp_path):
    start = CommandStep(argv=(sys.executable, 'server.py'), environment=(
        EnvironmentBinding('APP_SECRET', EnvironmentSource.CONFIGURATION, 'token'),
    ))
    manifest = replace(_manifest(tmp_path / 'app', start=start), configuration=(
        ConfigurationField('token', ConfigurationType.SECRET, 'Token', required=True),
    ))
    host = _ConfigHost((ConfigurationValue('token', 'first-secret', secret=True),))
    manager = _manager(tmp_path, manifest, host=host)
    handle = await manager.launch(_request(), approval=None)
    try:
        host.values = (ConfigurationValue('token', 'second-secret', secret=True),)
        await manager.invalidate_configuration(_request().subject, AppId('demo'))
        assert (await manager.status(handle.launch_id)).state is RuntimeState.STOPPED
        replacement = await manager.launch(_request(), approval=None)
        try:
            assert replacement.launch_id != handle.launch_id
            assert manager._records[replacement.launch_id].configuration.values[0].value == 'second-secret'
        finally:
            await manager.stop(replacement.launch_id, StopReason.USER)
    finally:
        await manager.stop(handle.launch_id, StopReason.USER)



@pytest.mark.asyncio
async def test_execution_limit_retains_a_failed_start_with_incomplete_cleanup(
    tmp_path, monkeypatch
):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path, _manifest(tmp_path / "app"), max_active_executions_per_app=1
    )
    original_health = manager._wait_for_health

    async def failed_health(*args):
        raise HealthCheckError("fixture_unhealthy", "synthetic health failure")

    async def incomplete_cleanup(record):
        assert record.process is not None and record.process.returncode is None

    try:
        with monkeypatch.context() as isolated:
            isolated.setattr(manager, "_wait_for_health", failed_health)
            isolated.setattr(manager, "_terminate_process", incomplete_cleanup)
            with pytest.raises(HealthCheckError, match="synthetic health failure"):
                await manager.launch(_request(user="first"), approval=None)
        assert manager._wait_for_health == original_health
        failed = next(iter(manager._records.values()))
        assert manager.active_launch_ids() == (failed.launch_id,)
        with pytest.raises(AppCapacityError):
            await manager.launch(_request(user="another"), approval=None)
        assert (await manager.stop(failed.launch_id, StopReason.USER)).stopped
        replacement = await manager.launch(_request(user="another"), approval=None)
        assert (await manager.status(replacement.launch_id)).state is RuntimeState.READY
    finally:
        for launch_id in manager._records:
            await manager.stop(launch_id, StopReason.USER)


@pytest.mark.asyncio
async def test_execution_limit_replacement_waits_for_incomplete_cleanup(
    tmp_path, monkeypatch
):
    from app_engine.lifecycle import AppCapacityError

    manager = _manager(
        tmp_path, _manifest(tmp_path / "app"), max_active_executions_per_app=2
    )
    first = await manager.launch(_request(), approval=None)

    async def incomplete_cleanup(record):
        assert record.launch_id == first.launch_id

    try:
        with monkeypatch.context() as isolated:
            isolated.setattr(manager, "_terminate_process", incomplete_cleanup)
            with pytest.raises(AppCapacityError, match="existing execution"):
                await manager.launch(_request(force_rebuild=True), approval=None)
        assert manager.active_launch_ids() == (first.launch_id,)
    finally:
        for launch_id in manager._records:
            await manager.stop(launch_id, StopReason.USER)
