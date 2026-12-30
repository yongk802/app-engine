"""Strict, dependency-free managed execution profile shared with the Linux broker."""

from __future__ import annotations

from dataclasses import dataclass, fields
import json
import re


_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_SECRET = re.compile(r"[A-Z][A-Z0-9_]{0,62}")


class ProfileError(ValueError):
    """The manifest cannot safely identify one execution profile."""


def valid_secret_value(value: object) -> bool:
    """Validate the same environment value at save, launch and broker admission."""
    if not isinstance(value, str) or not 1 <= len(value) <= 16384 or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def decode_manifest(content: str) -> object:
    """Preserve legacy parsing while forbidding ambiguous v3 declarations."""
    duplicate = False

    def decode(pairs):
        nonlocal duplicate
        obj = dict(pairs)
        if len(obj) != len(pairs):
            duplicate = True
            versions = [v for k, v in pairs if k == "manifest_version"]
            if len(versions) > 1 and 3 in versions:
                raise ProfileError("duplicate manifest version")
        return obj

    raw = json.loads(content, object_pairs_hook=decode)
    if isinstance(raw, dict) and raw.get("manifest_version") == 3:
        if duplicate or len(content.encode("utf-8")) > 65536:
            raise ProfileError("duplicate key or oversized v3 manifest")
        try:
            json.dumps(raw, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except ValueError as exc:
            raise ProfileError("invalid v3 manifest encoding or number") from exc
    return raw


def _number(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _object(value: object, names: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != names:
        raise ValueError("missing or unsupported execution field")
    return value


@dataclass(frozen=True)
class ExecutionProfile:
    """Requested ceilings and exact capabilities, with no implicit grant."""

    isolation: str
    workspace: str
    data: str
    loopback_tcp: tuple[int, ...]
    secrets: tuple[str, ...]
    cpu_percent: int
    memory_bytes: int
    tasks: int
    deadline_seconds: int
    shutdown_seconds: int
    readiness: str
    streaming: str

    @classmethod
    def parse(cls, value: object) -> ExecutionProfile:
        obj = _object(value, {field.name for field in fields(cls)})
        if (obj["isolation"] != "linux-systemd" or obj["workspace"] != "read-only"
                or obj["data"] not in ("none", "read-write")
                or obj["readiness"] != "health" or obj["streaming"] != "http"):
            raise ValueError("unsupported isolation, storage or interface")
        ports, keys = obj["loopback_tcp"], obj["secrets"]
        if (not isinstance(ports, list) or len(ports) > 32
                or not all(_number(port, 1024, 65535) for port in ports)
                or len(ports) != len(set(ports))):
            raise ValueError("invalid loopback TCP ports")
        if (not isinstance(keys, list) or len(keys) > 16
                or not all(isinstance(key, str) and _SECRET.fullmatch(key) for key in keys)
                or len(keys) != len(set(keys))):
            raise ValueError("invalid secret names")
        if (not _number(obj["cpu_percent"], 1, 800)
                or not _number(obj["memory_bytes"], 2**20, 2**40)
                or obj["memory_bytes"] % 65536
                or not _number(obj["tasks"], 1, 4096)
                or not _number(obj["deadline_seconds"], 1, 604800)
                or not _number(obj["shutdown_seconds"], 1, 5)):
            raise ValueError("invalid resource limits")
        return cls(**{**obj, "loopback_tcp": tuple(ports), "secrets": tuple(keys)})


@dataclass(frozen=True)
class ManagedDeclaration:
    app_id: str
    target_id: str
    argv: tuple[str, ...]
    health_path: str
    health_seconds: int
    profile: ExecutionProfile

    @classmethod
    def parse(cls, value: object) -> ManagedDeclaration:
        required = {"manifest_version", "id", "label", "icon", "version", "targets"}
        if (not isinstance(value, dict) or not required <= value.keys()
                or value.keys() - required - {"description", "categories", "author"}
                or type(value["manifest_version"]) is not int or value["manifest_version"] != 3
                or not all(isinstance(value[k], str) and value[k] for k in ("id", "label", "icon", "version"))
                or not _ID.fullmatch(value["id"])
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}(?:[-+][0-9A-Za-z.-]+)?", value["version"])):
            raise ValueError("invalid v3 identity or unsupported manifest field")
        categories = value.get("categories", [])
        if (not isinstance(categories, list) or not all(isinstance(c, str) for c in categories)
                or not isinstance(value.get("description", ""), str)
                or not isinstance(value.get("author", ""), str)):
            raise ValueError("invalid v3 listing metadata")
        targets = value["targets"]
        if not isinstance(targets, dict) or len(targets) != 1:
            raise ValueError("v3 requires one named managed target")
        target_id, raw = next(iter(targets.items()))
        target = _object(raw, {"kind", "runtime", "execution"})
        runtime = _object(target["runtime"], {"driver", "scope", "start", "health"})
        if (not isinstance(target_id, str) or not _ID.fullmatch(target_id)
                or target["kind"] != "web" or runtime["driver"] != "process"
                or runtime["scope"] != "per_user"):
            raise ValueError("v3 requires a per-user managed web target")
        argv = _object(runtime["start"], {"argv"})["argv"]
        if (not isinstance(argv, list) or not 1 <= len(argv) <= 128
                or any(not isinstance(arg, str) or not 1 <= len(arg) <= 4096
                       or "\x00" in arg for arg in argv)
                or not re.fullmatch(r"/usr/bin/[a-zA-Z0-9][a-zA-Z0-9._+-]*", argv[0])):
            raise ValueError("v3 requires an argv command under /usr/bin")
        profile = ExecutionProfile.parse(target["execution"])
        health = _object(runtime["health"], {"kind", "path", "timeout_seconds"})
        if (health["kind"] != "http" or not isinstance(health["path"], str)
                or not re.fullmatch(r"/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]*", health["path"])
                or len(health["path"]) > 256 or not _number(health["timeout_seconds"], 1, 120)
                or health["timeout_seconds"] >= profile.deadline_seconds):
            raise ValueError("invalid HTTP readiness probe or timeout")
        return cls(value["id"], target_id, tuple(argv), health["path"],
                   health["timeout_seconds"], profile)
