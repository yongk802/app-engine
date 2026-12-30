"""Boot one new no-share Apple Silicon Linux guest. Discard all writable state."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
ISOLATED = HERE.parent / "http3-buffer-lab/isolated"
ROOT_IMAGE = "b70d2c9804f8f2f35c09f7b3e0146e9180dd6d80d813f8002a5dca64dd2e952f"
BOOT = ("init", "disks", "image", "payload", "systemd", "services")
GRANTS = ("provision", "permissions", "separation")
PHASES = {"guard", "staging", "broker", "no_grant", "grant", "dispatch", "systemd", "cgroup", "revocation", "cleanup"}
EXPECTED = {"status": "PASS", "phase": "complete", "no_grant": True, "approval_required": True, "approved": True,
            "proxied": True, "active_units": 1, "systemd": True, "cgroup": True, "revoked": True,
            "prior_session": True, "remaining_units": 0}

SEPARATION_PHASES = {"guard", "staging", "dispatch", "canaries", "initial", "rotated", "stopped", "unavailable", "cleanup"}
SEPARATION = {
    "status": "PASS", "phase": "complete", "mode": "enforce", "apps": 2, "principals": 2,
    "granted_scopes": 3, "grant_refusals": 2, "approval_required": 5, "cross_approval_refused": 5,
    "cross_session_refused": 4, "state_scopes": 3, "read_only_source": True, "other_state_denied": True,
    "same_app_other_principal_denied": True, "outside_file_link_denied": True,
    "service_allowed": 6, "service_denied": 6,
    "scoped_secrets": True, "rotations": 1, "stale_session_refused": True, "distinct_live_owners": 3,
    "quota_snapshots": 2, "starts": 4, "unavailable_refused": True, "unavailable_starts": 0,
    "remaining_units": 0,
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        h = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def stage_input(path: Path, target: Path, expected: str) -> None:
    """Never attach the source path. Verify exactly the private bytes to be booted."""
    if os.name != "posix" or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("untrusted guest input")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("untrusted guest input")
        with target.open("xb") as out:
            shutil.copyfileobj(stream, out, 1024 * 1024)
    target.chmod(0o400)
    if digest(target) != expected:
        target.unlink()
        raise ValueError("untrusted guest input")


def git(*args) -> str:
    return subprocess.check_output(["git", "-C", PROJECT, *args], text=True, timeout=20).strip()


def bootloader():
    spec = importlib.util.spec_from_file_location("fixed_boot", ISOLATED / "private_vm.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def append_switch(target, payload, pins):
    """Add the verified inner tar as opaque bytes. Never unpack it in the host or guest bootstrap."""
    length = payload.seek(0, 2)
    payload.seek(0)
    if not 0 < length < 160 * 1024**2 or hashlib.file_digest(payload, "sha256").hexdigest() != pins["tools"]["payload"]:
        raise ValueError("switch archive mismatch")
    payload.seek(0)
    data = json.dumps(pins, sort_keys=True).encode()
    with tarfile.open(target, mode="a:") as disk:
        for name, stream, size in (("switch.tar", payload, length), ("switch-pins.json", io.BytesIO(data), len(data))):
            member = tarfile.TarInfo(name)
            member.size, member.mode = size, 0o444
            disk.addfile(member, stream)


def source_disk(target: Path, role: str, *, switch=None):
    # Stage just checked-in program files. No checkout metadata, ambient
    # credentials, editable venv, diagnostic logs or host directory grants.
    if (role == "switch") != (switch is not None):
        raise ValueError("missing or misplaced switch inputs")
    files = ["requirements.txt", "scripts/transport-guest"]
    if role in ("permissions", "separation"):
        files += ["app_engine", "scripts/install-isolated-runner.py", "scripts/systemd"]
    if role == "permissions":
        files += ["security_tests/managed_v3.py", "security_tests/run_managed_v3.sh", "tests/fixtures/managed-v3"]
    elif role == "separation":
        files += ["security_tests/separation.py", "tests/fixtures/managed-separation"]
    elif role == "switch":
        # The isolated reporter checks the same allowlist as the host, outside the measured package.
        files += ["scripts/run_linux_switch.py", "scripts/run_linux_provider.py", "scripts/stage_http3_artifacts.py",
                  "scripts/transport_switch_records.py", "scripts/verify_transport_switch.py"]
    with target.open("xb") as out:
        subprocess.run(["git", "-C", PROJECT, "archive", "--format=tar", "HEAD", "--", *files],
                       stdout=out, stderr=subprocess.DEVNULL if switch else None, check=True, timeout=20)
    if switch is not None:
        append_switch(target, *switch)
    if target.stat().st_size % 512:
        raise ValueError("invalid block image")


def stage(scratch: Path, private: Path, role: str, *, switch=None) -> dict:
    vm = bootloader()
    raw = scratch / "source/root.tar"
    kernel = scratch / "kernel"
    initrd = scratch / "initrd"
    if raw.resolve() != raw or raw.stat().st_size % 512:
        raise ValueError("invalid input directory")
    stage_input(kernel, private / "kernel", vm.KERNEL)
    stage_input(initrd, private / "base", vm.INITRD)
    stage_input(raw, private / "root.tar", ROOT_IMAGE)
    (private / "Image").write_bytes(vm.image_from_kernel((private / "kernel").read_bytes()))
    ram = (private / "base").read_bytes()
    extra = vm.entrypoint((HERE / "init.sh").read_bytes())
    (private / "initrd").write_bytes(ram + bytes(-len(ram) % 4) + extra)
    source_disk(private / "stage.tar", role, switch=switch)
    for name in ("Image", "initrd", "stage.tar"):
        (private / name).chmod(0o400)
    return {"kernel": vm.KERNEL, "initrd": vm.INITRD, "root": ROOT_IMAGE,
            "boot": digest(private / "initrd"), "payload": digest(private / "stage.tar")}


def compile_guest(work: Path, *, quiet=False):
    binary = work / "guest"
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(work), "TMPDIR": str(work)}
    io_options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL} if quiet else {}
    subprocess.run(["xcrun", "swiftc", "-j", "1", "-module-cache-path", str(work / "modules"),
                    "-o", binary, HERE / "guest.swift"], check=True, env=env, timeout=150, **io_options)
    subprocess.run(["codesign", "--sign", "-", "--force", "--entitlements", ISOLATED / "virtualization.plist",
                    binary], check=True, env=env, timeout=15, **io_options)
    subprocess.run(["codesign", "--verify", "--strict", binary], check=True, env=env, timeout=15, **io_options)
    return binary


def _facts(meta):
    if not isinstance(meta, dict):
        raise ValueError
    version = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}([-+][0-9a-z.-]{1,32})?")
    if (not version.fullmatch(meta["kernel"]) or not version.fullmatch(meta["python"])
            or meta["host"] != "aarch64"):
        raise ValueError
    if any(type(meta[k]) is not int or not 0 <= meta[k] < 1000
           for k in ("network_devices", "shares", "landlock", "systemd")):
        raise ValueError
    if any(type(meta[k]) is not bool for k in ("bpf", "seccomp", "cgroup", "locked")) or len(meta) != 11:
        raise ValueError
    return meta


def _unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError
    return result


def _one(lines, label):
    rows = [row[len(label):] for row in lines if row.startswith(label)]
    if len(rows) != 1 or len(rows[0]) > 2048:
        raise ValueError
    return json.loads(rows[0], object_pairs_hook=_unique)


def _permissions(lines, role):
    expected, phases = (SEPARATION, SEPARATION_PHASES) if role == "separation" else (EXPECTED, PHASES)
    value = _one(lines, b"AE_V3_RESULT ")
    if json.dumps(value, sort_keys=True) == json.dumps(expected, sort_keys=True):
        return value
    if (isinstance(value, dict) and set(value) == {"status", "phase"}
            and value["status"] in {"FAIL", "BLOCKED"} and value["phase"] in phases):
        return value
    raise ValueError


def _markers(lines, report):
    labels = []
    for row in lines:
        if row.startswith(b"AE_GUEST_STAGE "):
            value = row.split(b" ", 1)[1].decode("ascii", errors="replace")
            if value not in BOOT + GRANTS:
                raise ValueError
            report["stage"] = value
            labels.append(value)
        else:
            kind = row.partition(b" ")[0]
            if kind not in (b"AE_GUEST_META", b"AE_V3_RESULT", b"AE_GUEST_EXIT"):
                raise ValueError
            labels.append(kind.decode("ascii"))
    report["markers"] = labels[:12]
    return labels


def parse(console: bytes, role: str) -> dict:
    report = {"status": "BLOCKED", "stage": "boot"}
    if len(console) > 262144:
        return report
    lines = [line for line in console.splitlines() if line.startswith((b"AE_GUEST_", b"AE_V3_"))]
    try:
        labels = _markers(lines, report)
        meta = report["environment"] = _facts(_one(lines, b"AE_GUEST_META "))
        if role not in ("inventory", "permissions", "separation"):
            raise ValueError
        required = [*BOOT, "AE_GUEST_META"]
        if role in ("permissions", "separation"):
            required.extend(("provision", role, "AE_V3_RESULT"))
        if labels != [*required, "AE_GUEST_EXIT"]:
            raise ValueError
        exit_code = _one(lines, b"AE_GUEST_EXIT ")
        if type(exit_code) is not int or exit_code not in (0, 1):
            raise ValueError
        if role in ("permissions", "separation"):
            message = report[role] = _permissions(lines, role)
            if message["status"] != "PASS" and exit_code == 1:
                report["status"] = message["status"]
                return report
            if message["status"] != "PASS":
                raise ValueError
        if exit_code != 0:
            raise ValueError
    except (TypeError, ValueError, KeyError, RecursionError):
        return report
    if (meta["network_devices"] or meta["shares"] or meta["landlock"] < 4
            or not all(meta[k] for k in ("bpf", "seccomp", "cgroup", "locked"))):
        return report
    return {**report, "status": "PASS", "stage": "complete"}


def run(scratch: Path, role: str) -> dict:
    if platform.system() != "Darwin" or platform.machine() != "arm64" or os.getuid() == 0:
        raise ValueError("requires an unprivileged Apple Silicon lab owner")
    if (scratch.stat().st_mode & 0o077 or scratch.stat().st_uid != os.getuid()
            or any(scratch.glob("input-*")) or git("status", "--porcelain")):
        raise ValueError("requires an idle private scratch and clean checkout")
    source = git("rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(prefix="verified-guest-", dir=scratch) as directory:
        private = Path(directory)
        inputs = stage(scratch, private, role)
        binary = compile_guest(private)
        inputs["launcher"] = digest(binary)
        start = time.monotonic()
        with tempfile.TemporaryFile(dir=private) as console:
            try:
                done = subprocess.run(
                    [binary, private, private / "root.tar", private / "stage.tar", role],
                    env={"PATH": "/usr/bin:/bin", "HOME": str(private), "TMPDIR": str(private)},
                    stdout=console, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=210,
                )
                status = done.returncode
            except subprocess.TimeoutExpired:
                status = "timeout"
            console.seek(0)
            report = parse(console.read(262145), role)
        if status != 0 or source != git("rev-parse", "HEAD") or git("status", "--porcelain"):
            report["status"] = "BLOCKED"
        return {**report, "role": role, "source": source, "inputs": inputs, "host_exit": status,
                "elapsed_s": round(time.monotonic() - start, 3), "cpus": 4, "ram_gib": 6, "disks": "two read-only",
                "network_devices": 0, "directory_shares": 0, "host": platform.platform()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("role", choices=["inventory", "permissions", "separation"])
    args = parser.parse_args()
    os.umask(0o077)
    report = run(args.scratch.resolve(strict=True), args.role)
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
