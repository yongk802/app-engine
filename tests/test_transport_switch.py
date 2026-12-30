"""Offline packaging, client and clock checks. Never launch the rehearsal here."""
import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def switch(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_transport_switch

    return verify_transport_switch


@pytest.fixture
def staged(switch, tmp_path):
    source = tmp_path / "package"
    files = {}
    for name in (*switch.FILES, "scripts/verify_transport_switch.py", "app_engine/__main__.py",
                 "knowledge/tutors.json"):
        path = source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"verified")
        files[name] = hashlib.sha256(b"verified").hexdigest()
    (source / ".venv").mkdir()
    (source / ".venv/ignored").write_bytes(b"independent environment")
    manifest = {"schema": "app-engine.switch-inputs.v1", "source": "a" * 40, "files": files}
    options = SimpleNamespace(source=source, edge=tmp_path / "edge", curl=tmp_path / "curl",
                              manifest=tmp_path / "manifest")
    for name in ("edge", "curl"):
        path = getattr(options, name)
        path.write_bytes(name.encode())
        path.chmod(0o700)
        manifest[name + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    options.manifest.write_text(json.dumps(manifest))
    return options


@pytest.mark.parametrize("change", ["edge", "curl", "changed", "extra", "missing", "alias", "duplicate",
                                    "root_module", "root_folder", "venv_file",
                                    pytest.param("symlink", marks=pytest.mark.skipif(
                                        os.name == "nt", reason="Windows symlink privileges vary"))])
def test_exact_offline_archive_and_artifact_binding(switch, staged, change):
    info = switch.verify_manifest(staged)
    assert info["source"] == "a" * 40 and info["manifest_sha256"] == hashlib.sha256(staged.manifest.read_bytes()).hexdigest()
    assert "files" not in info and str(staged.source) not in json.dumps(info)
    path = staged.source / "app_engine/__main__.py"
    if change in ("edge", "curl"):
        getattr(staged, change).write_bytes(b"different")
    elif change == "changed":
        path.write_bytes(b"different")
    elif change == "extra":
        (path.parent / "extra.py").write_bytes(b"")
    elif change == "root_module":
        (staged.source / "httpx.py").write_bytes(b"")
    elif change == "root_folder":
        (staged.source / "app_engine_extra").mkdir()
    elif change == "venv_file":
        (staged.source / ".venv/ignored").unlink()
        (staged.source / ".venv").rmdir()
        switch.verify_manifest(staged)
        (staged.source / ".venv").touch()
    elif change == "missing":
        path.unlink()
    elif change == "symlink":
        path.unlink()
        path.symlink_to(staged.source / "engine.py")
    elif change == "alias":
        data = json.loads(staged.manifest.read_bytes())
        data["files"]["scripts/../engine.py"] = data["files"]["engine.py"]
        staged.manifest.write_text(json.dumps(data))
    else:
        staged.manifest.write_text('{"source":"bad",' + staged.manifest.read_text()[1:])
    with pytest.raises(switch.CheckFailed):
        switch.verify_manifest(staged)


def test_conventional_and_go_flags_are_independent_and_ambient_settings_excluded(switch, staged, monkeypatch):
    monkeypatch.setenv("APP_ENGINE_NATIVE_HTTP3", "1")
    monkeypatch.setenv("APP_ENGINE_HTTP3_ADVERTISE", "1")
    monkeypatch.setenv("APP_ENGINE_TRANSPORT_PROFILE", "go-lab")
    monkeypatch.setenv("APP_ENGINE_TRUST_PROXY", "1")
    for mode in switch.MODES:
        env = switch.environment(staged.source, staged.edge, mode)
        assert env["APP_ENGINE_HOST"] == "127.0.0.1"
        assert env.get("APP_ENGINE_TRUST_PROXY") == ("1" if mode == "rollback" else None)
        if mode in ("default", "rollback"):
            assert not any("HTTP3" in k or k == "APP_ENGINE_TRANSPORT_PROFILE" for k in env)
        else:
            assert env["APP_ENGINE_HTTP3_TLS_PROFILE"] == "hybrid-required"
            assert env.get("APP_ENGINE_NATIVE_HTTP3", "0") == str(int(mode != "tcp_only"))
            assert env.get("APP_ENGINE_HTTP3_ADVERTISE", "0") == str(int(mode == "advertised"))


def test_browser_listing_requires_real_scheme_authority_path_and_capability(switch):
    import benchmark_managed_transport as managed

    def listing(name):
        return {"id": name, "url": f"https://{name}.localhost:4567/apps/{name}/#atrium_state_token=synthetic"}

    legacy, app = listing("legacy"), listing(managed.APP)
    assert switch.app_token([legacy, app], "https", 4567) == "synthetic"
    for original in (legacy, app):
        for fragment, substitute in (("https:", "http:"), (":4567", ":4545"), (".localhost", ".other"),
                                     ("/apps/", "/app/"), ("synthetic", ""), ("synthetic", "a&atrium_state_token=b")):
            rows = [row if row != original else {**row, "url": row["url"].replace(fragment, substitute)}
                    for row in (legacy, app)]
            with pytest.raises(switch.CheckFailed):
                switch.app_token(rows, "https", 4567)


def test_managed_health_requires_single_server_fields(switch):
    import httpx

    date = ("Date", "Wed, 01 Jan 2025 00:00:00 GMT")
    server = ("Server", "host")
    for headers in ([date], [date, server]):
        switch.check_host_headers(httpx.Headers(headers))
    for headers in ([], [date, server, ("SERVER", "child")], [date, ("date", date[1])]):
        with pytest.raises(switch.CheckFailed):
            switch.check_host_headers(httpx.Headers(headers))


@pytest.mark.skipif(os.name == "nt", reason="POSIX child lifetime witness")
@pytest.mark.parametrize("record", [b"", b"66"])
def test_last_child_observation_must_be_on_time(switch, tmp_path, monkeypatch, record):
    def gone(pid):
        assert pid == 66
        raise ProcessLookupError

    monkeypatch.setattr(switch.os, "getpgid", gone)
    monkeypatch.setattr(switch, "time", SimpleNamespace(monotonic_ns=lambda: 5))
    cell = {}
    with (tmp_path / "child.live").open("x+b") as gate:
        gate.write(record)
        gate.flush()
        watch = switch.ChildWitness(gate, SimpleNamespace(pid=55), cell)
        with pytest.raises(switch.CheckFailed):
            watch.join(4)
        assert not cell
        watch.join(5)
        assert cell == ({"managed_child_released": True} if record else {})


@pytest.mark.skipif(os.name == "nt", reason="POSIX child lifetime witness")
def test_child_witness_needs_matching_locked_leader_then_disappearance(switch, tmp_path, monkeypatch):
    import fcntl

    owner = SimpleNamespace(pid=55, poll=lambda: 0)
    cell = {}
    with (tmp_path / "child.live").open("x+b") as gate:
        watch = switch.ChildWitness(gate, owner, cell)
        monkeypatch.setattr(switch.os, "getpgid", lambda pid: pid)
        with (tmp_path / "child.live").open("r+b") as child:
            fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
            child.write(b"66")
            child.flush()
            with pytest.raises(switch.CheckFailed):
                watch.active(67)
            monkeypatch.setattr(switch.os, "getpgid", lambda pid: 55)
            with pytest.raises(switch.CheckFailed):
                watch.active(66)
            monkeypatch.setattr(switch.os, "getpgid", lambda pid: pid)
            watch.active(66)
            with pytest.raises(switch.CheckFailed):
                watch.join(0)
        # Closing the lock alone does not establish process exit.
        with pytest.raises(switch.CheckFailed):
            watch.join(0)

        def gone(pid):
            assert pid == 66
            raise ProcessLookupError

        monkeypatch.setattr(switch.os, "getpgid", gone)
        watch.retire()
        assert cell["managed_child_released"] is True
        assert "66" not in json.dumps(cell)


@pytest.mark.skipif(os.name == "nt", reason="POSIX child lifetime witness")
def test_failure_before_health_checks_lingering_child_and_preserves_ledger(switch, tmp_path, monkeypatch):
    import verify_transport_drain as drain

    owner = SimpleNamespace(pid=55, poll=lambda: 0)
    cell = {}
    ledger = tmp_path / "state/runtime/processes" / ("a" * 32 + ".json")
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"engine": {"pid": 55}, "groups": {"66": "synthetic"}}))
    hold = tmp_path / "preserved"
    hold.mkdir()
    monkeypatch.setattr(switch.tempfile, "mkdtemp", lambda **kw: str(hold))
    monkeypatch.setattr(switch, "owned", lambda *_: nullcontext(owner))
    monkeypatch.setattr(drain, "defer_interrupts", nullcontext)
    seen = []
    monkeypatch.setattr(switch.os, "getpgid", lambda pid: seen.append(pid) or pid)
    ticks = iter((0, 15 * switch.SECOND))
    monkeypatch.setattr(switch, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks)))
    with pytest.raises(switch.CheckFailed):
        with switch.watched_engine(tmp_path, {}, None, [], cell):
            (tmp_path / "child.live").write_bytes(b"66")
            raise KeyboardInterrupt
    assert seen == [66] and cell["managed_child_released"] is False
    assert cell["ledger_preserved"] is True and (hold / ledger.name).read_bytes() == ledger.read_bytes()
    assert "synthetic" not in json.dumps(cell)


