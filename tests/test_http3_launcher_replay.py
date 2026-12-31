"""The optional networkless launcher experiment never touches a real browser in unit tests."""
import json
from pathlib import Path

import pytest

HYBRID = "X25519MLKEM768"


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_launcher_replay
    return http3_launcher_replay


def response(http="h3", advertise=True):
    return {
        "protocol": http, "status": 200, "url": "https://sample.test/?canary",
        "securityDetails": {"protocol": "QUIC" if http == "h3" else "TLS 1.3", "keyExchangeGroup": HYBRID,
                            "subjectName": "canary"},
        "headers": {"set-cookie": "canary", **({"Alt-Svc": 'h3=":443"; ma=60'} if advertise else {})},
    }


@pytest.mark.parametrize("mode", ["conventional", "advertised", "tcp_only"])
def test_check_document_and_catalog_independently_and_omit_private_details(probe, mode):
    h3 = mode == "advertised"
    http = "h3" if h3 else "h2"
    output = probe.wire(response(http, h3), mode)
    assert output == {"protocol": http, "tls": "QUIC" if h3 else "TLS 1.3", "group": HYBRID,
                      "status": 200, "advertised": h3}
    assert "canary" not in json.dumps(output)
    assert probe.matched([output, output], mode)
    if h3:
        first = probe.wire(response("h2"), mode)
        assert not probe.matched([first, output], mode)
        assert not probe.matched([output, first], mode)


@pytest.mark.parametrize("change", [
    {"status": 403}, {"protocol": "http/1.1"}, {"securityDetails": {"protocol": "TLS 1.2"}},
    {"securityDetails": {"protocol": "TLS 1.3", "keyExchangeGroup": HYBRID}},
    {"securityDetails": {"protocol": "QUIC", "keyExchangeGroup": "X25519"}},
    {"headers": {"alt-svc": 'h3=":443"; ma=61'}}, {"headers": {}}, {"fromDiskCache": True},
    {"fromServiceWorker": True}, {"fromPrefetchCache": True},
])
def test_wrong_tls_advertisement_or_unverified_http_cannot_count(probe, change):
    with pytest.raises(ValueError):
        probe.wire({**response(), **change}, "advertised")


def test_cached_h3_or_fresh_advertisement_invalidates_fallback(probe):
    for row in (response("h3", False), response("h2", True)):
        with pytest.raises(ValueError):
            probe.wire(row, "tcp_only")


@pytest.mark.parametrize("rev", ["e9502dd", "24c4f0b"])
def test_browser_protocol_and_group_labels_match_the_staged_identity_probe(probe, rev):
    root = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
    lanes = json.loads((root / f"public-browser-{rev}.json").read_text())["lanes"]
    for label, mode in [("conventional", "conventional"), ("hybrid-required", "advertised")]:
        for point in lanes[label]["chromium"]["path"]:
            row = response(point["http"], advertise=mode == "advertised")
            row["securityDetails"].update(protocol=point["tls"], keyExchangeGroup=point["group"])
            assert probe.wire(row, mode)["tls"] == point["tls"]


def test_roles_are_distinct_and_only_the_expected_origin_may_be_listed(probe):
    origin = "lab.example"

    def app(name):
        return {"id": name, "url": f"https://{name}.{origin}/apps/{name}/#atrium_state_token=canary"}

    rows = list(map(app, ("browser-notes", "owner-only")))
    assert probe.catalog(rows, "owner", origin) == ["browser-notes", "owner-only"]
    assert probe.catalog(rows[:1], "player", origin) == ["browser-notes"]
    for invalid in [rows, [], rows[:1] * 2, [{"id": "browser-notes", "url": "https://lab.example/"}],
                    [{"id": "browser-notes", "url": rows[0]["url"].replace(".example/", ".example.test/")}]]:
        with pytest.raises(ValueError):
            probe.catalog(invalid, "player", origin)


def test_launch_is_unavailable_outside_the_isolated_container(probe, monkeypatch):
    monkeypatch.setattr(probe.socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(ValueError):
        probe.check_guest("lab.example")


def test_clean_up_only_the_owned_process_and_suppress_subprocess_logs(probe, monkeypatch):
    events = []

    class Child:
        def __init__(self, command, env, stdout, stderr):
            assert command == ["fixture"] and env is None
            assert stdout == stderr == probe.subprocess.DEVNULL

        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout):
            events.append(("wait", timeout))
            return -15

    monkeypatch.setattr(probe.subprocess, "Popen", Child)
    with pytest.raises(RuntimeError, match="interrupted"):
        with probe.server(["fixture"]):
            raise RuntimeError("interrupted")
    assert events == ["terminate", ("wait", 10)]


def test_failed_preflight_emits_only_bounded_receipt(probe, monkeypatch, capsys):
    monkeypatch.setattr(probe.sys, "argv", ["probe", "canary.example"])

    def reject(_):
        raise ValueError("do not copy canary.example or this text")

    monkeypatch.setattr(probe, "check_guest", reject)
    assert probe.main() == 1
    result = capsys.readouterr()
    assert not result.err and "canary" not in result.out
    row = json.loads(result.out)
    assert row["private_captures"] == {}
    info = row["observations"]
    assert info["release"] == info["status"] == "BLOCKED"
    assert info["go_default"] is False and info["checks"] == []
    assert info["error_type"] == "ValueError" and info["stage"] == "inputs"
