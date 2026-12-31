"""Launch only the pinned networkless app and its disposable loopback shaper."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import time

from http3_mixed_diagnostic import ARMS, require
from run_linux_provider import local_docker, unique
import stage_http3_artifacts as stage

IMAGE = "sha256:0e547bede90597bebdda75f03a9cb40ce07a18970ad375ec95fa7f530a76642b"
PRIVATE_ID = re.compile("[0-9a-f]{64}")
SHAPER = Path(__file__).with_name("http3_mixed_shape.py")
LAUNCH = r"""
set -eu
umask 077
cd /tmp
mkdir lab
cd lab
unset SSLKEYLOGFILE PYTHONPATH PYTHONOPTIMIZE
export HOME=/tmp TMPDIR=/tmp LC_ALL=C PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH=/opt/nghttp3-incremental/lib:/opt/h3curl/lib
head -c "$1" > stage.tar
printf '%s  stage.tar\n' "$2" | sha256sum -c - >/dev/null
tar xf stage.tar
exec /opt/benchmark-venv/bin/python -I -B -u -c \
    'import sys;sys.path.insert(0, "/tmp/lab/scripts");import http3_mixed_guest as g;sys.exit(g.main())' "$3" "$4"
"""


def daemon(work):
    require(not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"))
    endpoint = stage.run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    docker = local_docker(endpoint)
    require(Path(endpoint.removeprefix("unix://")).is_socket())
    config = work / "config"
    config.mkdir(mode=0o700)
    docker += ("--config", str(config))
    version = stage.run(*docker, "info", "--format", "{{.OSType}} {{.Architecture}} {{.ServerVersion}}")
    require(re.fullmatch(r"linux aarch64 [0-9.]+", version))
    fields = '{{.Id}} {{.Os}} {{.Architecture}} {{if index .Config "Volumes"}}1{{else}}0{{end}}'
    require(stage.run(*docker, "image", "inspect", "--format", fields, IMAGE) == IMAGE + " linux arm64 0")
    return docker, version


def common(cid, label):
    return ["run", "--rm", "--cidfile", str(cid), "--label", label, "--pull=never", "--platform=linux/arm64",
            "--read-only", "--cap-drop=ALL", "--log-driver=none", "--security-opt=no-new-privileges",
            "--ulimit=core=0:0", "--pids-limit=128", "-i"]


def application(arm, mode, raw):
    require(arm in ARMS and 0 < len(raw) <= 64 << 20)
    require(mode in ("probe", "mixed") or arm == "go_h3" and mode in ("reads-probe", "reads-mixed"))
    return ["--network=none", "--user=65534:65534", "--init", "--memory=1536m", "--cpus=4",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777,size=512m", "-e", "APP_ENGINE_MIXED_GUEST=1",
            "--entrypoint", "/bin/sh", IMAGE, "-ec", LAUNCH, "runner", str(len(raw)),
            hashlib.sha256(raw).hexdigest(), arm, mode]


def shaper(row, cid, seed, *, study=False):
    port, netns = row["port"], row["netns"]
    require(PRIVATE_ID.fullmatch(cid) and row["event"] == "ready" and row["arm"] in ARMS)
    require(type(study) is bool and (not study or row["arm"] == "go_h3"))
    seeds = range(20261222, 20261246, 2) if study else (20261222, 20261224)
    require(type(port) is int and 1024 <= port <= 65535 and type(netns) is int and 0 < netns < 2**64
            and netns != 4026531993 and type(seed) is int and seed in seeds)
    proto = "tcp" if row["arm"] == "nginx_h2" else "udp"
    return ["--network=container:" + cid, "--user=0:0", "--cap-add=NET_ADMIN", "--memory=192m", "--cpus=1",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777,size=16m",
            "-e", "APP_ENGINE_MIXED_NETNS=" + str(netns), "-e", "APP_ENGINE_MIXED_SHAPER=1",
            "--entrypoint", "/opt/benchmark-venv/bin/python", IMAGE, "-I", "-B", "-u", "-c",
            SHAPER.read_text(), proto, str(port), str(seed)] + (["reads-v1"] if study else [])


def find(docker, label):
    return stage.run(*docker, "ps", "-aq", "--no-trunc", "--filter", "label=" + label, seconds=10)


def owned(docker, cid, label, network, user):
    require(cid.is_file() and not cid.is_symlink())
    value = cid.read_text().strip()
    require(PRIVATE_ID.fullmatch(value) and find(docker, label) == value)
    fields = ("{{.Id}} {{.Image}} {{.State.Running}} {{.HostConfig.NetworkMode}} {{.HostConfig.Privileged}} "
              "{{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{if index .HostConfig \"PortBindings\"}}1{{else}}0{{end}}")
    require(stage.run(*docker, "inspect", "--format", fields, value, seconds=10) ==
            f"{value} {IMAGE} true {network} false true {user} 0")
    return value


def removed(docker, cid, label):
    for pause in (0, .1, .4):
        if pause:
            time.sleep(pause)
        remaining = find(docker, label)
        if not remaining:
            return "absent"
    require(PRIVATE_ID.fullmatch(remaining) and cid.is_file() and not cid.is_symlink()
            and cid.read_text().strip() == remaining)
    stage.run(*docker, "rm", "-f", remaining, seconds=15)
    require(not find(docker, label))
    return "forced"


class Frames:
    """Bound aggregate reads by a single trial deadline, even for fragmented JSON."""
    def __init__(self, source, seconds):
        self.source = source
        self.buffer = bytearray()
        self.deadline = time.monotonic() + seconds

    def _get(self, size):
        remaining = self.deadline - time.monotonic()
        require(remaining > 0 and select.select([self.source], [], [], remaining)[0])
        return os.read(self.source.fileno(), min(65536, size))

    def read(self, limit, event):
        offset = 0
        while (end := self.buffer.find(b"\n", offset)) < 0:
            offset = len(self.buffer)
            require(offset < limit)
            chunk = self._get(limit - offset)
            require(chunk)
            self.buffer.extend(chunk)
        require(0 < end < limit)
        row = json.loads(bytes(self.buffer[:end]), object_pairs_hook=unique)
        del self.buffer[:end + 1]
        require(isinstance(row, dict) and row.get("event") in (event, "end"))
        json.dumps(row, allow_nan=False)
        return row

    def finish(self):
        require(not self.buffer and not self._get(1))


class Job:
    def __init__(self, process, docker, cid, label, seconds):
        self.process = process
        self.frames = Frames(process.stdout, seconds)
        self.docker, self.cid, self.label = docker, cid, label

    def check(self, network, user):
        return owned(self.docker, self.cid, self.label, network, user)

    def write(self, payload):
        pipe = self.process.stdin
        os.set_blocking(pipe.fileno(), False)
        view = memoryview(payload)
        deadline = time.monotonic() + 30
        while view:
            wait = deadline - time.monotonic()
            require(wait > 0 and select.select([], [pipe], [], wait)[1])
            try:
                sent = os.write(pipe.fileno(), view[:65536])
            except BlockingIOError:
                continue
            require(sent > 0)
            view = view[sent:]

    def finish(self, status):
        self.frames.finish()
        rc = self.process.wait(timeout=10)
        require(rc == int(status != "PASS"))


@contextmanager
def start(docker, work, role, args, result):
    label = f"app-engine.mixed-{role}=" + secrets.token_hex(16)
    require(not find(docker, label))
    cid = work / (role + ".cid")
    result[role] = "unverified"
    try:
        with subprocess.Popen([*docker, *common(cid, label), *args], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                              env={"HOME": str(work), "PATH": os.environ["PATH"]}) as process:
            try:
                yield Job(process, docker, cid, label, 305 if role == "app" else 280)
            finally:
                if process.poll() is None:
                    process.stdin.close()
                    try:
                        process.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
    finally:
        result[role] = removed(docker, cid, label)
        require(result[role] == "absent")
