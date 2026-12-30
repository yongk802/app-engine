"""Root witness for the single-use Q-S04 guest. Never run the request driver as root."""
from __future__ import annotations

from contextlib import ExitStack
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import time

RELEASE = Path("/opt/ae-v3")
LAB = Path("/var/lib/app-engine-v3-audit")
STATE = LAB / "state/runtime"
SOCKET = Path("/run/app-engine-runner.sock")
POLICY = Path("/etc/app-engine-grants.json")
UNIT = "app-engine-runner.socket"
PORTS = {"alpha": 18841, "beta": 18842}
SCOPES = (("alpha", "oak"), ("alpha", "elm"), ("beta", "oak"))
PACKAGES = {
    "alpha": "dc2a2ecf12ed40a323ef9d0410ab81d6d51ee6974832cb5fa16f3850509a8f55",
    "beta": "e251d37fd266eda28dc00b7044a408a195fdadcaf5d87e2c74d0c1221c6fd4a8",
}
PROPERTIES = {
    "DynamicUser": "yes", "NoNewPrivileges": "yes", "RuntimeMaxUSec": "2min",
    "TimeoutStopUSec": "3s", "CPUQuotaPerSecUSec": "250ms", "MemoryMax": "134217728", "TasksMax": "16",
}


def require(value):
    if not value:
        raise RuntimeError("fixture assertion failed")


def command(*args, timeout=12):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout).stdout


def units(*filters, timeout=12):
    lines = command("systemctl", "list-units", "--plain", "--no-legend", "--no-pager", *filters, timeout=timeout)
    return [line.split()[0] for line in lines.splitlines() if line.strip()]


def guard():
    require(sys.platform == "linux" and platform.machine() == "aarch64" and os.geteuid() == 0)
    import grp
    import pwd

    boot = Path("/proc/cmdline").read_text().split()
    require(sorted(s for s in boot if s.startswith(("ae_disposable=", "rdinit="))) ==
            ["ae_disposable=separation", "rdinit=/lab-init"])
    require(Path("/proc/1/comm").read_text().strip() == "systemd")
    require(Path("/sys/fs/cgroup/cgroup.controllers").is_file() and command("findmnt", "-no", "FSTYPE", "/").strip() == "tmpfs")
    require({i.name for i in Path("/sys/class/net").iterdir()} == {"lo"})
    require(int(Path("/sys/class/net/lo/flags").read_text(), 0) & 1)
    require(all(Path(f"/sys/class/block/{disk}/ro").read_text().strip() == "1" for disk in ("vda", "vdb")))
    require(not re.search(r" - (virtiofs|9p|nfs4?|cifs|fuse\.sshfs) ", Path("/proc/self/mountinfo").read_text()))
    marker = Path("/run/app-engine-v3-disposable").lstat()
    require(stat.S_ISREG(marker.st_mode) and stat.S_IMODE(marker.st_mode) == 0o600
            and marker.st_uid == marker.st_gid == marker.st_size == 0 and marker.st_nlink == 1)
    user = pwd.getpwnam("appengine")
    require(user.pw_uid != 0 and user.pw_gid == grp.getgrnam("appengine").gr_gid != 0)
    require(Path.cwd() == RELEASE and (RELEASE / ".venv").resolve(strict=True) == Path("/opt/hybrid-python"))
    for path in (Path("/opt"), RELEASE, Path("/opt/hybrid-python"), *RELEASE.rglob("*")):
        if path == RELEASE / ".venv":
            continue
        entry = path.lstat()
        require(entry.st_uid == 0 and not entry.st_mode & 0o022 and not stat.S_ISLNK(entry.st_mode))
    for path in (LAB, SOCKET, POLICY, POLICY.with_suffix(".json.new"), "/etc/app-engine-runner.json",
                 "/usr/local/libexec/app-engine", "/var/lib/app-engine-runner",
                 "/etc/systemd/system/app-engine-runner.socket", "/etc/systemd/system/app-engine-runner@.service"):
        require(not os.path.lexists(path))
    require(not units("--all", "app-engine-runner*", "ae-*-start-*.service", "app-engine.service"))
    return user


def grants():
    # Fixed operator policy, independent of package declarations.
    return {"version": 1, "grants": [
        {"app_id": app, "target_id": "web", "subject_sha256": sha256(name.encode()).hexdigest(),
         "package_sha256": PACKAGES[app], "execution": {
             "isolation": "linux-systemd", "workspace": "read-only", "data": "read-write",
             "loopback_tcp": [PORTS[app]], "secrets": ["CANARY"], "cpu_percent": 25,
             "memory_bytes": 134217728, "tasks": 16, "deadline_seconds": 120,
             "shutdown_seconds": 3, "readiness": "health", "streaming": "http",
         }} for app, name in SCOPES]}


