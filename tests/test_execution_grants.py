"""Scoped v3 grants are operator policy, even for trusted packages."""

from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from app_engine.code_approval import tree_digest
from app_engine.isolated_units import PackageTrackerCapability, UnitBoundary
from app_engine.isolation_broker import decode_request


pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux broker policy")


@pytest.fixture
def setup(tmp_path):
    app = tmp_path / "apps/demo"
    app.mkdir(parents=True)
    manifest = json.loads((Path(__file__).parent / "fixtures/managed-v3/app.json").read_text())
    profile = manifest["targets"]["web"]["execution"]
    profile.update(loopback_tcp=[18081], secrets=["TOKEN"])
    (app / "app.json").write_text(json.dumps(manifest))
    (app / "server.py").write_text("# test service")
    grant = {
        "app_id": "demo", "target_id": "web", "subject_sha256": "a" * 64,
        "package_sha256": tree_digest(app), "execution": profile,
    }
    policy = tmp_path / "grants.json"
    policy.write_text(json.dumps({"version": 1, "grants": [grant]}))
    policy.chmod(0o640)
    return app, policy, grant


def test_operator_file_is_exact_regular_and_immutable_to_service(setup, tmp_path):
    from app_engine.execution_grants import read_policy

    _, policy, _ = setup
    assert len(read_policy(policy, os.getuid())) == 1
    with pytest.raises(ValueError):
        read_policy(policy, os.getuid() + 1)
    alias = tmp_path / "alias"
    alias.symlink_to(policy)
    with pytest.raises((OSError, ValueError)):
        read_policy(alias, os.getuid())
    policy.chmod(0o660)
    with pytest.raises(ValueError):
        read_policy(policy, os.getuid())
    policy.chmod(0o640)
    policy.write_text('{"version":1,"version":1,"grants":[]}')
    with pytest.raises(ValueError):
        read_policy(policy, os.getuid())


@pytest.mark.parametrize("field,value", [
    ("package_sha256", "not-a-digest"), ("app_id", "*"), ("target_id", ["web"]),
    ("subject_sha256", "*"), ("execution", {}), ("allow_all", True),
])
def test_invalid_grant_rejects_the_entire_policy(setup, field, value):
    from app_engine.execution_grants import read_policy

    _, policy, raw = setup
    policy.write_text(json.dumps({"version": 1, "grants": [raw, {**raw, field: value}]}))
    with pytest.raises(ValueError):
        read_policy(policy, os.getuid())


@pytest.fixture
def prepared(setup, monkeypatch, tmp_path, request):
    from app_engine import execution_grants
    from app_engine.isolation_client import managed_request

    app, policy, raw = setup
    if getattr(request, "param", None) == "package-tracker":
        manifest = json.loads((app / "app.json").read_text())
        manifest["id"] = raw["app_id"] = "package-tracker"
        manifest["targets"]["web"]["execution"]["data"] = raw["execution"]["data"] = "read-write"
        (app / "app.json").write_text(json.dumps(manifest))
        raw["package_sha256"] = tree_digest(app)
        policy.write_text(json.dumps({"version": 1, "grants": [raw]}))
    monkeypatch.setattr(execution_grants, "operator_grants",
                        lambda: execution_grants.read_policy(policy, os.getuid()))
    grant = execution_grants.ExecutionGrant.parse(raw)
    state = tmp_path / "state"
    data, build = (state / kind / grant.app_id / grant.scope_digest for kind in ("data", "build"))
    for directory in (data, build):
        directory.mkdir(parents=True)
    boundary = UnitBoundary((app.parent,), state, os.getuid(), "appengine",
                            service_ports=((grant.app_id, (18081, 18082)),))
    wire = managed_request(
        grant=grant, app_root=app, data_dir=data, build_dir=build,
        argv=("/usr/bin/python3", "server.py"), port=12345, proxy_token="proxy-canary",
        secret_values={"TOKEN": "secret-canary"},
    )
    return boundary, wire


def prepare(boundary, wire):
    unit = decode_request(json.dumps(wire).encode()).unit
    prepared = boundary.prepare_request(unit)
    command = boundary.command(f"ae-{unit.app_id}-start-123", prepared, "app-engine-runner@7.service")
    return json.loads(prepared.payload), command


def test_broker_rejects_legacy_wire_for_a_v3_app(setup, tmp_path):
    app, _, _ = setup
    state = tmp_path / "state"
    data, build = (state / kind / "demo" / ("a" * 16) for kind in ("data", "build"))
    for directory in (data, build):
        directory.mkdir(parents=True)
    wire = dict(version=1, app_id="demo", phase="start", app_root=str(app),
                data_dir=str(data), build_dir=str(build),
                plan={"version": 1, "env": {"PORT": "12345"}})
    with pytest.raises(ValueError, match="version"):
        prepare(UnitBoundary((app.parent,), state, os.getuid(), "appengine"), wire)