@pytest.mark.skipif(os.name == "nt", reason="POSIX child lifetime witness")
def test_failed_ledger_check_cannot_skip_child_join(switch, tmp_path, monkeypatch):
    import verify_transport_drain as drain

    cell = {}
    owner = SimpleNamespace(pid=55, poll=lambda: 0)
    with (tmp_path / "child.live").open("x+b") as gate:
        watch = switch.ChildWitness(gate, owner, cell)
        joined = []
        monkeypatch.setattr(watch, "join", joined.append)

        def invalid(*args):
            raise ValueError

        monkeypatch.setattr(drain.diagnostics, "owned_ledger", invalid)
        with pytest.raises(ValueError):
            watch.retire()
        assert len(joined) == 1


def test_launcher_origin_checks_include_both_negatives_and_forward_verified_app_origin(switch):
    import benchmark_managed_transport as managed

    launcher = "https://127.0.0.1:4567"
    host = f"{managed.APP}.localhost:4567"
    calls = []
    listing = [{"id": name, "url": f"https://{name}.localhost:4567/apps/{name}/#atrium_state_token=synthetic"}
               for name in ("legacy", managed.APP)]

    async def get(path, headers):
        assert path == "/api/apps"
        calls.append(headers["Origin"])
        return SimpleNamespace(status_code=200 if calls[-1] == launcher else 403, http_version="HTTP/1.1",
                               json=lambda: listing)

    suite = managed.ManagedBenchmark(SimpleNamespace(get=get), 4567, None)
    # Synchronous mocks complete in one turn, without opening an event loop.
    with pytest.raises(StopIteration) as finished:
        switch.browser_headers(suite, "https", 4567).send(None)
    assert calls == ["http://127.0.0.1:4567", "https://127.0.0.1:4566", launcher]
    assert suite.app_headers["Origin"] == f"https://{host}" and "X-App-State-Token" not in suite.app_headers
    assert finished.value.value == {**suite.app_headers, "X-App-State-Token": "synthetic"}