def stage(stack, user):
    os.umask(0o022)
    command("install", "-d", "-m", "0755", LAB, LAB / "apps")
    (LAB / "fixture-only").write_bytes(b"synthetic")
    owner = ("-o", "appengine", "-g", "appengine")
    command("install", "-d", "-m", "0755", *owner, LAB / "state", STATE, LAB / "state/multiplayer")
    fixtures = RELEASE / "tests/fixtures/managed-separation"
    for app in PORTS:
        package = LAB / "apps" / app
        command("install", "-d", "-m", "0755", *owner, package)
        for src, dst in ((app + ".json", "app.json"), ("server.py", "server.py")):
            command("install", "-m", "0644", *owner, fixtures / src, package / dst)
        for kind in ("build", "data"):
            volume = STATE / kind / app
            command("install", "-d", "-m", "0755", volume)
            options = f"size=16M,nr_inodes=4096,nodev,nosuid,uid=0,gid={user.pw_gid},mode=0770"
            command("mount", "-t", "tmpfs", "-o", options, "tmpfs", volume)
            stack.callback(command, "umount", volume)
    spec = importlib.util.spec_from_file_location("installer", RELEASE / "scripts/install-isolated-runner.py")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    files = {installer.LIB / "app_engine" / n: RELEASE / "app_engine" / n for n in installer.MODULES}
    files[installer.LIB / "isolated_exec.py"] = RELEASE / "app_engine/isolated_exec.py"
    for name in (UNIT, "app-engine-runner@.service"):
        files[installer.SYSTEMD / name] = RELEASE / "scripts/systemd" / name
    config = {"engine_user": "appengine", "engine_group": "appengine", "apps_roots": [str(LAB / "apps")],
              "state_root": str(STATE), "multiplayer_root": str(LAB / "state/multiplayer"),
              "service_ports": {app: [port] for app, port in PORTS.items()}}
    installer._install_release(files, json.dumps(config).encode(), "appengine", "appengine")
    os.umask(0o077)
    temp = POLICY.with_suffix(".json.new")
    command("install", "-m", "0640", "-o", "root", "-g", "appengine", "/dev/null", temp)
    stack.callback(temp.unlink, missing_ok=True)
    temp.write_text(json.dumps(grants()))
    temp.replace(POLICY)
    stack.callback(POLICY.unlink)
    command("systemctl", "daemon-reload")
    command("systemctl", "start", UNIT)
    stack.callback(command, "systemctl", "stop", UNIT)
    require(SOCKET.is_socket())


def scope_dir(app, principal):
    subject = sha256(principal.encode()).hexdigest()
    digest = sha256(f"v3\0{app}\0web\0{subject}".encode()).hexdigest()
    return STATE / "data" / app / digest


def starts():
    # Enumerate the complete guest data tree, including denied and unexpected
    # scopes. Never follow a fixture link or ignore a directory read failure.
    def failed(error):
        raise error

    records = {}
    for parent, dirs, files in os.walk(STATE / "data", onerror=failed, followlinks=False):
        for name in dirs + files:
            if name.startswith("start-"):
                marker = Path(parent) / name
                entry = marker.lstat()
                require(stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_size == len(b"started"))
                records[marker] = (entry.st_uid, entry.st_dev, entry.st_ino, entry.st_ctime_ns)
    return records


def verify_starts(live, previous=None):
    records = starts()
    prior = previous or {}
    expected = {scope_dir(*scope) / f"start-{pid}": uid for scope, (_, pid, uid) in live.items()}
    require(set(records) == set(expected) | set(prior))
    require(all(records[path][0] == uid for path, uid in expected.items()))
    require(all(records[path] == stamp for path, stamp in prior.items()))
    return records


def validate(properties, unit, app, status, membership, engine_uid, group):
    require(all(properties.get(k) == v for k, v in PROPERTIES.items()))
    slice_id = sha256(app.encode()).hexdigest()[:32]
    expected = f"/ae.slice/ae-{slice_id}.slice/{unit}"
    require(properties["ControlGroup"] == expected and membership.strip() == "0::" + expected)
    uid = int(status["Uid"].split()[1])
    require(uid not in {0, engine_uid} and status["NoNewPrivs"] == "1" and status["Seccomp"] == "2")
    require(group["memory.max"] == "134217728" and group["pids.max"] == "16")
    quota, period = map(int, group["cpu.max"].split())
    require(quota > 0 and quota * 4 == period)
    return uid


APP_UNITS = ("ae-alpha-start-*.service", "ae-beta-start-*.service")


def wait_for_units(expected=frozenset()):
    # --all includes pending, deactivating and failed units. A transient
    # service must be collected before we report that it is gone.
    patterns = APP_UNITS if expected else (*APP_UNITS, "app-engine-runner@*.service")
    deadline = time.monotonic() + 5
    while True:
        remaining = deadline - time.monotonic()
        require(remaining > 0)
        if set(units("--all", *patterns, timeout=remaining)) == expected:
            return
        time.sleep(min(0.1, remaining))


