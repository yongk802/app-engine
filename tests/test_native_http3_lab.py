"""Check the isolated candidate trial's listener policies."""
import importlib
from pathlib import Path

import pytest


def test_candidate_listeners_describe_how_they_reach_the_engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    lab = importlib.import_module("benchmark_http3_proxy")
    with pytest.raises(ValueError, match="real loopback"):
        lab.candidate_spec("python_h3", "192.0.2.2", None)
    python = lab.candidate_spec("python_h3", "127.0.0.1", None)
    assert python.ready_protocol == "3"
    assert python.upstream is None
    assert python.command[-1] == "127.0.0.1:22443"
    for arm in ("go_h3", "rust_h3"):
        candidate = lab.candidate_spec(arm, "192.0.2.2", 18700)
        assert candidate.upstream == "127.0.0.1:18700"
        assert candidate.ready_protocol == "3"
    direct = lab.candidate_spec("uvicorn_h1", "127.0.0.1", None)
    assert direct.upstream is None
    assert direct.ready_protocol == "1.1"


def test_openssl_probe_discards_quic_stream_bytes_and_requires_success(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    lab = importlib.import_module("benchmark_http3_proxy")
    outcomes = iter((0, 1))

    def s_client(argv, **kwargs):
        assert argv[:3] == ["openssl", "s_client", "-quic"]
        assert kwargs["stdout"] == lab.subprocess.DEVNULL
        assert kwargs["stderr"] == lab.subprocess.PIPE
        return lab.subprocess.CompletedProcess(
            argv, next(outcomes), None,
            "Protocol version: TLSv1.3\n"
            "Verification: OK\n"
            "Negotiated TLSv1.3 group: X25519MLKEM768\n",
        )

    monkeypatch.setattr(lab.subprocess, "run", s_client)
    assert lab.openssl_h3_probe("127.0.0.1", 22443)["verified"]
    assert not lab.openssl_h3_probe("127.0.0.1", 22443)["verified"]