def test_cache_has_exact_origin_and_expires_within_lab_cap(switch, tmp_path):
    cache = tmp_path / "alternatives"
    entry = 'h2 127.0.0.1 12345 h3 127.0.0.1 12345 "20300101 00:00:30" 0 0\n'
    cache.write_text("# Client-owned cache\n" + entry)
    switch.check_cache(cache, 12345, True, now=1893456000)
    for text in ("", entry + entry, entry.replace("12345", "12346"), entry.replace("h2 ", "h3 "),
                 entry.replace("127.0.0.1", "example.invalid"), entry.replace("00:00:30", "00:01:01"),
                 entry.replace("00:00:30", "00:00:00")):
        cache.write_text(text)
        with pytest.raises(switch.CheckFailed):
            switch.check_cache(cache, 12345, True, now=1893456000)
    cache.write_text("# cleared\n")
    switch.check_cache(cache, 12345, False)
    cache.write_text(entry)
    with pytest.raises(switch.CheckFailed):
        switch.check_cache(cache, 12345, False)


def test_curl_requires_one_verified_response_and_exact_advertisement(switch):
    sample = (b'HTTP/2 200 \r\nAlt-Svc: h3=":12345"; ma=60\r\n\r\n'
              b'{"name":"app-engine","version":"1"}\n2 200 0')
    assert switch.check_response(sample, "2", "h3", 12345)["http"] == "2"
    for source, target in ((b"ma=60", b"ma=61"), (b":12345", b":12346"), (b"2 200 0", b"3 200 0"),
                           (b"2 200 0", b"2 200 60"), (b"app-engine", b"different"),
                           (b"Alt-Svc:", b"Alt-Svc: clear\r\nAlt-Svc:"), (b"HTTP/2", b"HTTP/3")):
        with pytest.raises(switch.CheckFailed):
            switch.check_response(sample.replace(source, target), "2", "h3", 12345)
    with pytest.raises(switch.CheckFailed):
        switch.check_response(sample, "2", "none", 12345)


