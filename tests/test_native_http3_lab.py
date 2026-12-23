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
