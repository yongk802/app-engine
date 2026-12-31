"""Validate the frozen coverage, digest references and rollup of one review."""
import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "app-engine.transport-readiness.v1"
GATES = "88305bdd44bf1203f89db013ebbea48ad2b1645f54d59d647cca3f9c92c9cf6e"
MATRIX = "c19162fe487ad09afc3a9e2922acdd74b28901e71b7203c22c80ffab3f3e3975"
PRECEDENCE = ("FAIL", "BLOCKED", "NOT TESTED", "PASS")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate field")
    return result


def load(path, expected=None):
    raw = path.read_bytes()
    if expected:
        require(hashlib.sha256(raw).hexdigest() == expected, "frozen definition changed")
    return json.loads(raw, object_pairs_hook=unique)


def obligations():
    """Resolve the lane list independently in both directions."""
    docs = ROOT / "docs/transport"
    gates = load(docs / "acceptance-gates.v1.json", GATES)
    matrix = load(docs / "qualification-matrix.v1.json", MATRIX)
    checks = {row["gate_id"]: row for row in matrix["checks"]}
    require(matrix["gate_set"] == gates["gate_set"] and set(matrix["statuses"]) == set(PRECEDENCE),
            "inconsistent frozen definitions")
    expected = {}
    for gate in gates["gates"]:
        key = gate["id"]
        lanes = {name for name, row in matrix["required_lanes"].items() if key in row["gate_ids"]}
        require(gate["required"] and lanes and lanes == set(checks[key]["lane_ids"]), "lane mismatch")
        expected[key] = gate["category"], lanes
    require(expected.keys() == checks.keys(), "unmapped gate")
    return expected


def combine(statuses):
    results = set(statuses)
    require(results and results.issubset(PRECEDENCE), "invalid outcome")
    return next(status for status in PRECEDENCE if status in results)


def fields(row, keys):
    require(type(row) is dict and row.keys() == set(keys.split()), "incomplete or extra fields")


def text(value):
    return type(value) is str and bool(value.strip())


def revision(value):
    require(text(value) and re.fullmatch("[a-f0-9]{40}", value), "expected full revision")


def receipt(root, name, digest, seen):
    require(text(name) and re.fullmatch(r"benchmarks/results/[a-zA-Z0-9_./-]+\.json(?:\.gz)?", name)
            and Path(name).as_posix() == name and ".." not in Path(name).parts, "expected relative receipt path")
    path = root / name
    require(path.resolve() == path and path.is_file(), "missing or indirect evidence")
    if name not in seen:
        sha = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                sha.update(chunk)
        seen[name] = sha.hexdigest()
    require(seen[name] == digest, "receipt digest mismatch")


def evidence(root, groups):
    require(type(groups) is dict, "expected a source table")
    files = {}
    for label, item in groups.items():
        fields(item, "revision profile reproduce files")
        revision(item["revision"])
        require(text(label) and text(item["profile"]) and text(item["reproduce"]), "missing evidence context")
        require(type(item["files"]) is dict and item["files"], "missing evidence")
        for name, digest in item["files"].items():
            receipt(root, name, digest, files)
    return len(files)


def judgement(record, sources, subject, used):
    fields(record, "status basis evidence")
    status, refs = record["status"], record["evidence"]
    require(status in PRECEDENCE and text(record["basis"]), "missing status or basis")
    require(type(refs) is list and all(text(k) and k in sources for k in refs)
            and len(set(refs)) == len(refs), "unbound or duplicate reference")
    if status in ("PASS", "FAIL"):
        require(refs, "measured outcome without a receipt")
    if status == "PASS":
        require(any(sources[k]["revision"] == subject for k in refs), "pass lacks subject evidence")
    used.update(refs)
    return status


def verify(review, root=ROOT):
    fields(review, "schema subject evidence gates dimensions overall")
    require(review["schema"] == SCHEMA, "unknown review schema")
    revision(review["subject"])
    groups = review["evidence"]
    count = evidence(root.resolve(), groups)
    expected = obligations()
    data = review["gates"]
    require(type(data) is dict and data.keys() == expected.keys(), "missing or extra gate")
    used = set()
    tally = defaultdict(list)
    for key, (category, lanes) in expected.items():
        item = data[key]
        fields(item, "status lanes")
        rows = item["lanes"]
        require(type(rows) is dict and rows.keys() == lanes, "missing or extra lane")
        status = combine(judgement(row, groups, review["subject"], used) for row in rows.values())
        require(item["status"] == status, f"{key} rollup")
        tally[category].append(status)
    require(used == groups.keys(), "unreferenced evidence")
    dimensions = {name: combine(results) for name, results in tally.items()}
    require(dimensions == review["dimensions"], "dimension rollup")
    overall = combine(dimensions.values())
    require(overall == review["overall"], "overall rollup")
    return {"required_gates": len(data), "required_lanes": sum(len(lanes) for _, lanes in expected.values()),
            "files": count, "overall": overall}


def review_cells(review, root=ROOT):
    """Export retrospective gate/lane judgements, never substitute them for lab runs."""
    outcome = verify(review, root)
    matrix = load(ROOT / "docs/transport/qualification-matrix.v1.json", MATRIX)
    required = set(matrix["cell_receipt"]["required_fields"])
    require(tuple(matrix["cell_receipt"]["status_precedence"]) == PRECEDENCE, "status order")
    canonical = json.dumps(review, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    cases = []
    for check in matrix["checks"]:
        gate = check["gate_id"]
        for lane in check["lane_ids"]:
            row = review["gates"][gate]["lanes"][lane]
            case = {
                "run_id": "review-" + digest,
                "test_id": check["test_id"],
                "gate_id": gate,
                "lane_id": lane,
                "cohort_id": f"review-{review['subject']}-{lane}",
                "status": row["status"],
                "reason": row["basis"],
                "evidence": row["evidence"],
            }
            require(case.keys() == required, "cell fields")
            cases.append(case)
    require(len(cases) == outcome["required_lanes"], "case count")
    return {
        "schema": "app-engine.transport-review-cells.v1",
        "scope": "retrospective_gate_lane_review",
        "subject": review["subject"],
        "matrix_id": matrix["matrix_id"],
        "matrix_sha256": MATRIX,
        "gate_set": matrix["gate_set"],
        "gate_sha256": GATES,
        "review_sha256": digest,
        "evidence": review["evidence"],
        "decisions": cases,
        "overall": outcome["overall"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("--cells", action="store_true", help="emit the reviewed gate and lane cases with evidence")
    args = parser.parse_args()
    try:
        review = load(args.review)
        result = review_cells(review) if args.cells else verify(review)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, RuntimeError):
        print("Invalid review, incomplete proof or incorrect totals", file=sys.stderr)
        return 2
    # A consistent no-go report is a successful audit. Never authorize changes here.
    print(json.dumps(result, sort_keys=True, indent=2 if args.cells else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
