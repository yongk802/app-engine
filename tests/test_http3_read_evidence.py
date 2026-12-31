"""Bind the controlled private TLS experiment to the reviewed Go lab builds."""
import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
STUDY = "e4d666655b206cdbaf3173bf639e47d66af18381"
PINS = {
    "reads-pairs-summary.json": "efb291bcfba2e5d7d5558775319b95b7f5c7ee507d0477b8cb1d4ff9df6b269b",
    "reads-build-summary.json": "4d08dac2ca63183f12b8596e736c7ddd3fcb79b1e7c9d93e78accde347800bb4",
    "reads-probe-summary.json": "48218e4d44edf29cc746165f63f63aa58422b849b65ba8f12208a1c27ff99413",
    "reads-control-summary.json": "d2870e4e7407aad90254606adcb1208b4e222e59a19fd476c040327a2908093e",
    "reads-go-focused.json": "06a490ffe5ca61833f95e7223f5386afb736a31a5bd4053a2c015a25fd93571f",
    "reads-go-full.json": "38d4ce9b6764fb2bbfdbccfb7cfccc6f70f86d71ef7aacb0fdbfb6a919fe94ea",
    "reads-go-race.json": "7014b4b548b3c24b88539d31304a28d7d4232e70dc2073aa940eadc4f48c3f08",
    "reads-go-vet.json": "6b14f15329993aa6e04247db57fef92f9356175af8ededfde637b8d70074ecd3",
    "reads-python.json": "f5267c6afc0bf1b24e6eb6ce45d6b4204bac8e9e1721bd4c6e4124626ab9de3d",
}


def checked(name):
    filename = "reads-" + name + ".json"
    raw = (RESULTS / filename).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PINS[filename]
    return json.loads(raw)


@pytest.mark.parametrize(("case", "passed"), [("focused", 11), ("full", 74), ("race", 48), ("vet", 0)])
def test_private_control_and_experimental_go_tests(case, passed):
    data = checked("go-" + case)
    assert data["go"] == "go1.27.5" and data["revision"] == STUDY
    assert data["clean"] and data["unchanged"] and data["status"] == "PASS"
    assert not data["go_default"] and data["release"] == "BLOCKED"
    assert [r["variant"] for r in data["results"]] == ["fresh", "reuse"]
    for item in data["results"]:
        on = item["variant"] == "reuse"
        assert item["exit"] == item["skipped"] == 0 and not item["failures"] and not item["race"]
        assert item["passed"] == passed
        assert ("-race" in item["argv"]) == (case == "race")
        assert item["argv"][1] == ("vet" if case == "vet" else "test")
        assert ("-tags=appengine_readreuse" in item["argv"]) == on
        expected = [[proto, 8, 8, 1 if on else 8, on] for proto in ("http/1.1", "h2", "h3")]
        assert item["wire"] == ([] if case == "vet" else expected)
    py = checked("python")
    assert py["source"] == STUDY and py["unchanged_source"] and py["result"].startswith("87 passed")


def replay(monkeypatch, phase):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_read_study as study

    build = checked("build-summary")
    assert build["go_default"] is False and build["release"] == "BLOCKED"
    assert build["schema"] == study.SCHEMA and build["status"] == "PASS" and build["builds_per_variant"] == 2
    bound = build["inputs"]
    assert bound["runner"] == STUDY and bound["go"] == "go1.27.5"
    assert bound["image"] == study.mixed.containers.IMAGE and bound["library"] == "quic-go v0.67.0"
    assert bound["archive_sha256"] == "7241006ede9165ffe28614a45abc5bb3f74af5c971ac1157a578e95b82363aa4"
    control, reuse = (bound["binaries"][name] for name in ("fresh", "reuse"))
    assert control["sha256"] != reuse["sha256"] and control["tags"] == []
    assert reuse["tags"] == ["-tags=appengine_readreuse"]
    labels = {k: PINS[f"reads-{k}-summary.json"] for k in ("probe", "control", phase)}
    result = study.replay(RESULTS, labels[phase], phase, prefix=f"reads-{phase}-")
    assert result["inputs"] == bound and result["build_sha256"] == PINS["reads-build-summary.json"]
    if phase != "probe":
        previous = "probe" if phase == "control" else "control"
        assert result["previous_sha256"] == labels[previous]
        assert result["daemon"] == checked(previous + "-summary")["daemon"]
    return result


def test_private_reads_succeed_on_repeated_controls_before_pairing(monkeypatch):
    probe = replay(monkeypatch, "probe")
    assert probe["comparison"]["decision"] == "CONNECTIVITY_ONLY"
    control = replay(monkeypatch, "control")
    assert control["comparison"]["decision"] == "CONTROL_ONLY"
    assert sum(row["shorts"] for row in control["arms"]) == 2048
    assert [round(r["p95_ms"], 4) for r in control["comparison"]["pairs"]] == [1.0561, 0.9216]
    assert [round(r["cpu_ns"], 4) for r in control["comparison"]["pairs"]] == [1.0117, 0.9859]


def test_private_read_qualification_replays_all_registered_pairs(monkeypatch):
    report = replay(monkeypatch, "pairs")
    arms = report["arms"]
    assert len(arms) == 24 and sum(row["shorts"] for row in arms) == 12_288
    assert all(max(row["loss_percent"].values()) < 1 for row in arms)
    leases = [row["resources"]["private_reads"] for row in arms if row["variant"] == "reuse"]
    assert len(leases) == 12
    assert sum(row["hits"] for row in leases) == 5370
    assert sum(row["dials"] for row in leases) == 882
    assert all(row["remaining_sockets"] == row["active"] == 0 for row in leases)
    assert [sum(r["tail_upload_session"] for r in arms if r["variant"] == k)
            for k in ("fresh", "reuse")] == [236, 250]
    result = report["comparison"]
    assert result["decision"] == "HOLD"
    for key, lower, expected in (
        ("cpu_ns", 12, [0.859153, 0.757453, 0.906002, 0.757406, 0.914786]),
        ("p95_ms", 5, [1.011698, 0.741287, 1.182956, 0.687324, 1.237606]),
    ):
        metric = result[key]
        assert metric["lower_count"] == lower
        stats = (metric["median"], *metric["interval"], *metric["range"])
        assert [round(x, 6) for x in stats] == expected
