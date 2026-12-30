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


def test_pressure_profiles_share_exact_checked_tool_and_host_versions(monkeypatch, tmp_path):
    lab = ROOT / "http3-buffer-lab"
    monkeypatch.syspath_prepend(str(lab))
    import queue_build as stamps

    revision = "b" * 40
    versions = {"host": "go1.27.5", "edge": "go1.27.5", "resource-client": "go1.27.5"}
    targets = {"edge": "app-engine-http3-edge", "resource-client": "app-engine-http3-edge/cmd/resource-client"}
    for name in targets:
        (tmp_path / name).write_bytes(name.encode())

    def go(argv, **kw):
        assert kw["env"]["GOTOOLCHAIN"] == "local" and kw["env"]["GOPROXY"] == "off"
        if argv == ["go", "version"]:
            return "go version " + versions["host"] + " darwin/arm64\n"
        assert argv[:3] == ["go", "version", "-m"]
        name = Path(argv[3]).name
        fields = stamps.expected(revision)
        return (f"{name}: {versions[name]}\n\tpath\t{targets[name]}\n"
                + "".join(f"\tbuild\t{k}={v}\n" for k, v in fields.items()))

    monkeypatch.setattr(stamps.subprocess, "check_output", go)
    pair, host = stamps.inspect_pair(tmp_path, revision)
    assert set(pair) == set(targets) and host == "go version go1.27.5 darwin/arm64"
    assert all(value["version"] == "go1.27.5" for value in pair.values())
    for key, original in versions.copy().items():
        versions[key] = "go1.27.2"
        with pytest.raises(ValueError):
            stamps.inspect_pair(tmp_path, revision)
        versions[key] = original
    targets["edge"] = targets["resource-client"]
    with pytest.raises(ValueError):
        stamps.inspect_pair(tmp_path, revision)
    wrapper = (lab / "run_pressure.sh").read_text()
    preflight = wrapper.split('mkdir "$scratch/$name"')[1].split("caffeinate")[0]
    assert "case " not in preflight and "queue_build.py" in preflight
    assert "LAB_GO_VERSION=$compiler" in wrapper and "$(go version)" not in wrapper
    isolated = (lab / "isolated/run.py").read_text()
    assert "queue_build.inspect_pair(" in isolated and '"LAB_GO_VERSION": compiler' in isolated


