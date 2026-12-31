"""Disposable, hash-pinned control for the Mac delivery comparison."""
from __future__ import annotations

from contextlib import contextmanager
import json
import subprocess

import http3_mixed_server as mixed
import http3_static_server as server
from http3_static_cells import require
import stage_http3_artifacts as stage

SHA256 = "151fe2febcc0e7baf8a88d2e206953b813975aca3b0e35dd5573d826972caecd"
ARCHIVE = "d075afc620376679a77b453399bf7ada264cab3280b2833e4ed1372abc0c1c13"
ARCHIVE512 = "166a8fdd183dc597ebe3a12d71e2e8eb313ab673ae8d3e286cb92bb0078d04233c23347543f7d7e8285b44136416e6718b0d106afe973de8ede4d81b6809c6bb"
PACKAGE = "github.com/caddyserver/caddy/v2"
QUIC = "github.com/quic-go/quic-go"
CONTROL = {"sha256": SHA256, "archive": ARCHIVE, "sha512": ARCHIVE512, "go": "go1.27.3",
           "version": "v2.11.9", "quic_go": "v0.63.0"}
OPTIONS = {"caddy": 16, "caddy2": 2}


def pin(binary):
    require(binary.is_absolute() and binary.is_file() and not binary.is_symlink() and stage.sha(binary) == SHA256)
    info = stage.run("go", "version", "-m", binary).splitlines()
    require(info[0].endswith(" " + CONTROL["go"]))
    rows = [line.split() for line in info[1:]]
    require(all(["build", key] in rows for key in ("GOARCH=arm64", "GOOS=darwin", "CGO_ENABLED=0")))
    for name, key in ((PACKAGE, "version"), (QUIC, "quic_go")):
        require([row[2] for row in rows if row[:2] == ["dep", name]] == [CONTROL[key]])
    return CONTROL.copy()


def parallelism(log, label):
    require(log.is_file() and not log.is_symlink() and log.stat().st_size < 1 << 20)
    expected = ('maxprocs: Honoring GOMAXPROCS="2" as set in environment' if label == "caddy2"
                else "maxprocs: Leaving GOMAXPROCS=16: CPU quota undefined")
    with log.open("rb") as stream:
        msg, = (json.loads(row)["msg"] for row in stream if b"maxprocs:" in row)
    require(msg == expected)
    return OPTIONS[label]


@contextmanager
def proxy(label, binary, root, backend, context):
    require(label in OPTIONS)
    pin(binary)
    port = mixed._port()
    require(1024 <= port <= 65535 and port != backend)
    _, *command = mixed.control("caddy_h3", root, root, port, backend)
    env = {"HOME": str(root), "TMPDIR": str(root), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    if label == "caddy2":
        env["GOMAXPROCS"] = "2"
    log = root / "caddy.log"
    with log.open("xb") as output, subprocess.Popen(
        [binary, *command], cwd=root, env=env, stdin=subprocess.DEVNULL,
        start_new_session=True, stdout=output, stderr=output,
    ) as child:
        try:
            status = server.tls._wait_for_tls(child, log, port, context)
            require(status["cipher"] == "TLS_AES_128_GCM_SHA256")
            parallelism(log, label)
            yield port, child.pid
        finally:
            with server.drain.defer_interrupts():
                live = child.poll() is None
                if live:
                    child.terminate()
                try:
                    child.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=3)
                    raise
                require(server.drain.join_groups(child, [child.pid]))
                require(live and child.returncode == 0)
                parallelism(log, label)
