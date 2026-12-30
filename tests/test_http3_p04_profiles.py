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


@pytest.mark.parametrize("mode", ["fixed", "control"])
@pytest.mark.parametrize("smoke", [False, True])
def test_split_generator_changes_only_placement(launch, mode, smoke):
    both = ["--upload-study", mode, "--isolate-client"]
    if smoke:
        both.append("--smoke")
    new = flags(launch, *both)
    prior = (flags(launch, "--p04" if mode == "fixed" else "--p04-control", "--smoke")
             + ["--upload-study"] if smoke else flags(launch, "--upload-study", mode))
    assert new == prior + ["--isolate-client"]
    assert launch.cpu_count(new) == 5 and launch.cpu_count(prior) == 4


@pytest.mark.parametrize("other", [[], ["--p04"], ["--p04-control"], ["--queue-fast", "--queue-changes"],
                                   ["--upload-study", "fixed", "--mcp-discovery"]])
def test_split_generator_rejects_non_upload_profiles(launch, other):
    with pytest.raises(SystemExit):
        flags(launch, "--isolate-client", *other)


def test_client_split_requires_private_five_cpu_guest(launch):
    import dispatch_vm as vm
    import verify_http3_resource_policy as verify

    for cpus in (set(range(4)), set(range(6)), {0, 1, 2, 3, 9}):
        with pytest.raises(ValueError):
            vm.masks("private", cpus, isolate_client=True)
    with pytest.raises(ValueError):
        vm.masks("private-control", set(range(5)), isolate_client=True)
    assert vm.masks("private", set(range(5)), isolate_client=True) == ({3}, {0})
    args = argparse.Namespace(client=Path("/tools/resource-client"), isolate_client=True)
    assert verify.client_command(args) == ("/usr/bin/taskset", "-c", "4", args.client)
    args.isolate_client = False
    assert verify.client_command(args) == (args.client,)


def test_guest_rejects_isolation_outside_the_named_study(launch):
    import verify_http3_resource_policy as verify

    parser = argparse.ArgumentParser()
    settings = {
        "isolate_client": True, "upload_study": True, "warmup": 2, "measure": 20, "sample": 0.5,
        "dispatch": "private", "queue_fast": True, "queue_changes": True, "queue_periodic": False,
        "joint": True, "backpressure": True, "tcp_unsent": True, "live_buffers": True,
        "loss_every": 200, "direct_scan": False, "cancel_repetitions": 0, "mcp_discovery": False,
    }
    verify.validate_dedicated_options(argparse.Namespace(**settings), parser)
    for bad in ({"isolate_client": False}, {"upload_study": False}, {"measure": 1800},
                {"dispatch": "shared"}, {"loss_every": 100}):
        with pytest.raises(SystemExit):
            verify.validate_dedicated_options(argparse.Namespace(**(settings | bad)), parser)


@pytest.mark.asyncio
async def test_before_input_every_generator_thread_must_be_on_cpu_four(launch, monkeypatch):
    import dispatch_vm as vm

    child = argparse.Namespace(pid=17, returncode=None)
    target = Path("/tools/resource-client")
    calls = iter([False, True, True, True])
    monkeypatch.setattr(Path, "samefile", lambda p, f: p == Path("/proc/17/exe") and f == target and next(calls))
    monkeypatch.setattr(vm, "cpu_masks", lambda p: {"client": [16, 16]})
    assert await vm.client_ready(child, target) == [16, 16]
    for bad in ([], [16, 1]):
        monkeypatch.setattr(vm, "cpu_masks", lambda p, masks=bad: {"client": masks})
        with pytest.raises(RuntimeError):
            await vm.client_ready(child, target)
    child.returncode = 1
    with pytest.raises(RuntimeError):
        await vm.client_ready(child, target)
