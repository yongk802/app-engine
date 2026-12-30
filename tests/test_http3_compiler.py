"""The serving path, alternate client and all current lab builders must agree."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "scripts"
IMAGE = "golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa"


@pytest.mark.parametrize("name", ["http3-edge", "http3-candidates/go", "http3-candidates/alt-client"])
def test_compiler_floor_and_pinned_image(name):
    project = ROOT / name
    lines = (project / "go.mod").read_text().splitlines()
    assert [s for s in lines if s.startswith("go ")] == ["go 1.27.5"]
    assert "require github.com/quic-go/quic-go v0.67.0" in lines
    docker = (project / "Dockerfile").read_text().splitlines()
    assert docker[0].endswith(f" {IMAGE} AS build")
    assert "ENV GOTOOLCHAIN=local GOWORK=off" in docker
    assert "RUN go mod download && go mod verify" in docker


def test_policy_pins_reject_prior_compiler(monkeypatch):
    import importlib

    monkeypatch.syspath_prepend(str(ROOT))
    policy = importlib.import_module("verify_http3_private_policy")
    verifier = importlib.import_module("verify_execution_ack")
    provider = importlib.import_module("verify_http3_provider_policy")
    assert policy.COMPILER == provider.COMPILER == verifier.COMPILER == "1.27.5"
