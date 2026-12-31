"""Verify the saved placement study from its original measurements."""
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "benchmarks/results/http3-static-delivery/linux-cpu-placement"
PINS = (
    ("plan.json.gz", "8f53858c7551fc273c4d95b166bff61f6201d7331ebd09f648c507029725a8db"),
    ("block-01.json.gz", "566dbed511aad59728b712603f01ea3eccb4e9cc12ceafcd758af75ee844db4b"),
    ("block-02.json.gz", "96f04b7327d85252e6cded13f7b6f58881b3057c46638870a9aac76692d63efb"),
    ("block-03.json.gz", "dad4780acd493436eca7893eb48ada7407e450bfabaf395b92a3f2371ff50b8c"),
    ("block-04.json.gz", "f67b1e450f91012c6b4b3591350b72ee53b099900503c932a0cb29b4f6d97c09"),
    ("block-05.json.gz", "9125c90db306273a29f23db7e309b114809ab4c0bda6c2b0b769bbfe26eaf160"),
    ("block-06.json.gz", "b9a7a8e67cc32e8b889c16b9c5596da148616ea4136493237b7ea7f363267b62"),
    ("block-07.json.gz", "412bfa60c1296809224c26a8078ab6fa828e80ad788b958db5d6c320d6ad64e9"),
    ("block-08.json.gz", "1975962a6711a59da925519760e45c41446d99c1b67559d2f81e32b545acf4af"),
    ("block-09.json.gz", "df763d321311d762894c2652de728253970d9197b090e6d037097a00e77e4ac5"),
    ("block-10.json.gz", "556eb51bcf0da1b4287fd127a62df080cfdb8c3c383cbfa23f9966451d68ff32"),
    ("block-11.json.gz", "7f68a9b7ff60387716878f04da9574ccdaad34f80172590f417d49254ab738fb"),
    ("block-12.json.gz", "d88074183171be7f1380fda6c0d87c30356dc35824b76d069fb93f3b33696a6f"),
    ("block-13.json.gz", "bb0f833c9c71218539340b893f109c5884946c03b481e94555f17d6ebfe92a5d"),
    ("block-14.json.gz", "f7865662fa2b199518c40d717b3c996d0df6cb59364715d91f397b150ab98ce6"),
    ("block-15.json.gz", "ea16c388a68744313b1d6b1b7a62239ec36782a1d88c8692308a67319a628ed7"),
    ("block-16.json.gz", "ab83437b4ae8d3c65c9f57eb8bbb50d3d413aa7f3d9b3c2110afe10f8edd0780"),
    ("block-17.json.gz", "252234159c9629a6a07abf245c7ac297d1f0918e8cc7cbd5556aca81e45143cf"),
    ("block-18.json.gz", "6c3fd4ce73d3d226334486dde6ca5edfeed599a8d745450a68075e4366a0cd3c"),
    ("summary.json.gz", "698e4f948f8b1073bedfb72f01e28090d7f27f4e2031ca4e1d1220b24ac765bb"),
)


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_placement
    return http3_delivery_placement


def test_measured_native_pairs(audit):
    assert {p.name for p in DIRECTORY.iterdir()} == {name for name, _ in PINS}
    for filename, expected in PINS:
        assert sha256((DIRECTORY / filename).read_bytes()).hexdigest() == expected
    plan = audit.ref.load(DIRECTORY / "plan.json.gz")
    assert plan["base"]["inputs"]["source"] == "85984acc4b745d65d8baaecf52aed27ce36e3209"
    assert plan["schema"] == audit.SCHEMA
    series = audit.replay(DIRECTORY)
    assert series == audit.ref.load(DIRECTORY / "summary.json.gz")
    assert audit.ref.digest(series) == "00f3a854b625aa4601d778dc537fb519fb34971214edce2f176effe2b5ac09ef"
    assert series["go_default"] is False and series["release"] == "BLOCKED"
    assert series["successes"] == 12800 and series["primes"] == 256
    assert len(series["blocks"]) == 16
    assert set(series["comparisons"]) == {"split/shared"}
    for metrics in series["comparisons"]["split/shared"].values():
        assert all(len(m["ratios"]) == 16 for m in metrics.values())
    with pytest.raises(ValueError):
        audit.check_plan(plan | {"schedule": plan["schedule"][:-1]})
    arm = audit.ref.load(DIRECTORY / "block-01.json.gz")["arms"][0]
    item = plan["schedule"][0]
    audit.check_arm(arm, "shared", plan["base"], item, None)
    for patch in ({"variant": "split"}, {"binary": plan["base"]["inputs"]["builds"]["auto"]["sha256"]},
                  {"observation": {}}, {"result": arm["result"] | {"placement": {"mode": "shared"}}}):
        with pytest.raises(ValueError):
            audit.check_arm(arm | patch, "shared", plan["base"], item, None)
