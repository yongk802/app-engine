"""Offline checks of retained redaction outcomes. No logs or fixture values."""
import hashlib
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
ORIGINAL = "e4a02c941691fa23bb18ebb50bf748781cbc67dc"
CORRECTION = "24c4f0bd7e05464ef115c05f4d069c0867787ed3"
PINS = {
    "updated-redaction-tests-b7d1761.json": "01eae8abd4bb25658a00e5f0735b31a977b2f03aca0b421a569e0c59dbc013f8",
    "redaction-24c4f0b-inventory-failed.json": "b63511ac2cbd06483542798370c7f376f891dc124514a94b6a2cd83df7314b54",
    "redaction-location-24c4f0b.json": "3298409eaaeb1581363ce2d2690b62ca7b4b3d53b1ff25a0764c4e20e0bc582a",
    "redaction-e4a02c9-failed.json": "b63511ac2cbd06483542798370c7f376f891dc124514a94b6a2cd83df7314b54",
    "redaction-tests-e4a02c9.json": "bad70ba25de0e187d0f66b19d2d98504f3bb80053e1dd83746586a5371af1c42",
    "redaction-location-e4a02c9.json": "6760edc0eb33d8b088cc8adc53f7d64acf99cf4f09249215a0482735d4844c08",
    "redaction-classes-e4a02c9.json": "9de779e00d6e0c2b655d5a3980bc76702498cde5399cde23e66601eb23dd848e",
    "redaction-startup-tests-24c4f0b.json": "1069e311c11e33831cfebdaa34bcc510a06d16070d69523a6d9bdb87c7d20d22",
}


def kept(name):
    raw = (RESULTS / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PINS[name]
    obj = json.loads(raw)
    if "export" in obj:
        assert obj["export"] == {"artifacts": 1, "bytes": len(raw)}
        assert obj["go_default"] is False and obj["test_id"] == "Q-S09"
    if "release" in obj:
        assert obj["release"] == "BLOCKED"
    return obj


def test_gateway_failure_and_count_only_localization():
    failure = kept("redaction-e4a02c9-failed.json")
    assert failure["status"] == "FAIL" and failure["stage"] == "gateway"
    assert set(failure) == {"export", "go_default", "release", "schema", "scope", "stage", "status", "test_id"}
    initial = kept("redaction-location-e4a02c9.json")
    classes = kept("redaction-classes-e4a02c9.json")
    assert initial["frames"] == classes["frames"] and initial["extra"] == {}
    for row in (initial, classes):
        assert row["role"] == "gateway" and row["source"] == ORIGINAL
        assert row["status"] == "incomplete" and row["type"] == "CheckFailed"
    assert classes["extra"] == {
        "engine": {"length": 6390, "lines": 22, "classes": [["app_scope", 7, "other"]]},
        "gateway": {"length": 0, "lines": 0, "classes": []},
    }


def test_local_checks_are_distinct_from_live_results():
    for name, revision, count in (
        ("redaction-tests-e4a02c9.json", ORIGINAL, 38),
        ("redaction-startup-tests-24c4f0b.json", CORRECTION, 87),
        ("updated-redaction-tests-b7d1761.json", "b7d1761f04cecdb2d4a5aed4380f4981327a569e", 69),
    ):
        unit = kept(name)
        assert unit["source"] == revision and unit["unchanged_source"]
        assert unit["result"].startswith(f"{count} passed")


def test_rebuild_failed_its_file_inventory_after_the_scope_fix():
    failure = kept("redaction-24c4f0b-inventory-failed.json")
    assert failure["status"] == "FAIL" and failure["stage"] == "gateway"
    location = kept("redaction-location-24c4f0b.json")
    assert location["source"] == CORRECTION and location["type"] == "CheckFailed"
    assert ["verify_transport_redaction.py", 48] in location["frames"]
    assert location["extra"] == {
        "engine": {"length": 6373, "lines": 22, "classes": []},
        "gateway": {"length": 0, "lines": 0, "classes": []},
    }