def test_recovery_and_release_need_real_ordered_observations(switch):
    timeline = {step: n * 10 for n, step in enumerate(switch.STEPS, 1)}
    result = switch.check_times(timeline)
    assert result["rollback_ns"] == timeline["authorized"] - timeline["trigger"]
    for key, seconds in (("authorized", 120), ("released", 10), ("removed", 10)):
        delayed = {k: v + (int(v >= timeline[key]) * seconds * 10**9) for k, v in timeline.items()}
        with pytest.raises(switch.CheckFailed):
            switch.check_times(delayed)
    for change in ({"trigger": 0}, {"cached": timeline["fresh"]}, {"tcp_ready": timeline["trigger"]},
                   {"authorized": True}):
        with pytest.raises(switch.CheckFailed):
            switch.check_times(timeline | change)


def test_bad_preflight_never_runs_or_echoes_diagnostics(switch, monkeypatch):
    def fail(*_):
        raise ValueError("Bearer synthetic-secret /private/staging")

    monkeypatch.setattr(switch, "preflight", fail)
    result = switch.measure(None)
    assert result["status"] == result["release"] == "BLOCKED" and result["go_default"] is False
    assert all(item["status"] == "NOT TESTED" for item in result["modes"].values())
    assert "synthetic-secret" not in json.dumps(result) and "/private/" not in json.dumps(result)


def test_cached_client_never_forces_tcp_and_must_clear_the_alternative(switch, tmp_path, monkeypatch):
    seen = []

    def run(args, **kwargs):
        seen.append((args, kwargs))
        return SimpleNamespace(stdout=b'HTTP/2 200 \r\nAlt-Svc: clear\r\n\r\n{"name":"app-engine"}\n2 200 0',
                               returncode=0)

    monkeypatch.setattr(switch.subprocess, "run", run)
    options = SimpleNamespace(curl="pinned")
    result = switch.probe(options, tmp_path, 3456, "2", "clear", tmp_path / "cache", automatic=True)
    args, kwargs = seen[0]
    assert result["advertisement"] == "clear" and args[0] == "pinned"
    assert not {"--http2", "--http3", "--http3-only", "--http1.1", "--insecure"} & set(args)
    assert "--alt-svc" in args and args[-1] == "https://127.0.0.1:3456/api/engine"
    assert set(kwargs["env"]) == {"HOME", "PATH"}


def test_exit_audit_rejects_leaks_fallback_and_missing_drain(switch):
    pressure = {"connections": {"active": 0, "refused": 0}, "exchanges": {"active": 0, "refused": 0}}
    resources = {**pressure, "response_buffers_idle": 1, "response_buffers_allocated": 1}
    diag = {"reports": {"active": 0, "failures": 0, "reaped": 0, "limited": 0},
            "cleanup": {"recovery_attempts": 0, "incomplete_launches": 0}}
    edge = {"pressure": pressure, "protocols": {"http/1.1": 1, "h2": 1, "h3": 2, "unknown": 0},
            "completed": 4, "outcomes": {"ok": 4}}
    switch.check_exit("advertised", diag, edge, [resources])
    switch.check_exit("default", diag, None, [])
    for mode, signals, go, stats in (
        ("advertised", diag, edge, []),
        ("advertised", diag, edge, [resources | {"response_buffers_idle": 0}]),
        ("advertised", diag, edge | {"completed": 5}, [resources]),
        ("advertised", diag, edge | {"protocols": {"h2": 4}}, [resources]),
        ("tcp_only", diag, edge, [resources]),
        ("default", diag, edge, [resources]),
        ("rollback", diag | {"reports": diag["reports"] | {"active": 1}}, None, []),
        ("rollback", diag | {"cleanup": diag["cleanup"] | {"incomplete_launches": 1}}, None, []),
    ):
        with pytest.raises(switch.CheckFailed):
            switch.check_exit(mode, signals, go, stats)