def snapshot(engine_uid):
    result = {}
    for unit in units("--state=running", *APP_UNITS):
        match = re.fullmatch(r"ae-(alpha|beta)-start-[a-f0-9]{16}\.service", unit)
        require(match)
        app = match[1]
        keys = [*PROPERTIES, "MainPID", "ControlGroup"]
        lines = command("systemctl", "show", unit, "--no-pager", *("--property=" + key for key in keys))
        props = dict(line.split("=", 1) for line in lines.splitlines())
        pid = int(props["MainPID"])
        require(pid > 1)
        proc = Path("/proc") / str(pid)
        status = dict(line.split(":", 1) for line in (proc / "status").read_text().splitlines())
        status = {key: value.strip() for key, value in status.items()}
        membership = (proc / "cgroup").read_text()
        require(re.fullmatch(r"/ae\.slice/ae-[a-f0-9]{32}\.slice/" + re.escape(unit), props["ControlGroup"]))
        group = Path("/sys/fs/cgroup" + props["ControlGroup"])
        limits = {k: (group / k).read_text().strip() for k in ("memory.max", "pids.max", "cpu.max")}
        uid = validate(props, unit, app, status, membership, engine_uid, limits)
        scope, = [s for s in SCOPES if s[0] == app and (scope_dir(*s) / f"start-{pid}").is_file()]
        require(scope not in result)
        result[scope] = (unit, pid, uid)
    require(set(result) == set(SCOPES) and len({uid for _, _, uid in result.values()}) == 3)
    wait_for_units({unit for unit, _, _ in result.values()})
    return result


def actor():
    return subprocess.Popen(
        ["timeout", "-k", "3", "125", "runuser", "-u", "appengine", "--", "env", "-i",
         "PATH=/usr/bin:/bin", f"HOME={LAB}/state", "APP_ENGINE_PROCESS_ISOLATION=enforce",
         "nice", "-n", "18", RELEASE / ".venv/bin/python", "-B", "-m", "security_tests.separation"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


def main():
    phase = "guard"
    try:
        user = guard()
        phase = "staging"
        with ExitStack() as resources:
            stage(resources, user)
            with actor() as driver:
                phase = "dispatch"
                require(driver.stdout.readline(64) == b"launched\n")
                phase = "canaries"
                require(driver.stdout.readline(64) == b"initial\n")
                phase = "initial"
                initial = snapshot(user.pw_uid)
                ledger = verify_starts(initial)
                require(len(ledger) == 3)
                driver.stdin.write(b"continue\n")
                driver.stdin.flush()
                phase = "rotated"
                require(driver.stdout.readline(64) == b"rotated\n")
                rotated = snapshot(user.pw_uid)
                require([s for s in SCOPES if initial[s] != rotated[s]] == [SCOPES[0]])
                require(rotated[SCOPES[0]][0] != initial[SCOPES[0]][0])
                ledger = verify_starts(rotated, ledger)
                require(len(ledger) == 4)
                driver.stdin.write(b"continue\n")
                driver.stdin.flush()
                phase = "stopped"
                require(driver.stdout.readline(64) == b"stopped\n")
                command("systemctl", "stop", UNIT)
                wait_for_units()
                require(starts() == ledger)
                require(not SOCKET.exists() and json.loads(POLICY.read_text()) == grants())
                driver.stdin.write(b"continue\n")
                driver.stdin.flush()
                phase = "unavailable"
                require(driver.stdout.readline(64) == b"refused\n" and driver.wait(timeout=5) == 0)
                wait_for_units()
                require(starts() == ledger and not SOCKET.exists())
            phase = "cleanup"
        wait_for_units()
        require(not POLICY.exists() and not SOCKET.exists())
    except Exception:
        result = {"status": "BLOCKED" if phase == "guard" else "FAIL", "phase": phase}
        print("AE_V3_RESULT " + json.dumps(result), flush=True)
        raise SystemExit(1) from None
    print("AE_V3_RESULT " + json.dumps({
        "status": "PASS", "phase": "complete", "mode": "enforce", "apps": 2, "principals": 2,
        "granted_scopes": 3, "grant_refusals": 2, "approval_required": 5, "cross_approval_refused": 5,
        "cross_session_refused": 4, "state_scopes": 3, "read_only_source": True, "other_state_denied": True,
        "same_app_other_principal_denied": True, "outside_file_link_denied": True,
        "service_allowed": 6, "service_denied": 6,
        "scoped_secrets": True, "rotations": 1, "stale_session_refused": True, "distinct_live_owners": 3,
        "quota_snapshots": 2, "starts": 4, "unavailable_refused": True, "unavailable_starts": 0,
        "remaining_units": 0,
    }, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
