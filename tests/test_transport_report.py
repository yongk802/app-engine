"""Keep both published tables in sync with the frozen, evidence-bound decision."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/transport"


def decisions(text):
    rows = re.findall(r"^\| ([FSPLRO]\d{2}) \| [^|]+ \| \*\*([A-Z ]+)\*\* \|", text, re.M)
    assert len(dict(rows)) == len(rows) == 25
    return dict(rows)


def check_ref(base, ref):
    path, _, section = ref.partition("#")
    target = (base / path).resolve()
    assert target.is_relative_to(ROOT) and target.exists(), ref
    if section and target.suffix == ".md":
        headings = re.findall(r"^#{1,6} (.+)$", target.read_text(), re.M)
        assert section in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}, ref


def test_owner_answers_and_review_match_the_saved_verdict(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from check_transport_readiness import load, review_cells, verify

    review = load(DOCS / "native-readiness.v1.json")
    outcome = verify(review)
    assert outcome["required_gates"] == 25 and outcome["required_lanes"] == 38 and outcome["files"] > 0
    cases = review_cells(review)
    assert cases["overall"] == outcome["overall"] == "FAIL"
    assert cases["gate_set"] == "AE-TRANSPORT-GATES-v1"
    assert cases["matrix_id"] == "AE-TRANSPORT-QUALIFICATION-v1"
    assert len(cases["decisions"]) == 38
    for case in cases["decisions"]:
        verdict = review["gates"][case["gate_id"]]["lanes"][case["lane_id"]]
        assert case["test_id"] == "Q-" + case["gate_id"]
        assert case["status"] == verdict["status"] and case["reason"] == verdict["basis"]
        assert case["evidence"] == verdict["evidence"] and case["evidence"]
    report = (DOCS / "implementation-report.md").read_text()
    milestone = (DOCS / "native-readiness.md").read_text()
    expected = {key: row["status"] for key, row in review["gates"].items()}
    assert decisions(report) == decisions(milestone) == expected
    assert review["subject"] in report and review["subject"] in milestone
    assert [int(n) for n in re.findall(r"^\*\*(\d+)\. ", report, re.M)] == list(range(1, 17))
    assert [int(n) for n in re.findall(r"^\| (\d+)\. ", report, re.M)] == list(range(1, 19))
    for source in review["evidence"].values():
        matches = re.findall(r"docs/[\w./-]+\.md(?:#[\w-]+)?", source["reproduce"])
        assert matches, source["reproduce"]
        for ref in matches:
            check_ref(ROOT, ref)
    for page in (report, milestone, (DOCS / "direct-quic-assessment.md").read_text(),
                 (DOCS / "atrium-portability.md").read_text(), (DOCS / "operator-guide.md").read_text()):
        for ref in re.findall(r"\]\(([^ ()]+)\)", page):
            if not ref.startswith(("https://", "http://", "#")):
                check_ref(DOCS, ref)


def test_material_failures_stay_with_the_measured_package():
    import gzip
    import hashlib
    import json

    review = json.loads((DOCS / "native-readiness.v1.json").read_bytes())
    sources, gates = review["evidence"], review["gates"]

    def receipt(group, file):
        name, = [k for k in sources[group]["files"] if Path(k).name == file]
        raw = (ROOT / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sources[group]["files"][name]
        return json.loads(gzip.decompress(raw) if file.endswith(".gz") else raw)

    subject = receipt("package", "package-e9502dd.json")
    assert review["subject"] == subject["source"] == sources["static-results"]["revision"]
    assert subject["go_default"] is False and subject["release"] == "BLOCKED"
    assert {k for k, v in gates.items() if v["status"] == "FAIL"} == {"S09", "P01", "P03", "P05"}
    assert {k for k, v in gates.items() if v["status"] == "PASS"} == {"S03", "S04", "R01", "L02"}
    assert sum(v["status"] == "BLOCKED" for v in gates.values()) == 17
    assert sources["reference-canary"]["revision"] == subject["source"]
    original = receipt("reference-canary", "redaction-e9502dd-audit-run.json")
    assert original["stage"] == "gateway" and original["status"] == "FAIL"
    later = receipt("operator-correction", "redaction-643ceed-replay-run.json")
    assert later["inputs"]["source"] == sources["operator-correction"]["revision"] != subject["source"]
    assert later["status"] == "PASS" and later["go_default"] is False and later["release"] == "BLOCKED"
    assert receipt("operator-correction", "installed-643ceed-failed.json")["status"] == "FAIL"

    summary = receipt("static-results", "static-verdict.json.gz")["summary"]
    assert all(gates[k]["status"] == summary[k] == "FAIL" for k in ("P01", "P03"))
    assert len(summary["cells"]) == 90
    for name, failures in (("throughput", 48), ("p99", 32), ("cpu", 70)):
        failed = [r for r in summary["cells"] if r[name]["verdict"] == "FAIL"]
        measured = [r for r in failed if r[name]["confidence_interval"] is not None]
        assert len(measured) == failures and len(failed) == failures + 2
        assert all(r["protocol"] != "plain" for r in failed)
    block = receipt("static-results", "static-comparison-17.json.gz")
    bad, = [c for arm in block["arms"] for c in arm["cells"] if c["prime_errors"]]
    assert bad["arm"] == "nginx_a" and bad["prime_errors"] == 2 and bad["issued"] == 0
    assert bad["n"] == 1024 and bad["protocol"] == "h2"
