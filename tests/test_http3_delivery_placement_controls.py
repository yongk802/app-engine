"""Pin and reconstruct the separate four-stack CPU placement comparison."""
from hashlib import sha256
from pathlib import Path
from statistics import median

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "benchmarks/results/http3-static-delivery/linux-placement-controls"
PINS = (
    ("plan.json.gz", "4be6e1b6096f16f85503a353f119316814191f56cc09c48ccde0c8c1bb7c52bf"),
    ("block-01.json.gz", "82de028a86aabb684681500e43b4a1fe9905ce90db0c4f79a9984b80efac15bb"),
    ("block-02.json.gz", "9948ccfa308184b76794ea65649ab75ec9ac3f9f550adb96baebfab5978bdead"),
    ("block-03.json.gz", "bbf1e3b2d097505635354a0fc7fa6078245f4cd3b4426d13694b133013b070b2"),
    ("block-04.json.gz", "fbd911813e0820f9735d0067e24beb984efa6c89f65a8a5f13d3801c557330e3"),
    ("block-05.json.gz", "28d358792794df2f8f6c19e3d16ba352b0b4f795a26d60f2fba27986e6b8efa3"),
    ("block-06.json.gz", "a6820e64751864d7320d621fe0d5209a4ece2b0ee879c962a097df3c90323d21"),
    ("summary.json.gz", "a62ab1b15d7939d9bd20cafaebbc3040b015c73d930f3a47d8ebf19de5380862"),
)


def test_paired_proxy_observations(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_placement as audit

    assert {p.name for p in DIRECTORY.iterdir()} == {name for name, _ in PINS}
    for filename, expected in PINS:
        assert sha256((DIRECTORY / filename).read_bytes()).hexdigest() == expected
    plan = audit.ref.load(DIRECTORY / "plan.json.gz")
    assert plan["base"]["inputs"]["source"] == "8bc677b55ce19bf37bd01b9eeedcd6eebd1fafbd"
    assert plan["schema"] == audit.CONTROLS
    series = audit.replay(DIRECTORY)
    assert series == audit.ref.load(DIRECTORY / "summary.json.gz")
    assert audit.ref.digest(series) == "265779aa4b605957050d6b59f0082039068db3684adc65bc24cc6fe4bb82ae0d"
    assert series["go_default"] is False and series["release"] == "BLOCKED"
    assert series["successes"] == 6400 and series["primes"] == 128
    assert len(series["blocks"]) == 4
    assert set(series["comparisons"]) == {"split/shared", "split/nginx", "shared/nginx", "split/caddy", "shared/caddy"}
    for values in series["comparisons"].values():
        for metrics in values.values():
            assert all(len(m["ratios"]) == 4 for m in metrics.values())
    # Check the reported remaining CPU budget from each paired block.
    edge_cuts, stack_cuts = [], []
    for row in series["blocks"]:
        candidate = row["arms"]["split"]["file_download"]
        baseline = row["arms"]["nginx"]["file_download"]
        budget = 1.10 * baseline["cpu"]
        assert candidate["engine_cpu"] < baseline["engine_cpu"]
        assert candidate["edge_cpu"] > budget
        overage = candidate["cpu"] - budget
        edge_cuts.append(overage / candidate["edge_cpu"])
        stack_cuts.append(overage / candidate["cpu"])
    assert round(100 * median(edge_cuts), 1) == 71.2
    assert round(100 * median(stack_cuts), 1) == 55.8

    with pytest.raises(ValueError):
        audit.check_plan(plan | {"schema": audit.SCHEMA})
    block = audit.ref.load(DIRECTORY / "block-01.json.gz")
    arm = block["arms"][0]
    item = plan["schedule"][0]
    audit.check_arm(arm, "nginx", plan["base"], item, None)
    with pytest.raises(ValueError):
        audit.check_arm(arm | {"result": arm["result"] | {"placement": {}}}, "nginx", plan["base"], item, None)