@pytest.fixture
def policy(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import verify_http3_private_policy
    return verify_http3_private_policy


def test_matching_stale_binaries_or_dirty_direct_runner_cannot_qualify(policy, monkeypatch):
    current, old = "b" * 40, "c" * 40
    answers = {("--show-toplevel",): str(policy.deploy.ROOT), ("HEAD",): current, ("--porcelain",): ""}

    def git(*args):
        assert args[:3] == ("git", "-C", policy.deploy.ROOT)
        return answers[args[-1:]]

    monkeypatch.setattr(policy.deploy, "command", git)
    monkeypatch.setattr(policy, "go_build", lambda *_: {"revision": old})
    assert policy.runner_revision(None) == current
    with pytest.raises(policy.Blocked):
        policy.versions(None, None, None)
    with pytest.raises(policy.Blocked):
        policy.runner_revision(old)
    answers[("--porcelain",)] = " M engine.py"
    with pytest.raises(policy.Blocked):
        policy.runner_revision(None)


def test_only_recognized_archive_context_may_supply_expected_revision(policy, monkeypatch):
    expected = "a" * 40
    monkeypatch.setattr(policy, "sealed_archive", lambda: True)
    assert policy.runner_revision(expected) == expected
    for invalid in ("", expected + "a", "../path", expected.upper()):
        with pytest.raises(policy.Blocked):
            policy.runner_revision(invalid)
    monkeypatch.setattr(policy, "sealed_archive", lambda: False)
    with pytest.raises(policy.Blocked):
        policy.runner_revision(expected)


def test_private_build_metadata_requires_unambiguous_go_fields(policy, monkeypatch, tmp_path):
    from unittest.mock import Mock

    revision = "f" * 40
    edge = tmp_path / "edge"
    edge.write_bytes(b"synthetic")
    target = "app-engine-http3-edge"
    clean = (f"edge: go1.27.5\n\tpath\t{target}\n"
             "\tdep\tgithub.com/quic-go/quic-go\tv0.67.0\th1:Hkbp3hI0oyGE3yAo/+HlqLNnxhoxwdW397waplyrXCQ=\n"
             f"\tbuild\tvcs=git\n\tbuild\tvcs.revision={revision}\n\tbuild\tvcs.modified=false\n\tbuild\tCGO_ENABLED=0\n")
    command = Mock(return_value=clean)
    monkeypatch.setattr(policy.deploy, "command", command)
    assert policy.go_build(edge, target)["revision"] == revision
    for metadata in (clean.replace("go1.27.5", "go1.27.2"), clean + "\tbuild\tvcs.revision=" + "c" * 40,
                     clean.replace("vcs.modified=false", "vcs.modified=true\n\tbuild\t-note=vcs.modified=false"),
                     clean.replace("vcs=git", "vcs=other"), clean.replace("CGO_ENABLED=0", "xCGO_ENABLED=0")):
        command.return_value = metadata
        with pytest.raises(policy.Blocked):
            policy.go_build(edge, target)


@pytest.mark.parametrize("caller", ["edge", "client", "linux-edge", "linux-client", "package"])
def test_normal_builds_require_the_single_locked_provider_and_no_replacements(caller, policy, monkeypatch, tmp_path):
    import run_linux_provider as linux
    import stage_http3_artifacts as package

    pin, = [line.split() for line in (ROOT / "http3-edge/go.sum").read_text().splitlines()
            if line.split()[:2] == ["github.com/quic-go/quic-go", "v0.67.0"]]
    dep = "\tdep\t" + "\t".join(pin)
    target = "app-engine-http3-edge" + ("/cmd/policy-client" if caller.endswith("client") else "")
    revision = "b" * 40
    binary = tmp_path / "tool"
    binary.write_bytes(b"synthetic")
    good = (f"tool: go1.27.5\n\tpath\t{target}\n{dep}\n\tbuild\tvcs=git\n\tbuild\tvcs.revision={revision}\n"
            "\tbuild\tvcs.modified=false\n\tbuild\tCGO_ENABLED=0\n\tbuild\tGOOS=linux\n\tbuild\tGOARCH=arm64\n")

    def verify(text):
        if caller == "package":
            return package.build_info(text, revision, "linux", "arm64")
        if caller.startswith("linux-"):
            return linux.check_policy_build(text, revision, target)
        monkeypatch.setattr(policy.deploy, "command", lambda *_: text)
        return policy.go_build(binary, target)

    verify(good)
    for replacement in ("", dep.rsplit("\t", 1)[0], dep.replace(pin[2], "h1:wrong"), dep + "\textra",
                        dep.replace(pin[2], "h1:EsGfq90HtWYx4/Spn8YTmFdqUXf0XeyR9nsm+Yz4/LU="),
                        dep + "\n" + dep, dep + "\n" + dep.replace(pin[1], "v0.67.1"),
                        dep + "\n\t=>\t../local", dep + "\n\tdep\tother\tv1.0.0\n\t=>\t../other"):
        with pytest.raises((ValueError, policy.Blocked)):
            verify(good.replace(dep, replacement))
    with pytest.raises((ValueError, policy.Blocked)):
        verify(good.replace(target, "wrong-role"))
    if caller.startswith("linux-") or caller == "package":
        for conflict in ("CGO_ENABLED=1", "GOOS=darwin", "GOARCH=amd64", "vcs=other", "vcs.modified=true",
                         "vcs.revision=" + "a" * 40, "GOARCH=arm64"):
            with pytest.raises(ValueError):
                verify(good + "\tbuild\t" + conflict + "\n")
            with pytest.raises(ValueError):
                verify(good.replace("\tbuild\t" + conflict.split("=")[0] + "=", "\tbuild\tother="))
