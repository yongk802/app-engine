"""Validated transient systemd unit arguments for isolated app commands."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .execution_grants import ExecutionGrant
from .execution_profile import ManagedDeclaration, decode_manifest
from .package_tracker_egress import read_token_file
from .resource_limits import ResourceLimits

_SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}\Z")
_SAFE_UNIT = re.compile(r"ae-[a-zA-Z0-9_-]+-(?:install|build|start|multiplayer)-[a-f0-9]{3,32}\Z")
_SAFE_BROKER_UNIT = re.compile(r"app-engine-runner@[A-Za-z0-9:._\\-]{1,200}\.service\Z")


@dataclass(frozen=True)
class UnitRequest:
    app_id: str
    phase: str
    app_root: Path
    data_dir: Path
    build_dir: Path
    payload: str
    grant: ExecutionGrant | None = None


@dataclass(frozen=True)
class PackageTrackerCapability:
    mtls_dir: Path
    carrier_token_file: Path
    worker_token_file: Path
    carrier_proxy_port: int
    browser_worker_port: int


@dataclass(frozen=True)
class UnitBoundary:
    apps_roots: tuple[Path, ...]
    state_root: Path
    engine_uid: int
    engine_group: str
    multiplayer_root: Path | None = None
    package_tracker: PackageTrackerCapability | None = None
    service_ports: tuple[tuple[str, tuple[int, ...]], ...] = ()
    resource_limits: ResourceLimits = ResourceLimits()

    def prepare_request(self, request: UnitRequest) -> UnitRequest:
        """Give only Package Tracker's start command its scoped capabilities."""
        if request.grant is not None:
            # Exact v3 plans are checked in command(). Never augment them with
            # legacy service ports, credentials, or per-app special cases.
            return request
        plan = json.loads(request.payload)
        if not isinstance(plan, dict) or not isinstance(plan.get("env"), dict):
            raise ValueError("invalid command plan")
        connect = dict(self.service_ports).get(request.app_id, ())
        bind = (0,) if request.phase == "multiplayer" else ()
        if request.phase == "start":
            port = plan["env"].get("PORT", "")
            if not isinstance(port, str) or not port.isdecimal() or not 1024 <= int(port) <= 65535:
                raise ValueError("invalid app listener port")
            bind = (int(port),)
        cap = self.package_tracker
        if cap is not None and request.app_id == "package-tracker" and request.phase == "start":
            connect = (*connect, cap.carrier_proxy_port, cap.browser_worker_port, 9444)
        plan["network"] = {"bind": list(bind), "connect": list(connect)}
        request = replace(request, payload=json.dumps(plan, separators=(",", ":")))
        if request.app_id != "package-tracker" or request.phase != "start" or cap is None:
            return request
        try:
            plan = json.loads(request.payload)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid Package Tracker plan") from exc
        if not isinstance(plan, dict) or not isinstance(plan.get("env"), dict):
            raise ValueError("invalid Package Tracker plan")
        plan = dict(plan)
        environment = dict(plan["env"])
        environment.update({
            "PACKAGE_TRACKER_CARRIER_PROXY_URL": f"http://127.0.0.1:{cap.carrier_proxy_port}",
            "PACKAGE_TRACKER_CARRIER_PROXY_USER": "carrier",
            "PACKAGE_TRACKER_CARRIER_PROXY_TOKEN": read_token_file(cap.carrier_token_file),
            "PACKAGE_TRACKER_BROWSER_WORKER_URL": f"http://127.0.0.1:{cap.browser_worker_port}",
            "PACKAGE_TRACKER_BROWSER_WORKER_TOKEN": read_token_file(cap.worker_token_file),
            "PACKAGE_TRACKER_SHARED_STATE": "1",
            "ATRIUM_BASE_URL": "https://atrium-status.localhost:9444",
            "ATRIUM_CA_FILE": "/run/package-tracker/mtls/ca.crt",
            "ATRIUM_CERT_FILE": "/run/package-tracker/mtls/package-tracker-client.crt",
            "ATRIUM_KEY_FILE": "/run/package-tracker/mtls/package-tracker-client.key",
        })
        plan["env"] = environment
        payload = json.dumps(plan, separators=(",", ":"), ensure_ascii=False)
        if len(payload.encode("utf-8")) > 256 * 1024:
            raise ValueError("Package Tracker plan too large")
        return replace(request, payload=payload)

    def command(self, unit_name: str, request: UnitRequest,
                broker_unit_name: str) -> tuple[str, ...]:
        if not _SAFE_ID.fullmatch(request.app_id):
            raise ValueError("unsafe app ID")
        if request.phase not in {"install", "build", "start", "multiplayer"}:
            raise ValueError("unsupported command phase")
        if not _SAFE_UNIT.fullmatch(unit_name) or not unit_name.startswith(
            f"ae-{request.app_id}-{request.phase}-"
        ):
            raise ValueError("invalid unit name")
        if not _SAFE_ID.fullmatch(self.engine_group):
            raise ValueError("invalid engine group")
        if not _SAFE_BROKER_UNIT.fullmatch(broker_unit_name):
            raise ValueError("invalid broker unit name")
        self._validate_paths(request)

        room_bind = (("--property=BindReadOnlyPaths=/usr/local/libexec/app-engine/multiplayer:/room-server",)
                     if request.phase == "multiplayer" else ())
        profile = request.grant.execution if request.grant else None
        data_bind = (() if profile and profile.data == "none" else
                     (f"--property=BindPaths={request.data_dir}:/app-data",))
        build_bind = (() if profile or request.phase == "multiplayer" else
                      (f"--property=BindPaths={request.build_dir}:/app-build",))
        tracker_bind = (
            (f"--property=BindReadOnlyPaths={self.package_tracker.mtls_dir}:/run/package-tracker/mtls",)
            if (profile is None and self.package_tracker is not None and request.app_id == "package-tracker"
                and request.phase == "start") else ()
        )
        return (
            "systemd-run", "--quiet", "--collect", "--wait", "--pipe",
            f"--unit={unit_name}",
            *self.resource_limits.unit_properties(request.app_id, request.phase, profile),
            f"--property=BindsTo={broker_unit_name}",
            f"--property=After={broker_unit_name}",
            "--property=DynamicUser=yes",
            f"--property=Group={self.engine_group}",
            "--property=UMask=0002",
            "--property=RootDirectory=/var/lib/app-engine-runner/root",
            "--property=MountAPIVFS=yes",
            "--property=BindReadOnlyPaths=/usr/bin /usr/lib -/usr/lib64 /lib /bin -/lib64 /usr/local/libexec/app-engine",
            "--property=RestrictAddressFamilies=AF_INET AF_INET6",
            "--property=SystemCallArchitectures=native",
            "--property=SystemCallFilter=~io_uring_setup io_uring_enter io_uring_register",
            "--property=CapabilityBoundingSet=",
            "--property=ProtectKernelTunables=yes",
            "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes",
            "--property=NoNewPrivileges=yes",
            "--property=ProtectHome=yes",
            "--property=ProtectSystem=strict",
            "--property=PrivateDevices=yes",
            "--property=PrivateTmp=yes",
            "--property=ProtectProc=invisible",
            "--property=RestrictSUIDSGID=yes",
            "--property=IPAddressDeny=any",
            "--property=IPAddressAllow=localhost",
            "--property=InaccessiblePaths=/run/app-engine-runner.sock " + " ".join(
                "-" + str(path) for path in (*self.apps_roots, self.state_root,
                                             *((self.multiplayer_root,) if self.multiplayer_root else ()))
            ),
            f"--property=BindReadOnlyPaths={request.app_root}:/workspace",
            *room_bind,
            *tracker_bind,
            *data_bind,
            *build_bind,
            "--property=WorkingDirectory=/workspace",
            "/usr/bin/python3", "/usr/local/libexec/app-engine/isolated_exec.py",
        )

    def _validate_paths(self, request: UnitRequest) -> None:
        if not self.apps_roots:
            raise ValueError("no app roots configured")
        apps = tuple(root.resolve(strict=True) for root in self.apps_roots)
        state = self.state_root.resolve(strict=True)
        app_root = request.app_root
        if (not app_root.is_absolute() or app_root.resolve(strict=True) != app_root
                or app_root.resolve(strict=True).parent not in apps
                or app_root.stat().st_uid != self.engine_uid):
            raise ValueError("invalid app root")
        manifest = app_root / "app.json"
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 65536:
            raise ValueError("invalid app root manifest")
        try:
            declared = decode_manifest(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid app root manifest") from exc
        if not isinstance(declared, dict) or declared.get("id", app_root.name) != request.app_id:
            raise ValueError("app root manifest does not match app ID")
        if (declared.get("manifest_version") == 3) != (request.grant is not None):
            raise ValueError("broker wire version does not match manifest version")
        if request.grant is not None:
            self._validate_grant(request, ManagedDeclaration.parse(declared))
        self._validate_state(request, state)

    def _validate_grant(self, request: UnitRequest, declaration: ManagedDeclaration) -> None:
        grant = request.grant
        assert grant is not None
        if (request.phase != "start" or grant.app_id != declaration.app_id
                or grant.target_id != declaration.target_id or grant.execution != declaration.profile
                or not set(grant.execution.loopback_tcp) <= set(dict(self.service_ports).get(request.app_id, ()))):
            raise ValueError("managed command exceeds its scope")
        grant.require_current()
        plan = json.loads(request.payload)
        if not isinstance(plan, dict) or not isinstance(plan.get("env"), dict):
            raise ValueError("invalid managed command plan")
        env = plan["env"]
        try:
            expected = grant.command_plan(
                declaration.argv, int(env["PORT"]), env["APP_PROXY_TOKEN"],
                {key: env[f"APP_SECRET_{key}"] for key in grant.execution.secrets},
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid managed command environment") from None
        if plan != expected:
            raise ValueError("managed command differs from grant")

    def _validate_state(self, request: UnitRequest, state: Path) -> None:
        if request.phase == "multiplayer":
            if self.multiplayer_root is None:
                raise ValueError("multiplayer root is not configured")
            multiplayer = self.multiplayer_root.resolve(strict=True)
            expected_data = multiplayer / request.app_id
        else:
            scope_digest = request.data_dir.name
            if request.grant is not None:
                if scope_digest != request.grant.scope_digest:
                    raise ValueError("invalid managed scope directory")
            elif not re.fullmatch(r"[a-f0-9]{16}", scope_digest):
                raise ValueError("invalid data directory")
            expected_data = state / "data" / request.app_id / scope_digest
        required = (
            (request.data_dir, expected_data, "data directory"),
            (request.build_dir, (state / "build" / request.app_id if request.phase == "multiplayer"
                                 else state / "build" / request.app_id / request.data_dir.name), "build directory"),
        )
        for supplied, expected, label in required:
            if (not supplied.is_absolute() or supplied.is_symlink()
                    or (request.grant is not None and supplied != expected)
                    or supplied.resolve(strict=True) != expected):
                raise ValueError(f"invalid {label}")
            allowed_owners = {0, self.engine_uid} if request.phase == 'multiplayer' else {self.engine_uid}
            if supplied.stat().st_uid not in allowed_owners:
                raise ValueError(f"invalid {label} owner")
        for path in (request.app_root, request.data_dir, request.build_dir):
            if (any(char in ":\x00" or char.isspace() for char in str(path))
                    or (request.grant is not None and not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)))):
                raise ValueError("unsupported path character")
