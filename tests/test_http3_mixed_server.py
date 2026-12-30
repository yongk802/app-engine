"""No guest processes, listeners, network configuration or real signals."""
import json
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import http3_mixed_server
    return http3_mixed_server


@pytest.fixture
def stage(tmp_path):
    source, root, identity = (tmp_path / part for part in ("engine", "root", "identity"))
    for path in (source, root, identity, source / "app_engine"):
        path.mkdir(mode=0o700)
    for file in (source / "engine.py", source / "app_engine/__main__.py", identity / "ca.pem",
                 identity / "server.pem", identity / "server.key", tmp_path / "edge"):
        file.write_bytes(b"synthetic")
    return source, root, tmp_path / "edge", identity


def test_only_loopback_controls_behind_one_foreground_process(lab, stage):
    _, root, _, identity = stage
    nginx = lab.control("nginx_h2", root, identity, 41001, 41002)
    assert nginx[0] == "nginx"
    text = (root / "nginx.conf").read_text()
    for line in ("daemon off;", "master_process off;", "listen 127.0.0.1:41001 ssl;", "http2 on;",
                 "ssl_protocols TLSv1.3;", "proxy_buffering off;", "server 127.0.0.1:41002;"):
        assert text.count(line) == 1
    assert str(identity / "server.key") in text and "synthetic" not in text
    caddy = lab.control("caddy_h3", root, identity, 41001, 41002)
    assert caddy[:2] == ["caddy", "run"]
    config = json.loads((root / "caddy.json").read_text())
    assert config["admin"] == {"disabled": True, "config": {"persist": False}}
    assert config["apps"]["http"]["grace_period"] == "2s"
    http = config["apps"]["http"]["servers"]["benchmark"]
    assert http["listen"] == ["127.0.0.1:41001"] and "h3" in http["protocols"]
    assert http["automatic_https"]["disable"] and not http["allow_0rtt"]
    assert http["routes"][0]["handle"][0]["upstreams"] == [{"dial": "127.0.0.1:41002"}]
    assert config["apps"]["tls"]["session_tickets"]["disabled"]


@pytest.mark.skipif(os.name != "posix", reason="Linux guest owner and mode")
def test_guards_no_other_devices_capabilities_or_preexisting_state(lab, stage, monkeypatch, tmp_path):
    devices, status = tmp_path / "devices", tmp_path / "status"
    devices.mkdir()
    (devices / "lo").touch()
    status.write_text("Name:\tpython\nCapEff:\t0000000000000000\n")
    monkeypatch.setattr(lab.sys, "platform", "linux")
    monkeypatch.setattr(lab, "UID", stage[1].stat().st_uid)
    monkeypatch.setattr(lab, "Path", {"/sys/class/net": devices, "/proc/self/status": status}.__getitem__)
    lab._guard("caddy_h3", *stage)
    (devices / "other").touch()
    with pytest.raises(RuntimeError):
        lab._guard("caddy_h3", *stage)
    (devices / "other").unlink()
    status.write_text("CapEff:\t0000000000001000\n")
    with pytest.raises(RuntimeError):
        lab._guard("nginx_h2", *stage)
    status.write_text("CapEff:\t0000000000000000\n")
    (stage[1] / "unrelated").write_bytes(b"other")
    with pytest.raises(RuntimeError):
        lab._guard("nginx_h2", *stage)


