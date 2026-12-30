#!/usr/bin/env python3
"""Install the isolated command broker from a root-owned release checkout.

The socket can be installed while app-engine remains in audit mode. Only an
explicit, separately verified engine configuration selects enforce mode.
"""

from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LIB = Path("/usr/local/libexec/app-engine")
CONFIG = Path("/etc/app-engine-runner.json")
SYSTEMD = Path("/etc/systemd/system")
MODULES = ("isolated_units.py", "isolation_wire.py", "isolation_broker.py",
           "execution_profile.py", "execution_grants.py", "code_approval.py",
           "package_tracker_egress.py", "network_guard.py", "resource_limits.py")
_SAFE_ACCOUNT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_-]{0,31}\Z")


def _trusted_source(path: Path) -> None:
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f"source path is a symlink: {part}")
        metadata = part.stat()
        if metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise ValueError(f"source path is not root controlled: {part}")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"source is not a regular file: {path}")


def _install(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    for parent in (path.parent, *path.parent.parents):
        metadata = parent.stat()
        if (parent.is_symlink() or metadata.st_uid != 0
                or metadata.st_mode & 0o022):
            raise ValueError(f"destination directory is not root controlled: {parent}")
    fd, temporary = tempfile.mkstemp(prefix=".app-engine-runner-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _check_broker_traversal(paths: list[str]) -> None:
    """Check paths as root after dropping the DAC bypass used by normal root."""
    setpriv = shutil.which("setpriv")
    if setpriv is None:
        raise ValueError("setpriv is required to check the broker's path access")
    code = (
        "import os,sys; "
        "[(os.listdir(p) if os.path.isdir(p) else open(p,'rb').close()) "
        "for p in sys.argv[1:]]"
    )
    result = subprocess.run(
        [setpriv, "--bounding-set=-dac_override,-dac_read_search", "--",
         "/usr/bin/python3", "-c", code, *paths],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise ValueError(
            "broker cannot traverse an app/state path without root DAC bypass; "
            "grant root search ACL on any private ancestor (for example, "
            "setfacl -m u:root:--x /home/appengine), then rerun --check"
        )


def _configure_unit_source(source: Path, content: bytes,
                           engine_user: str, engine_group: str) -> bytes:
    systemd = REPO / "scripts" / "systemd"
    replacements = {
        systemd / "app-engine-runner.socket": (
            b"SocketUser=appengine", f"SocketUser={engine_user}".encode()),
        systemd / "app-engine-runner@.service": (
            b"SupplementaryGroups=appengine",
            f"SupplementaryGroups={engine_group}".encode()),
    }
    if source not in replacements:
        return content
    marker, replacement = replacements[source]
    if content.count(marker) != 1:
        raise ValueError(f"runner unit source is missing {marker.decode()}")
    return content.replace(marker, replacement)


def _create_unit_root() -> None:
    root = Path("/var/lib/app-engine-runner/root")
    root.mkdir(parents=True, exist_ok=True, mode=0o755)
    for path in (root, *root.parents):
        status = path.stat()
        if path.is_symlink() or status.st_uid != 0 or status.st_mode & 0o022:
            raise ValueError("isolated root must be root controlled")
    _install(root / "etc" / "hosts", b"127.0.0.1 localhost atrium-status.localhost\n::1 localhost\n", 0o644)
    _install(root / "etc" / "nsswitch.conf", b"hosts: files\n", 0o644)


def _preserve_policy(policy: bytes, path: Path, *, owner_uid: int = 0) -> bytes:
    """An upgrade must retain reviewed capabilities and operator resource limits."""
    try:
        status = path.lstat()
    except FileNotFoundError:
        return policy
    if (not stat.S_ISREG(status.st_mode) or status.st_uid != owner_uid
            or status.st_mode & 0o022 or status.st_size > 65536):
        raise ValueError('existing runner policy is not root controlled')
    existing = json.loads(path.read_bytes())
    configured = json.loads(policy)
    optional = {'package_tracker', 'service_ports', 'resource_limits'}
    if (not isinstance(existing, dict) or set(existing) - set(configured) - optional
            or any(existing.get(key) != value for key, value in configured.items())):
        raise ValueError('existing runner scope differs; review and migrate policy explicitly')
    configured.update({key: existing[key] for key in optional if key in existing})
    return json.dumps(configured, sort_keys=True, indent=2).encode() + b'\n'


def _install_release(files: dict[Path, Path], policy: bytes,
                     engine_user: str, engine_group: str) -> None:
    for source in files.values():
        _trusted_source(source)
    policy = _preserve_policy(policy, CONFIG)
    contents = {destination: _configure_unit_source(source, source.read_bytes(), engine_user, engine_group)
                for destination, source in files.items()}
    for destination, content in contents.items():
        _install(destination, content, 0o644)
    _install(LIB / "app_engine" / "__init__.py", b"", 0o644)
    _create_unit_root()
    _install(CONFIG, policy, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apps-root", type=Path, action="append", required=True)
    parser.add_argument("--state-root", type=Path, required=True,
                        help="Runtime state root containing data/ and build/")
    parser.add_argument("--multiplayer-root", type=Path,
                        help="Existing room-state root (defaults to sibling multiplayer/)")
    parser.add_argument("--engine-user", default="appengine")
    parser.add_argument("--engine-group", default="appengine")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if (not _SAFE_ACCOUNT.fullmatch(args.engine_user)
            or not _SAFE_ACCOUNT.fullmatch(args.engine_group)):
        parser.error("invalid engine account")
    try:
        pwd.getpwnam(args.engine_user)
        grp.getgrnam(args.engine_group)
    except KeyError:
        parser.error("engine user or group does not exist")
    roots = [str(path.resolve(strict=True)) for path in args.apps_root]
    state = str(args.state_root.resolve(strict=True))
    multiplayer_root = args.multiplayer_root or args.state_root.parent / "multiplayer"
    if not multiplayer_root.is_dir():
        parser.error("multiplayer root must be an existing directory")
    multiplayer = str(multiplayer_root.resolve(strict=True))
    if any(not Path(path).is_dir() for path in (*roots, state, multiplayer)):
        parser.error("app and state roots must be directories")
    if os.geteuid() == 0:
        try:
            _check_broker_traversal([*roots, state, multiplayer])
        except ValueError as exc:
            parser.error(str(exc))
    policy = json.dumps({"apps_roots": roots, "state_root": state,
                         "multiplayer_root": multiplayer,
                         "engine_user": args.engine_user,
                         "engine_group": args.engine_group},
                        sort_keys=True, indent=2).encode() + b"\n"
    files = {LIB / "app_engine" / name: REPO / "app_engine" / name
             for name in MODULES}
    files[LIB / "isolated_exec.py"] = REPO / "app_engine" / "isolated_exec.py"
    files[LIB / "tcgcsv_gateway.py"] = REPO / "app_engine" / "tcgcsv_gateway.py"
    for source in (REPO / "app_engine" / "multiplayer").glob("*.mjs"):
        files[LIB / "multiplayer" / source.name] = source
    socket_source = REPO / "scripts" / "systemd" / "app-engine-runner.socket"
    service_source = REPO / "scripts" / "systemd" / "app-engine-runner@.service"
    files[SYSTEMD / socket_source.name] = socket_source
    files[SYSTEMD / service_source.name] = service_source
    gateway_source = REPO / "scripts" / "systemd" / "app-engine-tcgcsv-gateway.service"
    files[SYSTEMD / gateway_source.name] = gateway_source
    for source in files.values():
        if not source.is_file():
            parser.error(f"missing runner source file: {source}")
    if args.check:
        print("Runner installation is ready for a root-owned release checkout.")
        return 0
    if os.geteuid() != 0:
        parser.error("--apply must run as root")
    try:
        _install_release(files, policy, args.engine_user, args.engine_group)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "app-engine-runner.socket"], check=True)
    subprocess.run(["systemctl", "enable", "app-engine-tcgcsv-gateway.service"], check=True)
    subprocess.run(["systemctl", "restart", "app-engine-tcgcsv-gateway.service"], check=True)
    print("Isolated runner socket and price gateway installed; app-engine mode is unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
