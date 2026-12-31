"""Offline checks of retained redaction outcomes. No logs or fixture values."""
import hashlib
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"
ORIGINAL = "e4a02c941691fa23bb18ebb50bf748781cbc67dc"
CORRECTION = "24c4f0bd7e05464ef115c05f4d069c0867787ed3"
PINS = {
    "redaction-e9502dd-replay-run.json": "b63511ac2cbd06483542798370c7f376f891dc124514a94b6a2cd83df7314b54",
    "redaction-e9502dd-replay-pins.json": "68aedd3797fd72999c552dc6c104137e7292a9d80fa08072fe9009e31912921c",
    "redaction-24c4f0b-replay-run.json": "ddc3b00b0897bcfb82ea3d205a0cc4dbfdc78249c0e25a0ea66e4996fa0c277f",
    "redaction-24c4f0b-replay-pins.json": "28dbb0992084d425de164c0dc2858ea63e052467354f9df9f21c9dbe9b505cf3",
    "package-e9502dd.json": "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc",
    "package-24c4f0b.json": "ac0cf5b0a25bd139527c0193cdad3bbc939ef9a32d868a80936716342499523d",
    "redaction-24c4f0b-audit-run.json": "7ec0f117ea7261ba683c9caf2ef23b31f894d4d3d463d94da8869254a1ec75a7",
    "redaction-24c4f0b-audit-pins.json": "eab23244c2aee434435b02cebf8ea854785a691709f8459b1671a223c8d692cf",
    "redaction-e9502dd-audit-run.json": "b63511ac2cbd06483542798370c7f376f891dc124514a94b6a2cd83df7314b54",
    "redaction-e9502dd-audit-pins.json": "68aedd3797fd72999c552dc6c104137e7292a9d80fa08072fe9009e31912921c",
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

def test_identical_verifier_distinguishes_startup_fix_from_reference():
    inputs = []
    rows = []
    measured = "e9502dd0d6167bb3336f3373a328b7415c17e69c"
    for rev, engine in (
        (measured, "bb83dfab525299eeaee30d362407abe9ce3cea259c45500bbf355ab0bd5d129a"),
        (CORRECTION, "81220fe897cda1cba06f20ad7707dfb73cfa7482933bff0328ec0c69c7418e43"),
    ):
        stem = f"redaction-{rev[:7]}-audit"
        pins = kept(f"{stem}-pins.json")
        name = f"{stem}-run.json"
        assert pins["receipt_sha256"] == PINS[name] and pins["postflight"] is True
        assert pins["engine_sha256"] == engine
        assert pins["fixture"] == "b7d1761f04cecdb2d4a5aed4380f4981327a569e"
        assert pins["fixture_sha256"] == "1adafe3fa92d4ee1585e38ef6c9c410199c173b6481facee036f1851754dbde6"
        assert pins["inputs"]["source"] == pins["source"] == rev
        assert pins["inputs"]["go"] == "1.27.5"
        assert pins["inputs"]["edge_sha256"] == kept(f"package-{rev[:7]}.json")["edges"]["darwin-arm64"]["sha256"]
        inputs.append({k: v for k, v in pins["inputs"].items() if k not in ("source", "edge_sha256")})
        rows.append(kept(name))
    assert inputs[0] == inputs[1]
    before, after = rows
    assert before == kept("redaction-e4a02c9-failed.json")
    assert after["inputs"] == kept("redaction-24c4f0b-audit-pins.json")["inputs"]
    assert after["status"] == "PASS" and after["canary_hits"] == 0
    assert after["log_bytes"] == 21119 and after["log_files"] == 6
    assert after["log_bytes"] == sum(sum(p["files"].values()) for p in after["profiles"].values())
    expected = {
        "direct": (6, 3, 1, 0, 1, 0),
        "asgi": (6, 3, 1, 0, 1, 0),
        "edge": (6, 3, 3, 6, 2, 1),
        "gateway": (9, 4, 3, 1, 4, 1),
    }
    assert set(after["profiles"]) == set(expected)
    for role, profile in after["profiles"].items():
        assert profile["write_events"] == 3
        assert tuple(profile[k] for k in (
            "canaries", "mcp_200", "mcp_401", "joined_edge", "tcp_released", "udp_rebound",
        )) == expected[role]
        for wire in profile["edge_tls"]:
            for leg in ("frontend", "backhaul"):
                assert wire[leg]["group"] == "X25519MLKEM768" and wire[leg]["version"] == "TLS1.3"
    edge = after["profiles"]["edge"]
    assert {(r["frontend"]["alpn"], r["status"]) for r in edge["edge_tls"]} == {
        (alpn, code) for alpn in ("http/1.1", "h2", "h3") for code in (200, 401)
    }
    gateway = after["profiles"]["gateway"]
    assert gateway["files"] == {"audit": 127, "engine": 6373, "nginx": 0}
    assert [(p["status"], p["group"]) for p in gateway["machine_listing_tls"]] == [
        (200, "X25519"), (401, "X25519"),
    ]


def test_published_two_checkout_recipe_checks_the_same_engines_and_allows_counter_widths():
    for rev in ("e9502dd", "24c4f0b"):
        stem = f"redaction-{rev}-"
        pins = kept(stem + "replay-pins.json")
        fresh = kept(stem + "replay-run.json")
        assert pins["receipt_sha256"] == PINS[stem + "replay-run.json"]
        assert pins == {**kept(stem + "audit-pins.json"), "receipt_sha256": pins["receipt_sha256"]}
        previous = kept(stem + "audit-run.json")
        if rev == "e9502dd":
            assert fresh == previous and fresh["stage"] == "gateway" and fresh["status"] == "FAIL"
        else:
            assert fresh["status"] == "PASS" and fresh["canary_hits"] == 0
            assert fresh["log_bytes"] == 21120 and fresh["log_files"] == 6
            previous["profiles"]["edge"]["embedded"]["runtime"]["bytes"] += 1
            previous["profiles"]["edge"]["files"]["engine"] += 1
            previous["log_bytes"] += 1
            assert previous == fresh
