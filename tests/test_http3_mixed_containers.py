"""Constrain every Docker CLI operation to these two private disposable containers."""
from pathlib import Path

import os
import pytest


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_mixed_containers
    return http3_mixed_containers


def test_workload_never_inherits_shaper_privileges(host):
    for mode in ["probe", "mixed"]:
        args = host.application("go_h3", mode, b"abc")
        assert "--network=none" in args and "--user=65534:65534" in args and "--init" in args
        assert not any("cap-add" in value for value in args)
        assert args[-2:] == ["go_h3", mode]
        assert host.IMAGE in args
    for arm, mode in (("go_h3", "unknown"), ("unknown", "probe")):
        with pytest.raises(ValueError):
            host.application(arm, mode, b"abc")


def test_only_the_disposable_root_shaper_can_join_a_verified_namespace(host):
    row = {"event": "ready", "netns": 4158123456, "port": 41888, "arm": "go_h3"}
    app = "f" * 64
    shape = host.shaper(row, app, 20261222)
    assert "--cap-add=NET_ADMIN" in shape and "--network=container:" + app in shape
    assert "--user=0:0" in shape and "--init" not in shape
    assert shape[-3:] == ["udp", "41888", "20261222"]
    assert "APP_ENGINE_MIXED_NETNS=4158123456" in shape
    assert host.shaper({**row, "arm": "nginx_h2"}, app, 20261224)[-3] == "tcp"
    for change in [dict(port=443), dict(port=True), dict(arm="public"), dict(netns=4026531993)]:
        with pytest.raises(ValueError):
            host.shaper({**row, **change}, app, 20261222)
    for bad_id, bad_seed in [("my-app", 20261222), (app, 20261223), (app, "20261224")]:
        with pytest.raises(ValueError):
            host.shaper(row, bad_id, bad_seed)


def test_common_options_are_sealed(host, tmp_path):
    args = host.common(tmp_path / "cid", "app-engine-test=1")
    for flag in ("--cap-drop=ALL", "--read-only", "--pull=never", "--rm", "--log-driver=none",
                 "--security-opt=no-new-privileges"):
        assert flag in args
    assert not any(x.startswith(("--privileged", "--publish", "--volume", "--mount", "--pid", "--net"))
                   for x in args if not x.startswith("--pids-limit="))


def test_receive_rejects_duplicate_trailing_or_unbounded_frames(host):
    for data in (b'{"x":1,"x":2}\n', b'{"x":1e999}\n', b'{}\n', b'{"x":2}', b'{"x":1, "invalid":false}\n'):
        read, write = os.pipe()
        with os.fdopen(read, "rb", buffering=0) as source:
            os.write(write, data)
            os.close(write)
            receiver = host.Frames(source, 2)
            with pytest.raises(ValueError):
                receiver.read(18, "ready")


def test_frame_boundaries_and_fractional_measurements_are_preserved(host):
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as source:
        os.write(write, b'{"event":"ready","x":0.5}\n{"event":"end"}\n')
        os.close(write)
        reader = host.Frames(source, 3)
        assert reader.read(128, "ready")["x"] == .5
        with pytest.raises(ValueError):
            reader.finish()
        assert reader.read(128, "end") == {"event": "end"}
        reader.finish()


def test_container_cleanup_requires_exact_id_and_label(host, monkeypatch, tmp_path):
    cid = tmp_path / "cid"
    cid.write_text("1" * 64)
    called = []

    def run(*args, **kw):
        called.append(args)
        return "2" * 64

    monkeypatch.setattr(host.stage, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    with pytest.raises(ValueError):
        host.removed(("docker",), cid, "app-engine-test=1")
    assert called and all("rm" not in args and "app-engine-test=1" in args[-1] for args in called)