@pytest.mark.parametrize("arm", ["nginx_h2", "caddy_h3", "go_h3"])
def test_engine_isolation_and_go_opt_in_only(lab, stage, monkeypatch, arm):
    _, root, binary, identity = stage
    for key in ("APP_ENGINE_PUBLIC_ORIGIN", "APP_ENGINE_HTTP3_ADVERTISE", "APP_ENGINE_NATIVE_HTTP3",
                "APP_ENGINE_TRUST_PROXY", "APP_ENGINE_MCP_PROXY_SECRET", "PYTHONPATH", "SSLKEYLOGFILE"):
        monkeypatch.setenv(key, "host-secret")
    env = lab.environment(arm, root, binary, identity)
    assert "host-secret" not in repr(env)
    assert env["APP_ENGINE_HOST"] == "127.0.0.1" and env["APP_ENGINE_PORT"] == "0"
    assert env["APP_ENGINE_PROCESS_ISOLATION"] == "legacy"
    if arm == "go_h3":
        assert env["APP_ENGINE_TRANSPORT_PROFILE"] == "go-lab" and env["APP_ENGINE_NATIVE_HTTP3"] == "1"
        assert env["APP_ENGINE_HTTP3_EDGE_BINARY"] == str(binary)
        assert env["APP_ENGINE_HTTP3_KEY_FILE"] == str(identity / "server.key")
        assert env["APP_ENGINE_TRUST_PROXY"] == "0"
    else:
        assert env["APP_ENGINE_TRUST_PROXY"] == "1"
        assert "APP_ENGINE_NATIVE_HTTP3" not in env and "APP_ENGINE_TRANSPORT_PROFILE" not in env


def test_proc_listener_parser_rejects_public_owned_and_ignores_unrelated(lab):
    # Format of Linux /proc/net/tcp and /proc/net/udp through the inode column.
    def row(host, state, inode):
        return f"0: {host}:01BB 00000000:0000 {state} 00:00 00:00 00 65534 0 {inode}"

    records = [row("0100007F", "0A", 300), row("00000000", "0A", 302), row("0100007F", "06", 300)]
    assert lab.parse("tcp", records, {"300"}) == {("tcp", 443)}
    assert lab.parse("udp", [row("0100007F", "07", 300)], {"300"}) == {("udp", 443)}
    with pytest.raises(RuntimeError):
        lab.parse("tcp", records, {"302"})
    with pytest.raises(RuntimeError):
        lab.parse("tcp6", [row("0" * 32, "0A", 300)], {"300"})


@pytest.fixture
def guest(monkeypatch, lab):
    from contextlib import nullcontext

    if os.name != "posix":
        pytest.skip("POSIX guest lifecycle")
    events = []
    state = SimpleNamespace(events=events, go=False, edge_died=False, stall=False, wrong_child=False)

    class Process:
        def __init__(self, argv, **options):
            self.pid = 101 if argv[0] == lab.sys.executable else 102
            self.code = None
            self.argv = argv
            events.append(("launch", self.pid))
            assert options["start_new_session"] and options["stdin"] == subprocess.DEVNULL
            if self.pid == 101:
                assert argv[1:] == ["-B", "-m", "app_engine"]
                assert (options["cwd"] / "engine.py").is_file()
                state.go = options["env"].get("APP_ENGINE_NATIVE_HTTP3") == "1"
                line = ("App Engine Go lab ready at https://127.0.0.1:41001 (backhaul https://127.0.0.1:41002)"
                        if state.go else "Uvicorn running on http://127.0.0.1:41002")
                options["stdout"].write((line + "\n").encode())
                options["stdout"].flush()
            elif state.edge_died:
                self.code = 1

        def poll(self):
            return self.code

        def send_signal(self, sig):
            events.append(("signal", self.pid, sig))
            if not state.stall:
                self.code = 0

        def wait(self, timeout):
            events.append(("wait", self.pid))
            if self.code is None:
                raise subprocess.TimeoutExpired("private", timeout)
            return self.code

        def kill(self):
            events.append(("kill", self.pid))
            self.code = -9

    monkeypatch.setattr(lab, "_guard", lambda *_: None)
    monkeypatch.setattr(lab, "_custody", lambda *_: nullcontext())
    monkeypatch.setattr(lab, "_deferred", lambda: nullcontext())
    monkeypatch.setattr(lab, "_owned", lambda *_: not state.wrong_child)
    monkeypatch.setattr(lab, "_children", lambda pid: {102} if pid == 101 and state.go else set())
    def listeners(pid):
        if pid == 101:
            return {("tcp", 41002)}
        return {("tcp", 41001)} if state.arm == "nginx_h2" else {("tcp", 41001), ("udp", 41001)}

    monkeypatch.setattr(lab, "_listeners", listeners)
    monkeypatch.setattr(lab, "_port", lambda: 41001)
    monkeypatch.setattr(lab.subprocess, "Popen", Process)
    return state


