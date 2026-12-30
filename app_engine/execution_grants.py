"""Root-controlled grants shared by App Engine and its isolated runner."""

from __future__ import annotations

from dataclasses import dataclass, fields
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .execution_profile import ExecutionProfile


_POLICY = Path("/etc/app-engine-grants.json")
_MAX_POLICY_BYTES = 256 * 1024


@dataclass(frozen=True)
class ExecutionGrant:
    """One exact per-user grant. No wildcards, inheritance or authority from a plan."""

    app_id: str
    target_id: str
    subject_sha256: str
    package_sha256: str
    execution: ExecutionProfile

    @classmethod
    def parse(cls, raw: object) -> ExecutionGrant:
        if (not isinstance(raw, dict) or raw.keys() != {field.name for field in fields(cls)}
                or any(not isinstance(raw[key], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", raw[key])
                       for key in ("app_id", "target_id"))
                or any(not isinstance(raw[key], str) or not re.fullmatch(r"[a-f0-9]{64}", raw[key])
                       for key in ("subject_sha256", "package_sha256"))):
            raise ValueError("invalid operator grant")
        return cls(**{**raw, "execution": ExecutionProfile.parse(raw["execution"])})

    @property
    def scope_digest(self) -> str:
        # A versioned namespace prevents past legacy data becoming visible.
        scope = f"v3\0{self.app_id}\0{self.target_id}\0{self.subject_sha256}"
        return hashlib.sha256(scope.encode()).hexdigest()

    def require_current(self) -> None:
        if self not in operator_grants():
            raise ValueError("missing or stale operator grant")

    def command_plan(self, argv: tuple[str, ...], port: int, proxy_token: str,
                     secret_values: dict[str, str]) -> dict:
        """Construct the entire permitted child environment from explicit inputs."""
        if (type(port) is not int or not 1024 <= port <= 65535
                or set(self.execution.secrets) != secret_values.keys()
                or any(not isinstance(value, str) or not 1 <= len(value) <= 16384 or "\x00" in value
                       for value in (proxy_token, *secret_values.values()))):
            raise ValueError("invalid managed service configuration")
        env = {
            "APP_ID": self.app_id, "PORT": str(port), "APP_PROXY_TOKEN": proxy_token,
            "APP_BASE_URL": f"http://127.0.0.1:{port}/", "PATH": "/usr/bin:/bin", "HOME": "/tmp",
            **{f"APP_SECRET_{key}": value for key, value in secret_values.items()},
        }
        if self.execution.data == "read-write":
            env.update(HOME="/app-data", APP_DATA_DIR="/app-data")
        return {
            "version": 2, "argv": list(argv), "cwd": "/workspace", "env": env,
            "network": {"bind": [port], "connect": list(self.execution.loopback_tcp)},
            "package_sha256": self.package_sha256,
        }


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("duplicate policy key")
    return obj


def read_policy(path: Path, owner_uid: int) -> tuple[ExecutionGrant, ...]:
    """Open one bounded snapshot. The service may read it but must never own it."""
    parent = path.parent.stat()
    if (path.parent.resolve(strict=True) != path.parent or parent.st_uid != owner_uid
            or parent.st_mode & 0o022):
        raise ValueError("untrusted grant directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_nlink != 1
                or info.st_mode & 0o027 or info.st_size > _MAX_POLICY_BYTES):
            raise ValueError("untrusted operator grants")
        data = stream.read(_MAX_POLICY_BYTES + 1)
    if len(data) > _MAX_POLICY_BYTES:
        raise ValueError("operator grants exceed policy size")
    raw = json.loads(data.decode(), object_pairs_hook=_unique)
    if (not isinstance(raw, dict) or raw.keys() != {"version", "grants"}
            or type(raw["version"]) is not int or raw["version"] != 1
            or not isinstance(raw["grants"], list)):
        raise ValueError("invalid grant policy")
    grants = tuple(ExecutionGrant.parse(item) for item in raw["grants"])
    if len(grants) != len({grant.scope_digest for grant in grants}):
        raise ValueError("multiple grants for one scope")
    return grants


def operator_grants() -> tuple[ExecutionGrant, ...]:
    # No manifest, environment variable, user configuration or writable fallback.
    return read_policy(_POLICY, 0)
