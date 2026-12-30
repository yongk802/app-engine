"""The sub-one-percent replay cannot qualify the frozen release profile."""
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import run_http3_mixed_diagnostic
    return run_http3_mixed_diagnostic


def test_replay_order_and_independent_seeds(lab):
    orders = lab.schedule("mixed")
    assert orders[0] == (20261222, ["nginx_h2", "caddy_h3", "go_h3"])
    assert orders[1] == (20261224, ["go_h3", "caddy_h3", "nginx_h2"])
    assert lab.schedule("control") == [
        (20261222, ["nginx_h2", "caddy_h3", "caddy_h3", "nginx_h2"]),
        (20261224, ["caddy_h3", "nginx_h2", "nginx_h2", "caddy_h3"])]
    assert lab.schedule("probe") == orders[:1]
    with pytest.raises(ValueError):
        lab.schedule("qualify")


def shape(lab):
    counters = {k: {"bytes": 9999, "packets": 995, "drops": 5} for k in lab.DIRECTIONS}
    return {"event": "end", "stage": "finished", "status": "PASS", "protocol": "tcp", "port": 41001,
            "restored": True, "seed": 20261222, "profile": lab.profile(20261222),
            "counters": counters, "observed_loss_percent": {k: .5 for k in lab.DIRECTIONS}}


def test_only_verified_loss_and_release_are_credited(lab):
    for change in [{"protocol": "udp"}, {"seed": 20261223}, {"port": 41002},
                   {"status": "FAIL"}, {"restored": False}, {"counters": {}},
                   {"profile": {**lab.profile(20261222), "loss_percent_per_direction": 1}}]:
        with pytest.raises(ValueError):
            lab.verify_shape({**shape(lab), **change}, "nginx_h2", 41001, 20261222, True)
    row = shape(lab)
    assert lab.verify_shape(row, "nginx_h2", 41001, 20261222, True)
    row["counters"]["client_to_edge"].update(drops=10, packets=990)
    with pytest.raises(ValueError):
        lab.verify_shape(row, "nginx_h2", 41001, 20261222, True)
    row["observed_loss_percent"]["client_to_edge"] = 1
    assert not lab.verify_shape(row, "nginx_h2", 41001, 20261222, True)


def test_no_port_or_namespace_in_saved_evidence(lab):
    raw = shape(lab)
    assert lab.public_shape(raw) == {k: v for k, v in raw.items() if k != "port"}
    with pytest.raises(ValueError):
        lab.public_shape({**raw, "netns": 123, "cookie": "secret"})


def test_control_requires_actual_eight_epochs_and_distinct_processes(lab):
    row = {"probe": {"tls": "TLSv1.3", "alpn": "h3", "http_version": "HTTP/3", "verified": True, "status": 200},
           "status": "PASS"}
    lab.validate("caddy_h3", row, False)
    with pytest.raises((KeyError, ValueError)):
        lab.validate("caddy_h3", row, True)
    with pytest.raises(ValueError):
        lab.validate("nginx_h2", row, False)


def test_block_certificate_generated_once_and_only_in_private_staging(lab, tmp_path):
    data = lab.certificate(tmp_path)
    assert len(data["certificate_sha256"]) == len(data["ca_certificate_sha256"]) == 64
    assert (tmp_path / "id/server.key").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "id/ca.pem").is_file()
    with pytest.raises(FileExistsError):
        lab.certificate(tmp_path)


@pytest.mark.parametrize("arm", ["caddy_h3", "go_h3"])
def test_historical_epoch_bytes_pass_guest_and_host_filters(lab, arm):
    import gzip
    import json
    folder = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-23-http3-mixed-upload-retry/matched-retry"
    with gzip.open(folder / f"primary-{arm}-20261222-incremental.json.gz") as f:
        primary = json.load(f)["lab"]["workload"]["client_receipt"]["primary"]
    for i, row in enumerate(primary["epochs"]):
        checked = lab.sanitize(lab.sanitize(row))
        assert checked == row
        lab.client.validate_epoch(checked, i, "HTTP/3")


@pytest.mark.parametrize("bad", [True, False])
def test_shaper_exits_before_app_is_released_even_on_an_invalid_response(lab, tmp_path, monkeypatch, bad):
    from contextlib import contextmanager
    from types import SimpleNamespace

    steps = []
    ready = {"arm": "nginx_h2", "netns": 4211734567, "port": 41001, "event": "ready",
             "client": {"pycurl": "7.45.7", **lab.client.LIBRARIES}}
    app = [ready, {"event": "result", "workload": {"status": "PASS", "probe": {
        "status": 200, "tls": "TLSv1.3", "verified": True, "alpn": "h2", "http_version": "HTTP/3" if bad else "HTTP/2"}}},
        {"event": "end", "status": "PASS", "stage": "finished", "released": True}]
    final = shape(lab)
    initial = {key: final[key] for key in ("seed", "port", "profile", "protocol")}
    initial.update(event="ready", counters={k: dict(packets=0, drops=0, bytes=0) for k in lab.DIRECTIONS})
    shaping = [initial, final]

    @contextmanager
    def start(docker, work, name, args, jobs):
        data = app if name == "app" else shaping
        def check(network, user):
            assert network == ("none" if name == "app" else "container:" + "e" * 64)
            return "e" * 64
        yield SimpleNamespace(frames=SimpleNamespace(read=lambda *_: data.pop(0)),
                              write=steps.append, check=check, finish=lambda _: steps.append(name))
        jobs[name] = "absent"

    monkeypatch.setattr(lab.containers, "start", start)
    row = {}
    if bad:
        with pytest.raises(ValueError):
            lab.exchange((), tmp_path, "nginx_h2", 20261222, False, b"trial", row)
    else:
        lab.exchange((), tmp_path, "nginx_h2", 20261222, False, b"trial", row)
        assert row["status"] == "PASS"
    assert row["teardown"] == dict(app="absent", shape="absent")
    assert steps == [b"trial", b"go\n", b"finish\n", "shape", b"stop\n", "app"]
    assert "netns" not in str(row) and "port" not in row["after"]
