"""Activation policy for the opt-in managed web contract."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import platform

from . import execution_grants
from .code_approval import tree_digest
from .contracts import (
    AppManifest, AuthorizationError, ConfigurationError, LaunchError, LaunchPlan,
    LaunchRequest, ManagedTargetSpec, ResolvedConfiguration, TargetSpec,
)
from .execution_grants import ExecutionGrant
from .manifest import parse_manifest
from .process_isolation import IsolationMode, ProcessIsolationPolicy


@dataclass(frozen=True, kw_only=True)
class GrantedPlan(LaunchPlan):
    """The grant is operator policy and does not replace a host approval."""

    grant: ExecutionGrant
    manifest: AppManifest

    @property
    def code_approval_key(self) -> str:
        """Owner approval covers this reviewed release, independent of per-user grants."""
        identity = (
            b"managed-v3", self.grant.app_id.encode(), self.grant.target_id.encode(),
            os.fsencode(self.manifest.root), self.grant.package_sha256.encode(),
        )
        return hashlib.sha256(b"\0".join(identity)).hexdigest()


def _denied() -> AuthorizationError:
    return AuthorizationError(
        "execution_denied", "This managed launch has no current operator grant.",
        remediation="Check the package, target, user and requested permissions.",
    )


def current_grant(request: LaunchRequest, manifest: AppManifest, target: TargetSpec,
                  policy: ProcessIsolationPolicy) -> ExecutionGrant:
    """Check cheap scope rules before hashing any package or loading a secret."""
    if (policy.mode_for(manifest.app_id) is not IsolationMode.ENFORCE
            or platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64"}):
        raise AuthorizationError("isolation_required", "This app requires the isolated Linux runner.")
    if (not isinstance(target, ManagedTargetSpec) or not request.subject.subject_id
            or request.instance_id is not None):
        raise _denied()
    try:
        subject = hashlib.sha256(request.subject.subject_id.encode()).hexdigest()
        grant = next((g for g in execution_grants.operator_grants()
                      if (g.app_id == manifest.app_id and g.target_id == target.target_id
                          and g.subject_sha256 == subject and g.execution == target.execution)), None)
        if (grant is None or parse_manifest(manifest.root).manifest != manifest
                or tree_digest(manifest.root) != grant.package_sha256):
            raise _denied()
        return grant
    except (OSError, ValueError, RecursionError):
        raise _denied() from None


def recheck_grant(plan: GrantedPlan, manifest: AppManifest,
                  policy: ProcessIsolationPolicy) -> None:
    if (plan.manifest != manifest or policy.is_blocked(manifest.app_id)
            or policy.mode_for(manifest.app_id) is not IsolationMode.ENFORCE):
        raise _denied()
    try:
        plan.grant.require_current()
    except (OSError, ValueError, RecursionError):
        raise _denied() from None


def capabilities(grant: ExecutionGrant) -> tuple[str, ...]:
    profile = grant.execution
    return (
        f"isolation:{profile.isolation}", f"workspace:{profile.workspace}", f"data:{profile.data}",
        *(f"loopback_tcp:{port}" for port in profile.loopback_tcp),
        *(f"secret:{key}" for key in profile.secrets),
    )


def scoped_configuration(grant: ExecutionGrant, configuration: ResolvedConfiguration) -> ResolvedConfiguration:
    keys = set(grant.execution.secrets)
    selected = tuple(item for item in configuration.values if item.key in keys)
    if (configuration.app_id != grant.app_id or configuration.missing_required
            or len(selected) != len(keys)
            or {item.key for item in selected} != keys
            or any(item.secret is not True or not item.value or "\x00" in item.value
                   or len(item.value) > 16384 for item in selected)):
        raise ConfigurationError(
            "invalid_scoped_secret", "The required per-user secrets are missing or invalid.",
            remediation="Save every declared key as a secret for this app and user.",
        )
    return ResolvedConfiguration(configuration.app_id, selected)


def _scope_dir(volume: Path, digest: str) -> Path:
    """Require a provisioned app mount. Never chmod through a user path."""
    if volume.resolve(strict=True) != volume:
        raise ValueError("invalid app state mount")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(volume, flags)
    try:
        try:
            os.mkdir(digest, 0o770, dir_fd=parent)
        except FileExistsError:
            pass
        child = os.open(digest, flags, dir_fd=parent)
        try:
            if os.fstat(child).st_uid != os.getuid():
                raise ValueError("invalid scope owner")
            os.fchmod(child, 0o770)
        finally:
            os.close(child)
    finally:
        os.close(parent)
    return volume / digest


def runtime_dirs(root: Path, grant: ExecutionGrant) -> tuple[Path, Path]:
    try:
        data = _scope_dir(root / "data" / grant.app_id, grant.scope_digest)
        build = _scope_dir(root / "build" / grant.app_id, grant.scope_digest)
    except (OSError, ValueError, RuntimeError):
        raise LaunchError("invalid_managed_storage", "A safe app storage scope is unavailable.") from None
    return data, build
