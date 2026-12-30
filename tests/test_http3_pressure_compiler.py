"""A new toolchain gets its own reference. The old comparisons keep their original inputs."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "benchmarks/results/2026-12-30-readiness/slot-control-9589f65.json"
OTHER = PIN.with_name("slot-wait-9589f65.json")
CURRENT = "go version go1.27.5 darwin/arm64"
OLD = "go version go1.27.2 darwin/arm64"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import summarize_http3_p04 as policy
    import summarize_http3_producer_queues as producer

    metadata = json.loads(PIN.read_bytes())
    prior = policy.study.reference(policy.REFERENCE)
    run = deepcopy(prior)
    run["environment"]["declared_vm"].update(
        LAB_GO_VERSION=CURRENT, LAB_REVISION=metadata["edge"]["vcs.revision"])
    run.update(edge_sha256=metadata["edge"]["sha256"], client_sha256=metadata["resource-client"]["sha256"])
    return policy, producer, prior, run, metadata


def test_real_current_build_needs_both_unmodified_tools(lab):
    _, producer, prior, run, metadata = lab
    assert producer.build_ok(run, metadata)
    assert not producer.build_ok(run, json.loads(OTHER.read_bytes()))
    metadata = json.loads(OTHER.read_bytes())
    run["client_sha256"] = metadata["resource-client"]["sha256"]
    assert not producer.build_ok(run, metadata)
    assert prior["environment"]["declared_vm"]["LAB_GO_VERSION"] == OLD


@pytest.mark.parametrize("host,tool", [(OLD, OLD), (OLD, CURRENT), (CURRENT, OLD), ("", CURRENT),
                                       ("go version go1.27.5 linux/arm64", CURRENT)])
def test_cannot_substitute_a_compiler_on_the_new_revision(lab, host, tool):
    _, producer, _, run, metadata = lab
    run["environment"]["declared_vm"]["LAB_GO_VERSION"] = host
    for binary in metadata.values():
        binary["version"] = tool.split()[2]
    assert not producer.build_ok(run, metadata)


def test_new_receipt_cannot_approve_itself_or_move_to_another_build(lab, tmp_path):
    policy, _, _, run, _ = lab
    revision = run["environment"]["declared_vm"]["LAB_REVISION"]
    path = tmp_path / "queue-build.json"
    path.write_bytes(PIN.read_bytes())
    assert policy.build_revision(tmp_path, PIN) == revision
    with pytest.raises(ValueError):
        policy.build_revision(tmp_path, path)
    with pytest.raises(ValueError):
        policy.build_revision(tmp_path, None)
    path.write_bytes(OTHER.read_bytes())
    with pytest.raises(ValueError):
        policy.build_revision(tmp_path, OTHER)


def test_expected_environment_is_distinct_and_nothing_else_changes(lab):
    policy, _, prior, run, _ = lab
    before = deepcopy(prior)
    revision = run["environment"]["declared_vm"]["LAB_REVISION"]
    current = policy.comparison_reference(prior, revision)
    assert prior == before and policy.comparison_reference(prior, policy.REVISION) == before
    assert current["environment"]["declared_vm"]["LAB_GO_VERSION"] == CURRENT
    assert policy.p.dispatch.environment(current) == policy.p.dispatch.environment(run)
    assert policy.p.dispatch.environment(prior) != policy.p.dispatch.environment(run)
    run["environment"]["logical_cpus_in_affinity"] = 5
    assert policy.p.dispatch.environment(current) != policy.p.dispatch.environment(run)
    current["environment"]["declared_vm"]["LAB_GO_VERSION"] = OLD
    assert current == before == prior
    assert policy.study.locked_inputs() == policy.study.FROZEN


@pytest.mark.parametrize("with_fixed", [False, True])
def test_control_smoke_never_claims_a_fixed_reader(lab, with_fixed):
    policy = lab[0]
    record = {"role": "smoke", "failed_checks": []}
    if with_fixed:
        record["periodic"] = {"failed_checks": []}
    result = policy.evaluate(record)
    assert result["managed_p04"] == "PREFLIGHT_ONLY"
    assert result["reader"] == ("fixed" if with_fixed else None)
    assert not policy.command_passed(result)
