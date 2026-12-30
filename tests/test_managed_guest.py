"""Offline inputs only. Never run the privileged guest script in checkout tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
from types import SimpleNamespace

from fastapi import APIRouter
import httpx
import pytest

from app_engine.execution_grants import ExecutionGrant
from security_tests import managed_v3

BOOT = "quiet rdinit=/lab-init ae_disposable=permissions console=hvc0"
ROOT = Path(__file__).resolve().parents[1]


def marker(**overrides):
    fields = dict(st_mode=stat.S_IFREG | 0o600, st_uid=0, st_gid=0, st_nlink=1, st_size=0)
    return SimpleNamespace(**{**fields, **overrides})


def test_permissions_guest_is_a_distinct_offline_boot():
    managed_v3._check_guest(BOOT, {"lo"}, marker())
    for boot in ("rdinit=/lab-init", "ae_disposable=permissions", BOOT + " rdinit=/other",
                 BOOT + " ae_disposable=permissions", BOOT.replace("permissions", "other")):
        with pytest.raises(RuntimeError):
            managed_v3._check_guest(boot, {"lo"}, marker())
    for interfaces in (set(), {"lo", "eth0"}):
        with pytest.raises(RuntimeError):
            managed_v3._check_guest(BOOT, interfaces, marker())


@pytest.mark.parametrize("change", [
    {"st_uid": 1000}, {"st_gid": 1000}, {"st_mode": stat.S_IFLNK | 0o600},
    {"st_mode": stat.S_IFREG | 0o644}, {"st_nlink": 2}, {"st_size": 1},
])
def test_probe_rejects_an_ambiguous_or_nonprivate_marker(change):
    with pytest.raises(RuntimeError):
        managed_v3._check_guest(BOOT, {"lo"}, marker(**change))


def test_guest_grant_is_pinned_independently_of_the_package():
    runner = (ROOT / "security_tests/run_managed_v3.sh").read_text()
    literal = runner.split("<<'JSON'\n")[1].split("\nJSON\n")[0]
    policy = json.loads(literal)
    assert policy["version"] == 1
    raw, = policy["grants"]
    grant = ExecutionGrant.parse(raw)
    assert (grant.app_id, grant.target_id) == ("demo", "web")
    assert grant.subject_sha256 == hashlib.sha256(b"local").hexdigest()
    assert grant.package_sha256 == managed_v3.FIXTURE_DIGEST
    fixture = json.loads((ROOT / "tests/fixtures/managed-v3/app.json").read_text())
    assert raw["execution"] == fixture["targets"]["web"]["execution"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code,fingerprint", [
    (200, "approval_required", "plan"),
    (409, "execution_denied", "plan"),
    (409, "approval_required", "different"),
])
async def test_probe_never_approves_without_matching_refusal(monkeypatch, status, code, fingerprint):
    async def respond(request):
        if request.url.path.endswith("/preview"):
            return httpx.Response(200, json={"approval_required": True, "fingerprint": "plan"})
        assert request.url.path.endswith("/open")
        return httpx.Response(status, json={"detail": {"code": code, "fingerprint": fingerprint}})

    monkeypatch.setattr(managed_v3, "create_app_engine_router", lambda *a, **kw: APIRouter())
    monkeypatch.setattr(httpx, "ASGITransport", lambda **kw: httpx.MockTransport(respond))
    runtime = SimpleNamespace(lifecycle=SimpleNamespace(active_launch_ids=lambda: ()))
    with pytest.raises(RuntimeError, match="unapproved open"):
        await managed_v3.exercise(runtime, managed_v3._wait_for_revocation)
