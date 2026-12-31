"""Check the completeness, integrity and arithmetic of the evidence ledger."""
import hashlib
from pathlib import Path

import pytest


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import check_transport_readiness
    return check_transport_readiness


@pytest.fixture
def review(audit, tmp_path):
    path = tmp_path / "benchmarks/results/probe.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"role":"fixture"}')
    file = "benchmarks/results/probe.json"
    sources = {"example": {"revision": "c"*40, "profile": "private example",
                           "reproduce": "python demo.py", "files": {file: hashlib.sha256(path.read_bytes()).hexdigest()}}}
    verdicts = {k: {"status": "PASS", "lanes": {
        key: {"status": "PASS", "basis": "entire lane measured", "evidence": ["example"]} for key in lanes}}
        for k, (_, lanes) in audit.obligations().items()}
    return {"schema": audit.SCHEMA, "subject": "c"*40, "evidence": sources, "gates": verdicts,
            "dimensions": dict.fromkeys({v[0] for v in audit.obligations().values()}, "PASS"),
            "overall": "PASS"}


def test_frozen_definitions_and_rollup(audit, review, tmp_path):
    result = audit.verify(review, tmp_path)
    assert result == {"required_gates": 25, "required_lanes": 38, "files": 1, "overall": "PASS"}
    assert len(review["dimensions"]) == 6


@pytest.mark.parametrize("statuses, expected", [
    (["PASS", "NOT TESTED"], "NOT TESTED"), (["NOT TESTED", "BLOCKED"], "BLOCKED"),
    (["FAIL", "BLOCKED", "PASS"], "FAIL"), (["PASS"], "PASS"),
])
def test_frozen_severity(audit, statuses, expected):
    assert audit.combine(statuses) == expected


@pytest.mark.parametrize("problem", [
    "omission", "missing-lane", "extra", "unknown", "upgrade", "no-proof", "no-basis",
    "unbound", "new-revision", "extra-permission", "dimension", "overall", "no-lanes",
])
def test_inconsistent_reviews_fail_closed(audit, review, tmp_path, problem):
    row = review["gates"]["R03"]
    lanes = row["lanes"]
    item = next(iter(lanes.values()))
    if problem == "omission":
        del review["gates"]["L02"]
    elif problem == "missing-lane":
        lanes.popitem()
    elif problem == "extra":
        lanes["optional"] = dict(item)
    elif problem == "unknown":
        item["status"] = "APPROVED"
    elif problem == "upgrade":
        item["status"] = "FAIL"
    elif problem == "no-proof":
        item["evidence"] = []
    elif problem == "no-basis":
        item["basis"] = " "
    elif problem == "unbound":
        item["evidence"] = ["missing"]
    elif problem == "new-revision":
        review["subject"] = "d"*40
    elif problem == "extra-permission":
        review["deploy"] = True
    elif problem == "dimension":
        review["dimensions"]["operations"] = "FAIL"
    elif problem == "overall":
        review["overall"] = "BLOCKED"
    elif problem == "no-lanes":
        row["lanes"] = {}
    with pytest.raises(ValueError):
        audit.verify(review, tmp_path)


@pytest.mark.parametrize("problem", [
    "bad-revision", "changed", "bad-digest", "link", "escape", "readme-only", "empty-profile",
    "no-command", "untracked",
])
def test_sources_fail_closed(audit, review, tmp_path, problem):
    group = review["evidence"]["example"]
    file, digest = next(iter(group["files"].items()))
    if problem == "bad-revision":
        group["revision"] = "main"
    elif problem == "changed":
        (tmp_path / file).write_text("{}")
    elif problem == "bad-digest":
        group["files"][file] = "0"*64
    elif problem == "link":
        (tmp_path / "benchmarks/results/link.json").symlink_to(tmp_path / file)
        group["files"] = {"benchmarks/results/link.json": digest}
    elif problem == "escape":
        group["files"] = {"benchmarks/../" + file: digest}
    elif problem == "readme-only":
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs/probe.md").write_bytes((tmp_path / file).read_bytes())
        group["files"] = {"docs/probe.md": digest}
    elif problem == "empty-profile":
        group["profile"] = ""
    elif problem == "no-command":
        group["reproduce"] = ""
    elif problem == "untracked":
        review["evidence"]["unused"] = dict(group)
    with pytest.raises(ValueError):
        audit.verify(review, tmp_path)


def test_partial_proof_never_grants_a_pass(audit, review, tmp_path):
    row = review["gates"]["P02"]
    lane = next(iter(row["lanes"].values()))
    lane.update(status="BLOCKED", basis="The required impairment is outside the approved range.", evidence=[])
    row["status"] = review["dimensions"]["performance"] = review["overall"] = "BLOCKED"
    assert audit.verify(review, tmp_path)["overall"] == "BLOCKED"


def test_duplicate_fields_rejected(audit, tmp_path):
    item = tmp_path / "report.json"
    item.write_text('{"v": {"status":"FAIL","status":"PASS"}}')
    with pytest.raises(ValueError):
        audit.load(item)


def test_review_export_binds_the_named_matrix_cases_without_granting_a_release(audit, review, tmp_path):
    row = review["gates"]["R01"]
    lane = next(iter(row["lanes"]))
    record = row["lanes"][lane]
    record.update(status="FAIL", basis="Observed result disagreed with the declared effect count.")
    row["status"] = review["dimensions"]["reliability"] = review["overall"] = "FAIL"
    result = audit.review_cells(review, tmp_path)
    assert result["scope"] == "retrospective_gate_lane_review"
    assert result["overall"] == "FAIL" and result["subject"] == review["subject"]
    assert result["evidence"] == review["evidence"]
    assert result["matrix_sha256"] == audit.MATRIX and result["gate_sha256"] == audit.GATES
    ids = {(row["test_id"], row["lane_id"]) for row in result["decisions"]}
    assert len(ids) == len(result["decisions"]) == 38
    assert {r["run_id"] for r in result["decisions"]} == {"review-" + result["review_sha256"]}
    assert len({r["cohort_id"] for r in result["decisions"]}) == 6
    item, = [r for r in result["decisions"] if r["status"] == "FAIL"]
    assert item["test_id"] == "Q-R01" and item["gate_id"] == "R01" and item["lane_id"] == lane
    assert item["reason"] == record["basis"] and item["evidence"] == ["example"]
    assert audit.review_cells(dict(reversed(review.items())), tmp_path) == result
    record.update(basis="Clarified result.")
    assert audit.review_cells(review, tmp_path)["review_sha256"] != result["review_sha256"]


def test_review_export_refuses_an_unbound_case(audit, review, tmp_path):
    (tmp_path / "benchmarks/results/probe.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest"):
        audit.review_cells(review, tmp_path)
