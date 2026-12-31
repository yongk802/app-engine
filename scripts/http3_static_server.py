"""Fresh loopback-only servers for the standalone conventional reference lab."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from pathlib import Path
import shutil
import socket
import subprocess
import sys

from benchmark_transport import seed_fixture
import http3_static_cells as cells
from http3_static_cells import require
import stage_http3_artifacts as artifacts
import transport_benchmark_tls as tls
import verify_transport_drain as drain
import verify_transport_legacy as legacy
import verify_transport_switch as switch

REFERENCE = "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
CANDIDATE = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
FILES = tuple(path for path in artifacts.FILES if path != "scripts")
GO = ("tcp_only", "hidden_h3")
H3_PROXY = ("caddy", "caddy2")
PROXY = ("nginx_a", "nginx_b", *H3_PROXY)


def source_revision(arm):
    if arm in GO or arm == "default":
        return CANDIDATE
    require(arm in PROXY or arm in ("direct_a", "direct_b"))
    return REFERENCE


def profile(root, binary, arm):
    source_revision(arm)
    mode = "rollback" if arm in PROXY else arm if arm in GO else "default"
    env = switch.environment(root, binary, mode)
    del env["APP_ENGINE_TRANSPORT_DIAGNOSTICS"]
    return env


def identity(root):
    return legacy.browser_identity(root, hosts=("localhost", "transport-benchmark.localhost"))


def nginx_config(port, backend):
    require(1024 <= port <= 65535 and 1024 <= backend <= 65535 and backend != port)
    config = legacy.conventional_config(port, backend)
    marker = "ssl_protocols TLSv1.3;"
    require(config.count(marker) == 1)
    return config.replace(marker, marker + """
        http2 on;
        ssl_conf_command Groups X25519MLKEM768;
        ssl_conf_command Ciphersuites TLS_AES_128_GCM_SHA256;""")


@contextmanager
def _nginx(binary, root, backend, context):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    (root / "nginx.conf").write_text(nginx_config(port, backend))
    log = root / "nginx.log"
    argv = [binary, "-p", str(root) + "/", "-c", "nginx.conf", "-e", "stderr"]
    with log.open("xb") as output, subprocess.Popen(
        argv, cwd=root, env=tls.NGINX_ENV, stdin=subprocess.DEVNULL,
        start_new_session=True, stdout=output, stderr=output,
    ) as child:
        try:
            observed = tls._wait_for_tls(child, log, port, context)
            require(observed["cipher"] == "TLS_AES_128_GCM_SHA256")
            yield port, child.pid
        finally:
            with drain.defer_interrupts():
                require(tls._stop_nginx(child))
                require(drain.join_groups(child, [child.pid]))
                drain.bounded_log(log, [])


@contextmanager
def _owner(source, root, env):
    log = root / "owner.log"
    # Uvicorn on the reference revision writes an access line per request.
    # The static fixture is unauthenticated. Only a bounded startup excerpt
    # is inspected and no process log leaves the private temporary directory.
    argv = [sys.executable, "-B", "-m", "app_engine"]
    with log.open("xb") as output, subprocess.Popen(
        argv, cwd=source, env=env, stdin=subprocess.DEVNULL, start_new_session=True,
        stdout=output, stderr=output,
    ) as owner:
        try:
            yield owner, log
        finally:
            with drain.defer_interrupts():
                drain.reap_owner(owner)
                require(drain.join_groups(owner, [owner.pid]))
                require(owner.returncode in (0, -15) and log.stat().st_size < 32 << 20)


@contextmanager
def serve(arm, clock, source, root, binary, nginx, certs, context, evidence, *, static_lab=False, file_worker=False):
    """The caller provides a new private fixture directory for every arm."""
    root.mkdir(mode=0o700)
    env = profile(root, binary, arm)
    if static_lab:
        require(arm in GO)
        env["APP_ENGINE_HTTP3_STATIC_LAB"] = "1"
    if file_worker:
        require(static_lab and arm in GO)
        env["APP_ENGINE_HTTP3_STATIC_WORKER"] = "1"
    seed_fixture(root, cells.SIZE)
    if arm in PROXY or arm in GO:
        for name in ("server.key", "server.pem"):
            shutil.copy(certs / name, root / name)
    evidence.update(arm=arm, source=source_revision(arm), released=False)
    with _owner(source, root, env) as (engine, log):
        ports = switch.wait_ready(engine, log, arm in GO)
        peers = clock.children(engine.pid)
        require(len(peers) == int(arm in GO))
        processes = {"engine": (engine.pid, Path(sys.executable))}
        if arm in GO:
            processes["edge"] = (peers[0], binary)
        if arm in H3_PROXY:
            import http3_delivery_caddy_mac as caddy
            front = caddy.proxy(arm, binary, root, ports[0], context)
        else:
            front = _nginx(nginx, root, ports[0], context) if arm in PROXY else nullcontext(None)
        with front as proxy:
            if proxy:
                ports.insert(0, proxy[0])
                processes["edge"] = (proxy[1], binary if arm in H3_PROXY else nginx)
            require(all(1024 <= p <= 65535 for p in ports) and len(set(ports)) == len(ports))
            before = clock.snapshot(processes)
            evidence["stack"] = list(processes)
            yield ports[0], processes
            after = clock.snapshot(processes)
            require(clock.children(engine.pid) == peers and engine.poll() is None)
            require(all(before[k]["start_ticks"] == after[k]["start_ticks"] for k in processes))
            if "edge" in processes:
                require(not clock.children(processes["edge"][0]))
    uses_udp = arm == "hidden_h3" or arm in H3_PROXY
    tcp, udp = drain.probe_listeners(ports, udp=uses_udp)
    require(tcp == ["refused"] * len(ports) and (not uses_udp or udp == "rebound"))
    evidence.update(released=True, tcp_released=len(ports), udp_rebound=udp == "rebound")
