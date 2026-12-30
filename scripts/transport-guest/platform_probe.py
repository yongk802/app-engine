"""Private systemd boot inventory. Only emit a fixed set of non-identity facts."""
import ctypes
import importlib.metadata
import json
import platform
import subprocess
import sys
from pathlib import Path


def supported(meta):
    return (not meta["network_devices"] and not meta["shares"] and meta["landlock"] >= 4
            and all(meta[k] for k in ("bpf", "seccomp", "cgroup", "locked")))


def matches_lock():
    lock = Path("requirements.txt").read_bytes()
    if lock != Path("/lab/requirements.txt").read_bytes():
        return False
    # Parse the exported requirements with the guest's offline pip. Refuse
    # unsupported markers, ambiguous pins and missing distributions.
    try:
        from pip._vendor.packaging.requirements import Requirement
        packages = {}
        for line in lock.decode().splitlines():
            if not line or line.startswith(("#", " ", "\t")):
                continue
            requirement = Requirement(line.removesuffix("\\").strip())
            if requirement.marker is not None and not requirement.marker.evaluate():
                continue
            pin = importlib.metadata.version(requirement.name)
            if requirement.name in packages or str(requirement.specifier) != "==" + pin:
                return False
            packages[requirement.name] = pin
        return {"uvicorn", "fastapi", "cryptography", "starlette"} <= packages.keys()
    except (ImportError, ValueError):
        return False


def main():
    if sys.platform != "linux" or platform.machine() != "aarch64" or Path("/proc/1/comm").read_text().strip() != "systemd":
        raise SystemExit(2)
    if "rdinit=/lab-init" not in Path("/proc/cmdline").read_text().split():
        raise SystemExit(2)
    # Version query for Linux's landlock_create_ruleset API. No policy changes.
    abi = ctypes.CDLL(None, use_errno=True).syscall(444, ctypes.c_void_p(), ctypes.c_size_t(0), 1)
    ctrls = Path("/sys/fs/cgroup/cgroup.controllers").read_text().split()
    version = subprocess.check_output(["/usr/lib/systemd/systemd", "--version"], timeout=3, text=True).split()
    meta = {
        "kernel": platform.release(), "systemd": int(version[1]), "python": platform.python_version(),
        "host": platform.machine(), "landlock": max(0, abi), "cgroup": {"cpu", "memory", "pids"} <= set(ctrls),
        "seccomp": "+SECCOMP" in version and Path("/proc/sys/kernel/seccomp/actions_avail").exists(),
        "bpf": "+BPF_FRAMEWORK" in version and Path("/sys/fs/bpf").is_dir(),
        "network_devices": len(list(Path("/sys/class/net").iterdir())) - 1,
        "shares": sum(line.split()[2] in {"9p", "virtiofs"} for line in Path("/proc/mounts").read_text().splitlines()),
        "locked": matches_lock(),
    }
    print("AE_GUEST_META " + json.dumps(meta, sort_keys=True), flush=True)
    if not supported(meta):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
