"""Only allowlisted metadata crosses the disposable mixed lab boundary."""
from pathlib import Path

import pytest


@pytest.fixture
def guest(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_mixed_guest
    return http3_mixed_guest


def test_never_export_credentials_even_in_error_messages(guest):
    payload = {"session_index": 0, "error": "Bearer synthetic-test", "conclusion": True}
    assert guest.sanitize(payload)["error"] == "fixture_error"
    assert guest.sanitize({"sha256": "0" * 64, "error": None, "launch_state": "stopped"})
    for data in [{"session_id": 1}, {"launch_id": "1"}, {"body": "2"}, {"peer": "synthetic-test"},
                 {"auth": [1]}, {"cookie": {}}, {"exe": "/tmp/private"}, {"value": float("nan")}]:
        with pytest.raises(ValueError):
            guest.sanitize(data)


def test_unshaped_ready_is_separate_from_a_timed_response(guest, tmp_path, monkeypatch):
    from contextlib import contextmanager

    steps = []

    @contextmanager
    def serve(arm, source, root, edge, identity):
        steps.append("opened")
        try:
            yield 41002, {"engine": 2, "edge": 3}
        finally:
            steps.append("closed")

    monkeypatch.setattr(guest, "guard", lambda: 4422012345)
    monkeypatch.setattr(guest.server, "serve", serve)
    monkeypatch.setattr(guest.client, "runtime", lambda: {"pycurl": "7.45.7"})
    monkeypatch.setattr(guest, "emit", lambda frame: steps.append(frame["event"]))
    monkeypatch.setattr(guest, "wait", lambda msg: steps.append(msg))

    def probe(proto, port, ca):
        assert proto == "h3" and port == 41002 and ca.name == "ca.pem"
        steps.append("probe")
        return {"status": 200, "alpn": proto}

    async def timed(*args, **kwargs):
        steps.append("batch")
        return {"status": "PASS", "stage": "finished"}

    monkeypatch.setattr(guest.client, "probe", probe)
    monkeypatch.setattr(guest.client, "measure", timed)
    for full in (False, True):
        root = tmp_path / str(full)
        root.mkdir()
        steps.clear()
        row = guest.trial(root, "go_h3", full)
        assert steps == ["opened", "ready", "go", "batch" if full else "probe", "result", "stop", "closed"]
        assert row["released"] and row["status"] == "PASS"


def test_guest_failure_closes_fixture_and_omits_private_error(guest, tmp_path, monkeypatch):
    from contextlib import contextmanager
    closed = []

    @contextmanager
    def serve(*args):
        try:
            yield 41002, {"engine": 2, "edge": 3}
        finally:
            closed.append(True)

    monkeypatch.setattr(guest, "guard", lambda: 4123409876)
    monkeypatch.setattr(guest.server, "serve", serve)
    monkeypatch.setattr(guest.client, "runtime", lambda: {})
    monkeypatch.setattr(guest, "emit", lambda d: None)
    monkeypatch.setattr(guest, "wait", lambda m: None)

    def fail(*_):
        raise RuntimeError("synthetic-private")

    monkeypatch.setattr(guest.client, "probe", fail)
    row = guest.trial(tmp_path, "nginx_h2", False)
    assert row["status"] != "PASS" and "synthetic-private" not in repr(row)
    assert closed == [True]
