"""Unprivileged guest reporter. Only validated, bounded switch results can reach the serial port."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_linux_switch as switch
from run_linux_provider import require, unique

LAB = Path("/opt/ae-v3")
PHASES = ("guard", "payload", "extract", "exercise", "timeout", "receipt")
MAX_OUT, MAX_ERR, CHUNK = 16384, 1023, 768


def success(stdout, stderr, code, pins):
    """Both sides verify actual bytes and markers. Never echo arbitrary command output."""
    require(type(code) is int and code == 0)
    result = {"exit": code}
    evidence = switch.accepted(stdout, stderr, pins, pins["tools"], result)
    require(evidence["inputs"]["nginx_sha256"] == pins["nginx"])
    result.update(evidence=evidence, stderr_sha256=switch.sha(stderr))
    head = f"AE_GUEST_SWITCH {code} {len(stdout)} {switch.sha(stdout)} {switch.sha(stderr)} {pins['tools']['payload']}"
    data = stdout + stderr
    frames = [f"AE_GUEST_BYTES {pos} ".encode() + base64.b64encode(data[pos:pos + CHUNK])
              for pos in range(0, len(data), CHUNK)]
    return [head.encode(), *frames], result


def failure(phase, stdout=b"", stderr=b""):
    require(phase in PHASES)
    summary = {"phase": phase, "disposition": switch.disposition(stdout),
               "capture_over_limit": len(stdout) > MAX_OUT or len(stderr) > MAX_ERR,
               "captured_stdout_sha256": switch.sha(stdout), "captured_stderr_sha256": switch.sha(stderr)}
    return b"AE_GUEST_FAILURE " + json.dumps(summary, sort_keys=True).encode()


def credentials(status):
    fields = dict(row.split(":", 1) for row in status.splitlines() if ":" in row)
    for key in ("Uid", "Gid"):
        require(fields[key].split() == ["65534"] * 4)
    require(not fields["Groups"].strip() and fields["NoNewPrivs"].strip() == "1")
    for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        require(int(fields[key], 16) == 0)


def check_role(args):
    require(sorted(s for s in args if s.startswith(("ae_disposable=", "rdinit="))) ==
            ["ae_disposable=switch", "rdinit=/lab-init"])


def guard():
    require(sys.platform == "linux" and os.uname().machine == "aarch64" and os.getcwd() == "/tmp")
    credentials(Path("/proc/self/status").read_text())
    check_role(Path("/proc/cmdline").read_text().split())
    require(Path("/proc/1/comm").read_text().strip() == "systemd")
    require([p.name for p in Path("/sys/class/net").iterdir()] == ["lo"])
    require(int(Path("/sys/class/net/lo/flags").read_text(), 0) & 1)
    require(all(Path(f"/sys/class/block/{disk}/ro").read_text().strip() == "1" for disk in ("vda", "vdb")))
    require(not any(row.split()[2] in ("9p", "virtiofs", "nfs", "nfs4", "cifs", "fuse.sshfs")
                    for row in Path("/proc/mounts").read_text().splitlines()))
    info = Path("/tmp").stat()
    require(info.st_uid == info.st_gid == 65534 and stat.S_IMODE(info.st_mode) == 0o700)
    mount = subprocess.check_output(["/usr/bin/findmnt", "-no", "FSTYPE,OPTIONS", "-T", "/tmp"],
                                    timeout=3, text=True, stderr=subprocess.DEVNULL).split()
    require(len(mount) == 2 and mount[0] == "tmpfs")
    flags = mount[1].split(",")
    require({"rw", "nosuid", "nodev"} <= set(flags) and "noexec" not in flags and not any(Path("/tmp").iterdir()))


def checked_payload():
    for name, limit in (("switch-pins.json", 8192), ("switch.tar", 160 * 1024**2)):
        info = (LAB / name).lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
                and not info.st_mode & 0o022 and 0 < info.st_size < limit)
    pins = json.loads((LAB / "switch-pins.json").read_bytes(), object_pairs_hook=unique)
    with (LAB / "switch.tar").open("rb") as payload:
        require(hashlib.file_digest(payload, "sha256").hexdigest() == pins["tools"]["payload"])
    return pins


def capture():
    # close_fds and explicit streams keep the verifier and all its children off the console.
    with tempfile.TemporaryFile(dir="/tmp") as out, tempfile.TemporaryFile(dir="/tmp") as err:
        try:
            done = subprocess.run(["/bin/bash", "/tmp/run-switch.sh", "guest"], stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=err, close_fds=True, timeout=160)
            code = done.returncode
        except subprocess.TimeoutExpired:
            # A killed verifier can leave a plausible partial result. Retain
            # bounded evidence of that attempt without accepting its output.
            code = None
        out.seek(0)
        err.seek(0)
        return out.read(MAX_OUT + 1), err.read(MAX_ERR + 1), code


def main():
    phase = "guard"
    stdout = stderr = b""
    try:
        os.umask(0o077)
        guard()
        phase = "payload"
        pins = checked_payload()
        phase = "extract"
        subprocess.run(["/usr/bin/tar", "--no-same-owner", "-xf", LAB / "switch.tar"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, timeout=10, check=True)
        phase = "exercise"
        stdout, stderr, code = capture()
        if code is None:
            phase = "timeout"
            raise ValueError("guest deadline")
        phase = "receipt"
        rows, _ = success(stdout, stderr, code, pins)
    except (AttributeError, KeyError, OSError, RecursionError, subprocess.SubprocessError, TypeError, ValueError):
        sys.stdout.buffer.write(failure(phase, stdout, stderr) + b"\n")
        return 1
    sys.stdout.buffer.write(b"\n".join(rows) + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
