"""The qualification profile keeps ss. The upload experiment is separate."""
import argparse
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]/"scripts"


@pytest.fixture
def launch(monkeypatch):
    folder = ROOT/"http3-buffer-lab"/"isolated"
    for item in (ROOT, folder.parent, folder):
        monkeypatch.syspath_prepend(str(item))
    spec = importlib.util.spec_from_file_location("p04_launcher", folder/"run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def flags(launch, *args):
    return launch.guest_flags(launch.options(["group", "trial", "private", *args]))


@pytest.mark.parametrize("smoke", [False, True])
def test_p04_enables_fixed_and_preserves_the_control(launch, smoke):
    extra = ["--smoke"] if smoke else []
    original = flags(launch, "--queue-changes", "--queue-fast", *extra)
    fixed = flags(launch, "--queue-changes", "--queue-fast", "--queue-periodic", *extra)
    assert flags(launch, "--p04", *extra) == fixed
    assert flags(launch, "--p04-control", *extra) == original
    assert flags(launch, "--p04", "--mcp-discovery", *extra) == fixed + ["--mcp-discovery"]
    assert "--queue-periodic" not in flags(launch)
    assert "--upload-study" not in fixed
    assert fixed[5] == ("20" if smoke else "1800")


@pytest.mark.parametrize("mode", ["fixed", "control"])
def test_diagnostic_is_bounded_and_explicit(launch, mode):
    args = flags(launch, "--upload-study", mode)
    assert ("--queue-periodic" in args) == (mode == "fixed")
    assert args[:8] == ["--dispatch", "private", "--warmup", "300", "--measure", "1200", "--sample", "5"]
    assert {"--queue-fast", "--queue-changes", "--upload-study"} <= set(args)


@pytest.mark.parametrize("args", [
    ["--p04", "--queue-survey"], ["--p04", "--queue-fast"], ["--p04", "--p04-control"],
    ["--p04-control", "--queue-periodic"], ["--p04", "--direct-scan"], ["--p04-control", "--mcp-discovery"],
    ["--p04", "--mcp-discovery", "--mcp-queues"],
    ["--upload-study", "fixed", "--smoke"], ["--upload-study", "fixed", "--mcp-discovery"],
    ["--upload-study", "fixed", "--p04"], ["--upload-study", "control", "--queue-periodic"],
])
def test_ambiguous_profiles_are_rejected(launch, args):
    with pytest.raises(SystemExit):
        flags(launch, *args)


def test_guest_duration_is_not_a_general_override(launch):
    import verify_http3_resource_policy as verify

    parser = argparse.ArgumentParser()
    profile = {
        "upload_study": True, "warmup": 300, "measure": 1200, "sample": 5,
        "dispatch": "private", "queue_fast": True, "queue_changes": True, "queue_periodic": True,
        "joint": True, "backpressure": True, "tcp_unsent": True, "live_buffers": True,
        "loss_every": 200, "direct_scan": False, "cancel_repetitions": 0, "mcp_discovery": False,
    }
    verify.validate_dedicated_options(argparse.Namespace(**profile), parser)
    for bad in ({"queue_fast": False}, {"measure": 1800}, {"warmup": 0}, {"sample": 1},
                {"mcp_discovery": True}, {"queue_changes": False}, {"queue_survey": True},
                {"loss_every": 100}, {"dispatch": "shared"}, {"dispatch": None}):
        with pytest.raises(SystemExit):
            verify.validate_dedicated_options(argparse.Namespace(**(profile | bad)), parser)