@pytest.mark.parametrize("arm", ["nginx_h2", "caddy_h3", "go_h3"])
def test_same_fixture_reaps_only_direct_processes(lab, stage, guest, arm):
    guest.arm = arm
    with lab.serve(arm, *stage) as (port, pids):
        assert port == 41001 and pids == {"engine": 101, "edge": 102}
        apps = list(stage[1].glob("*/apps/transport-managed"))
        assert len(apps) == 1 and (apps[0] / "server.py").read_bytes() == lab.managed.FIXTURE.read_bytes()
    assert [e[1] for e in guest.events if e[0] == "wait"] == ([101] if arm == "go_h3" else [102, 101])
    if arm == "nginx_h2":
        assert ("signal", 102, signal.SIGQUIT) in guest.events
    assert not list(stage[1].iterdir())


@pytest.mark.parametrize("fault", ["client", "edge_died", "stall", "wrong_child"])
def test_early_exit_and_cleanup_escalation_are_never_success(lab, stage, guest, fault):
    guest.arm = "caddy_h3"
    setattr(guest, fault, True)
    with pytest.raises(RuntimeError):
        with lab.serve(guest.arm, *stage):
            if fault == "client":
                raise RuntimeError("synthetic client failure")
            assert fault == "stall"
    assert ("wait", 101) in guest.events
    if fault == "stall":
        assert ("kill", 101) in guest.events and ("kill", 102) in guest.events


@pytest.mark.skipif(os.name != "posix", reason="POSIX orphan reaping")
def test_orphan_reap_is_limited_to_confirmed_unreaped_fixture_children(lab, monkeypatch):
    signals = []
    monkeypatch.setattr(lab, "_children", lambda _: {301} if not signals else set())
    monkeypatch.setattr(lab, "_adopted", lambda *_: False)
    monkeypatch.setattr(lab.os, "waitpid", lambda *_: (0, 0))
    monkeypatch.setattr(lab.os, "kill", lambda *args: signals.append(args))
    with pytest.raises(RuntimeError):
        lab._retire(Path("fixture"), Path("binary"))
    assert not signals
    monkeypatch.setattr(lab, "_adopted", lambda *_: True)
    with pytest.raises(RuntimeError):
        lab._retire(Path("fixture"), Path("binary"))
    assert signals == [(301, signal.SIGTERM)]


@pytest.mark.skipif(os.name != "posix", reason="POSIX guest lifecycle")
@pytest.mark.parametrize("pid", [1, 7])
def test_interruption_retires_children_and_restores_guest_init_state(lab, monkeypatch, pid):
    handlers, calls = {}, []

    def install(sig, handler):
        old = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return old

    def libc(_):
        assert pid != 1

        def prctl(operation, value, *_):
            calls.append((operation, value if operation == 36 else 0))
            return 0

        return SimpleNamespace(prctl=prctl)

    monkeypatch.setattr(lab.os, "getpid", lambda: pid)
    monkeypatch.setattr(lab.signal, "getsignal", lambda s: handlers.get(s, signal.SIG_DFL))
    monkeypatch.setattr(lab.signal, "signal", install)
    monkeypatch.setattr(lab.ctypes, "CDLL", libc)
    monkeypatch.setattr(lab, "_children", lambda _: set())
    monkeypatch.setattr(lab, "_retire", lambda *_: calls.append("retired"))
    with pytest.raises(InterruptedError):
        with lab._custody(Path("root"), Path("binary")):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert calls == (["retired"] if pid == 1 else [(37, 0), (36, 1), "retired", (36, 0)])
    assert all(handler == signal.SIG_DFL for handler in handlers.values())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process inventory")
def test_guest_rejects_existing_children_before_any_subreaper_change(lab, monkeypatch):
    monkeypatch.setattr(lab, "_children", lambda _: {8})
    monkeypatch.setattr(lab.ctypes, "CDLL", lambda _: pytest.fail("cannot become a subreaper here"))
    with pytest.raises(RuntimeError):
        with lab._custody(Path("root"), Path("binary")):
            pytest.fail("unexpected custody")
