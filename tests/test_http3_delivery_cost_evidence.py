"""CPU stacks are diagnostics. Require all counted work and reject raw data."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/edge-cost"
PINS = (
    ("plan.json.gz", "8d89415a6d59035a658d3e3fb89b900b2e9d8bd5a777e60e1787c3507ffae613"),
    ("block-01.json.gz", "2985a078b284e0ae0501ff1f5290a900043c9ff457124d3c949909ecd0ace356"),
    ("block-02.json.gz", "6cdbbcd194290290892b6cfe7b0d527d49dfa518bbeb2f08d8bcc7cbbdc641f6"),
    ("block-03.json.gz", "0d2184d64c94e3c0cbf980fbcf68c0ce81295c71ce2a3ec66955ea1b1e7c3901"),
    ("block-04.json.gz", "013dbd23c476ec95ef87aa6819aa2d486f9195b2089af73962bc819fd4b3a9e2"),
    ("block-05.json.gz", "649c8b24725cdb30501b939a2dc86533c47e75773535fa6b3f48d3e7c2ee4ee3"),
    ("block-06.json.gz", "e2b0776b5855d067991abd0ab5a2f50731c9e3394e73b43b14aac493879446fd"),
    ("block-07.json.gz", "f2c4d3f0fd9f685ee3fafff4f263b5711b1c847fd1b4369d7e4792e878ed804d"),
    ("block-08.json.gz", "68c7879fa092e80d744f307419f6d1afae5c4eb509d74190f2d494efb2fe8a1f"),
    ("block-09.json.gz", "600198170c08a76983856862da3a156da790a2633e095d7f33e4143f073572e8"),
    ("block-10.json.gz", "0060364eff514e3a31442361b8a72d4454b814de8991ccba2f384bff42f89660"),
    ("block-11.json.gz", "06ce587b1b7e7db93111bc1b6a57735201cb842404df145732846c88a02d792a"),
    ("block-12.json.gz", "86e3699bce72975efb543df7728c7bf7559643d12a53924f70ca9a8af7be2ed3"),
    ("block-13.json.gz", "9e8bff49a8de465b000ce07d8c5bff0f4b30ee89f9c1b5a4c064e922e3a264a2"),
    ("block-14.json.gz", "b562c8267b18fb1b1d82eadd8abcc3ea54a2c6283fbe8fa3e447e50d90457197"),
    ("block-15.json.gz", "b096211366db8d60d7993cece890514b526ee9bf1803617d7b796889e1a1d1a0"),
    ("block-16.json.gz", "b9d465761073b3f324051c2dab1558c34c6d86f8eef835cf12f11eefe078168d"),
    ("block-17.json.gz", "e93382df2654b4bc67610bc62e2ff98e3ca626f317b59198916561bf17f06cab"),
    ("block-18.json.gz", "f797a9ba584ae6326fe63ef215b155b3cd59ee61374adb838fa9ebac83d9e612"),
    ("block-19.json.gz", "506a6de9c3b977539d9511c18cfc5665b6c35f36884097dda5c108f2ea092e68"),
    ("block-20.json.gz", "ce21f7c02eb753b30499667d5232072be34d5193dba03a7f64c5ac79204768fe"),
    ("block-21.json.gz", "c8e765ffbebce0b25086650f37ab3b878a1e4cd24a1d0a924a9c5a726083a3d6"),
    ("block-22.json.gz", "7bc76c12ccc36fbb7d3b23a2506b2490e379e0ee700284f84909906cfed822ae"),
    ("block-23.json.gz", "04627178360257e6263769308df480f2a6f141b3c9cff717233b57d2a8e17acb"),
    ("block-24.json.gz", "cd4bc8aa85e184e69229635e98aea1e9098eaf89cf21d352b205d0d7196447f2"),
    ("block-25.json.gz", "9ebd0f069bbcde66f558ce6b3d77d2475059beace0d2e742e3acfbc144228b0a"),
    ("block-26.json.gz", "8a3f9ab4d12904a17e32040d7d9a0763ed1600312410d05ea4c4fdb97ffe9cb1"),
    ("block-27.json.gz", "846fd05e88b0439830770299b7aa00c76299e2d454c71f50dea753b804a81c5d"),
    ("block-28.json.gz", "288772da8a11d57066041831ee82e72e31ead647f7c1ace0abbb9f82aa17e02d"),
    ("block-29.json.gz", "6a130fc6b0a5bce2f197d77af4ae93b5d9dc69c886198dd73ef6532ebdf69ea0"),
    ("block-30.json.gz", "d82e6614ff10cd7bdfc75f9998ecfa6e5ae4098567c5d19f6f8dfb6ea3fcf41a"),
    ("summary.json.gz", "768e9dda22dff8655b6bd0ba3baafb1794e78d753164423094457260ce66fa42"),
)


@pytest.fixture
def run(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_delivery_cost
    return run_http3_delivery_cost


def test_private_profile_replays_without_sharing_symbols(run):
    assert {p.name for p in TRIAL.iterdir()} == {n for n, _ in PINS}
    for file, digest in PINS:
        assert hashlib.sha256((TRIAL / file).read_bytes()).hexdigest() == digest
    plan = run.ref.load(TRIAL / "plan.json.gz")
    assert plan["environment"]["source"] == "a26fd873872fb250d37cb4d31feec8e206fbba3f"
    saved = run.ref.load(TRIAL / "summary.json.gz")
    assert saved == run.replay(TRIAL)
    assert saved["successes"] == 79872 and saved["primes"] == 72
    assert saved["probe"] == {"successes": 192, "primes": 24}
    assert len(saved["groups"]) == 12 and saved["timing_credit"] is saved["go_default"] is False
    assert saved["release"] == "BLOCKED"
    for spec in plan["schedule"]:
        row = run.ref.load(TRIAL / f"block-{spec['number']:02d}.json.gz")
        p = row["profile"]
        assert set(p) == {"histogram", "counts", "sha256"}
        assert all(type(x) is int for mask in p["histogram"] for x in mask)


def test_private_profile_never_accepts_unverified_delivery_or_counts(run):
    plan = run.ref.load(TRIAL / "plan.json.gz")
    original = run.ref.load(TRIAL / "block-07.json.gz")
    spec = plan["schedule"][6]
    for k, value in (("release", "PASS"), ("timing_credit", True), ("groups", []), ("rules", "a" * 64)):
        with pytest.raises(ValueError):
            run.check_plan(dict(plan, **{k: value}))
    for k, bad in (("alpn", "h3"), ("expected_sha256", "bad"), ("errors", 1)):
        row = copy.deepcopy(original)
        row["arm"]["cells"][0][k] = bad
        with pytest.raises(ValueError):
            run.observation(row, plan, spec)
    row = copy.deepcopy(original)
    row["arm"]["workers"]["completed"] -= 1
    with pytest.raises(ValueError):
        run.observation(row, plan, spec)
    row = copy.deepcopy(original)
    row["profile"]["histogram"][0][1] += 1
    with pytest.raises(ValueError):
        run.observation(row, plan, spec)
    row = copy.deepcopy(original)
    row["profile"]["untrusted"] = "unexportable"
    with pytest.raises(ValueError):
        run.observation(row, plan, spec)