def test_interrupted_rehearsal_preserves_prior_modes_and_omits_error_text(switch, monkeypatch):
    def fake(_options, report):
        report["modes"]["default"]["status"] = "PASS"
        report["stage"] = "occupied"
        raise KeyboardInterrupt("Bearer synthetic-secret /private/staging")

    monkeypatch.setattr(switch, "preflight", lambda *_: {})
    monkeypatch.setattr(switch, "exercise", fake)
    receipt = switch.measure(None)
    assert receipt["status"] == "FAIL" and receipt["reason"] == "interrupted"
    assert [cell["status"] for cell in receipt["modes"].values()] == ["PASS", "FAIL"] + ["NOT TESTED"] * 4
    assert "synthetic-secret" not in json.dumps(receipt)


def test_mocked_sequence_reuses_the_origin_and_waits_for_verified_release(switch, monkeypatch, tmp_path):
    from contextlib import contextmanager
    import itertools
    import verify_transport_drain as drain

    clock = itertools.count(1000, 1000)
    monkeypatch.setattr(switch, "time", SimpleNamespace(monotonic_ns=lambda: next(clock)))
    monkeypatch.setattr(switch, "preflight", lambda *_: {})
    monkeypatch.setattr(switch, "seed", lambda *_: "disposable")
    monkeypatch.setattr(switch, "environment", lambda *_: {})
    mock = SimpleNamespace(pid=3, poll=lambda: None, wait=lambda **_: 1)
    watch = SimpleNamespace(join=lambda *_: None)
    def watched(root, env, log, hidden, cell):
        if log.stem in ("default", "advertised", "rollback"):
            cell["managed_child_released"] = True
        return nullcontext((mock, watch))

    monkeypatch.setattr(switch, "watched_engine", watched)
    monkeypatch.setattr(switch, "wait_ready", lambda engine, log, go: [4444, 5555] if go else [6666])
    monkeypatch.setattr(switch, "udp_reservation",
                        lambda *_: nullcontext(SimpleNamespace(getsockname=lambda: (switch.LOCAL, 7777))))
    monkeypatch.setattr(switch, "go_clients", lambda *_: None)
    monkeypatch.setattr(switch, "asyncio", SimpleNamespace(run=lambda value: value, wait_for=lambda value, **kw: value))
    monkeypatch.setattr(drain, "await_exits", lambda *_: 90)
    stopped = []
    monkeypatch.setattr(switch, "released", lambda root, mode, *_: stopped.append(mode))

    @contextmanager
    def restore(options, root, backend, origin, tls, hidden, cell, mark):
        assert origin == 4444 and backend == 6666 and stopped[-1] == "advertised"
        for step in ("tcp_ready", "cached", "cleared", "fresh"):
            mark(step)
        yield

    def apps(root, port, tls, mode, options, engine, key, hidden, stream, witness):
        assert witness == watch
        assert (key is None) == (mode == "default")
        assert port == (6666 if mode == "default" else 4444)
        stream.update(events=24, bytes=100, sent_ns=1, later_events_ns=list(range(2, 25)), client_eof_ns=50,
                      emitted_when_probed=1)
        return "grant", 8, next(clock)

    monkeypatch.setattr(switch, "restored", restore)
    monkeypatch.setattr(switch, "applications", apps)
    receipt = switch.measure(SimpleNamespace(edge=tmp_path / "binary"))
    assert receipt["status"] == "PASS" and tuple(stopped) == switch.MODES
    assert receipt["timeline_ns"]["authorized"] - receipt["timeline_ns"]["trigger"] == receipt["rollback_ns"]
    assert receipt["release"] == "BLOCKED" and receipt["go_default"] is False
    assert str(tmp_path) not in json.dumps(receipt)
