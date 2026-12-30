"""Published microprofiles retain identical state in timing and allocation passes."""
import hashlib
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"


def receipt(name, sha):
    path = ROOT / f"observer-{name}-929009d.json"
    assert not path.is_symlink()
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == sha
    return json.loads(raw)


def test_measured_observer_pairs_and_state():
    cpu = receipt("cpu", "1dc1a284b5d1f055040e7a13e87f17f6cba418d822f8dad88a383c7f58bd65c9")
    suite = receipt("tests", "7ae2aa2442dadf5e302181edc2e2263e9c1b104e98cee36638878788428b1f7f")
    assert suite["source"] == cpu["source"] == "929009dd934dc02292fd53919238b19abf6e66f0"
    assert cpu["clean_source"] and suite["unchanged_source"] and suite["result"].startswith("67 passed")
    profile = cpu["measurements"]
    assert (profile["pairs"], profile["cycles"], len(profile["trials"])) == (10, 20, 60)
    for case, expected in (("stream", 0.3002), ("tls", 0.8811), ("tls_idle", 0.3993)):
        items = [row for row in profile["trials"] if row["case"] == case]
        variant = case.split("_")[0]
        assert len({r["state_sha256"] for r in items}) == len({r["allocation_state_sha256"] for r in items}) == 1
        assert all(r["observations"] == 20 * r["allocation_observations"] > 0 for r in items)
        ratios = []
        for n in range(1, 11):
            rows = [r for r in items if r["pair"] == n]
            assert [r["variant"] for r in rows] == (["control", variant] if n % 2 else [variant, "control"])
            times = {r["variant"]: r["cpu_ns"] for r in rows}
            ratios.append(times[variant] / times["control"])
        assert round(median(ratios), 4) == expected