def test_grant_constrains_mounts_ports_environment_and_unit_budgets(prepared):
    boundary, wire = prepared
    plan, command = prepare(boundary, wire)
    assert wire["version"] == plan["version"] == 2
    assert plan["network"] == {"bind": [12345], "connect": [18081]}
    assert plan["env"]["APP_SECRET_TOKEN"] == "secret-canary"
    assert "APP_BUILD_DIR" not in plan["env"] and "APP_DATA_DIR" not in plan["env"]
    assert not any("BindPaths=" in option for option in command)
    assert "canary" not in " ".join(command)
    assert f"--property=BindReadOnlyPaths={wire['app_root']}:/workspace" in command
    assert {
        "--property=CPUQuota=25%", "--property=TasksMax=16", "--property=MemoryMax=134217728",
        "--property=RuntimeMaxSec=600", "--property=TimeoutStopSec=3",
        "--property=IPAddressDeny=any", "--property=IPAddressAllow=localhost",
    } <= set(command)


@pytest.mark.parametrize("prepared", ["package-tracker"], indirect=True)
def test_scoped_data_never_imports_legacy_tracker_credentials_or_build(prepared, tmp_path):
    boundary, wire = prepared
    missing = tmp_path / "credentials-must-not-be-opened"
    tracker = PackageTrackerCapability(missing, missing, missing, 18082, 18083)
    plan, command = prepare(replace(boundary, package_tracker=tracker), wire)
    assert plan["network"]["connect"] == [18081]
    assert plan["env"]["APP_DATA_DIR"] == "/app-data"
    assert not any(key.startswith("PACKAGE_TRACKER_") for key in plan["env"])
    assert f"--property=BindPaths={wire['data_dir']}:/app-data" in command
    assert not any(":/app-build" in opt or str(missing) in opt for opt in command)


def test_broker_refuses_scope_paths_via_an_alias(prepared, tmp_path):
    boundary, wire = prepared
    data = Path(wire["data_dir"])
    alias = tmp_path / "alias"
    alias.symlink_to(data.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        prepare(boundary, {**wire, "data_dir": str(alias / data.name)})


@pytest.mark.parametrize("path,value", [
    ("phase", "build"), ("grant.target_id", "wrong"), ("grant.subject_sha256", "b" * 64),
    ("grant.package_sha256", "b" * 64), ("grant.execution.data", "read-write"),
    ("plan.network.connect", [18081, 18082]), ("plan.network.bind", [12346]),
    ("plan.env.APP_SECRET_EXTRA", "private"), ("plan.env.LD_PRELOAD", "unwanted"),
    ("plan.package_sha256", "b" * 64), ("plan.argv", ["/usr/bin/other"]),
    ("plan.cwd", "/app-data"), ("plan.version", 1), ("version", 1),
])
def test_broker_refuses_mutated_context_or_permissions(prepared, path, value):
    boundary, wire = prepared
    parent = wire
    *parts, name = path.split(".")
    for part in parts:
        parent = parent[part]
    parent[name] = value
    with pytest.raises(ValueError):
        prepare(boundary, wire)


def test_broker_refuses_grants_above_operator_ceilings(prepared):
    boundary, wire = prepared
    with pytest.raises(ValueError):
        prepare(replace(boundary, service_ports=()), wire)
    with pytest.raises(ValueError):
        prepare(replace(boundary, resource_limits=replace(boundary.resource_limits, tasks=8)), wire)


def test_broker_rechecks_current_grants_and_scope_directory(prepared, setup):
    boundary, wire = prepared
    _, policy, _ = setup
    other = Path(wire["data_dir"]).parent / ("b" * 64)
    other.mkdir()
    with pytest.raises(ValueError):
        prepare(boundary, {**wire, "data_dir": str(other)})
    policy.write_text('{"version":1,"grants":[]}')
    with pytest.raises(ValueError):
        prepare(boundary, wire)


def test_unprivileged_executor_rechecks_mounted_package_before_exec(prepared, setup):
    from app_engine.isolated_exec import decode_plan, verify_package

    boundary, wire = prepared
    app, _, _ = setup
    obj, _ = prepare(boundary, wire)
    obj["cwd"] = str(app)
    plan = decode_plan(json.dumps(obj).encode(), roots=(app,))
    verify_package(plan, app)
    (app / "server.py").write_text("# replaced during command handoff")
    with pytest.raises(ValueError, match="package"):
        verify_package(plan, app)


def test_disposable_lab_executor_staging_includes_every_dependency(tmp_path):
    from security_tests import isolated_vm

    repo = Path(__file__).resolve().parents[1]
    installed = tmp_path / "lib"
    isolated_vm.copy_executor_files(repo, installed)
    assert (installed / "isolated_exec.py").read_bytes() == (repo / "app_engine/isolated_exec.py").read_bytes()
    for name in ("network_guard.py", "code_approval.py"):
        assert (installed / "app_engine" / name).read_bytes() == (repo / "app_engine" / name).read_bytes()
