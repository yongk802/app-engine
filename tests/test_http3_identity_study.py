"""Identity-only study design and independent guard checks."""
from collections import Counter
from itertools import permutations
from pathlib import Path

import pytest


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import http3_delivery_replay
    return http3_delivery_replay


def test_twenty_full_pairs_without_arm_or_mode_skew(study):
    tests = study.study
    design = tests.IDENTITY
    probe, = tests.schedule("probe", design)
    assert probe["n"] == 32 and probe["modes"] == ["warm", "fresh"]
    assert tests.builds(design) == {"both": tests.BUILDS["both"],
                                    "identity": (*tests.BUILDS["both"], "appengine_h3identity")}
    cases = tests.schedule("timing", design)
    assert len(cases) == 20
    assert Counter(row["modes"][0] for row in cases) == {"warm": 10, "fresh": 10}
    pairs = Counter()
    for n, row in enumerate(cases):
        assert row["number"] == n+1 and row["n"] == 1024 and len(row["order"]) == 4
        assert set(row["modes"]) == {"warm", "fresh"}
        pairs.update(zip(row["order"], row["order"][1:]))
        for arm in row["order"]:
            for mode in row["modes"]:
                spec, = tests.expected(row, arm, mode)
                assert spec == {"workload": "small_json", "workers": 4, "mode": mode,
                                "protocol": "h2" if arm == "nginx" else "h3"}
    assert pairs == dict.fromkeys(permutations(tests.IDENTITY_ARMS, 2), 5)
    for i in range(4):
        assert Counter(row["order"][i] for row in cases) == dict.fromkeys(tests.IDENTITY_ARMS, 5)
    with pytest.raises(ValueError):
        study.runner.application("timing", 13, b"payload")
    for design, n in (("identity", 21), ("other", 1)):
        with pytest.raises(ValueError):
            study.runner.application("timing", n, b"payload", design)


def test_absolute_tail_requires_a_thousand_verified_samples(study):
    root = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery/linux-timing-2"
    block = study.ref.load(root / "block-01.json.gz")
    row = next(a for a in block["arms"] if a["name"] == "both")
    cell = next(c for c in row["cells"] if c["workload"] == "small_json")
    spec = {k: cell[k] for k in ("workload", "workers", "mode", "protocol")}
    with pytest.raises(ValueError):
        study.reading(cell, spec, cell["n"], block["ready"]["calibration"]["ticks_per_second"], tail=True)


def test_identity_breakdown_must_match_every_lease(study):
    root = Path(__file__).resolve().parents[1] / "benchmarks/results/http3-static-delivery/linux-timing-2"
    b = study.ref.load(root / "block-01.json.gz")
    a = next(a for a in b["arms"] if a["name"] == "both")
    a.update(design="identity", name="identity", cells=[c for c in a["cells"] if c["workload"] == "small_json"])
    p = a["counters"]["private_reads"]
    p.pop("late_empty_fresh", None)
    p.update(identity_hits=256, identity_dials=4, hits=256, dials=4, late_identity_fresh=0)
    assert study.study.accounting(a, False)
    for key in ("identity_hits", "hits", "identity_dials", "dials", "late_identity_fresh"):
        p[key] += 1
        with pytest.raises(ValueError):
            study.study.accounting(a, False)
        p[key] -= 1
    a["mode"] = a["cells"][0]["mode"] = "fresh"
    a["cells"][0]["primes"] = []
    p.update(identity_hits=1, identity_dials=255, hits=1, dials=255)
    with pytest.raises(ValueError):
        study.study.accounting(a, False)

def test_ephemeral_identity_directory_and_arm_binary_are_disjoint(study, tmp_path):
    import io
    import tarfile

    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "identity").write_bytes(b"demo")
    (tmp_path / "caddy").write_bytes(b"demo")
    digest = study.runner.stage.sha(tmp_path / "caddy")
    inputs = dict(caddy=digest, builds={"identity": {"sha256": digest}}, scripts={}, archive={})
    data, _ = study.inputs.payload(tmp_path, inputs)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as files:
        assert sorted(files.getnames()) == [
            "bin/identity", "caddy", "identity/ca.pem", "identity/server.key", "identity/server.pem"]
        assert files.getmember("bin/identity").mode == 0o700
        assert files.getmember("identity/server.key").mode == 0o600
