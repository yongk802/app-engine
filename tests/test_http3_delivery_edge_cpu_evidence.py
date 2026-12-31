"""Verify the saved compiler study from its original measurements."""
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "benchmarks/results/http3-static-delivery/linux-edge-cpu-native"
PINS = (
    ("plan.json.gz", "ca5d2a089ac21e9bf7645a383ced84ecc9e78bfc04aa8214a4addefbb9ee0474"),
    ("block-01.json.gz", "b39fde3623e0baa01f212b6dee082971d2ce5e1c36a71542d84939b7d9c46ec5"),
    ("block-02.json.gz", "f33ea8fb897c6160560fee99a76a29523a87bf91682671d6b41991fc8a0f3c89"),
    ("block-03.json.gz", "03e0b6eb34859505216dfdcf46c8737f471ffcf0e334500f3b252ae5ca08a9ec"),
    ("block-04.json.gz", "3190d78e39b8d2a3d893fce0252e1e6438fbf6859b863aaf40b2313fe3248eb7"),
    ("block-05.json.gz", "1e066eafe5b5fb7e65e33c2d00d25c1186a7d058b1b6c86544d99186773545a7"),
    ("block-06.json.gz", "5164c4924f6e9fec422771f16dec7788ac7227506734c71f1798c38362890d17"),
    ("block-07.json.gz", "e4c2ff68ecfba395dc32b7eeebdd04ebfbebeb2d495d3eb4077c96ce039dbbfb"),
    ("block-08.json.gz", "7d9bcc49910cb53f4c6df59da842ab220ce652194cf5cd861366000543ed9979"),
    ("block-09.json.gz", "4244cec8f7cef1cf169fadb5ca7266445bc5a485c94506b126eaab2a7d72225c"),
    ("block-10.json.gz", "df3f030b86682c4f63eede08102d2f4b5520c2ed244f3a58eca58e6df67e4188"),
    ("block-11.json.gz", "3c0a993313207a2ceee936295089a89c51dd0d2ced786e615d2549f63a1bd004"),
    ("block-12.json.gz", "2aa67f094edf507edd818f3bf81c8362522fe9f3dca2f3551c1790c436e67cf2"),
    ("block-13.json.gz", "92539daf76527aec2db0e607584e465bc509ebad303a3339100e965cc0d6c054"),
    ("block-14.json.gz", "b603284ddf6c5b15eaa4a8813f818010fe87c8a9bdad4cf06f8af61552fb087f"),
    ("block-15.json.gz", "6dad33e2fe32c280ca2b5e23704ba3c328edfaeedbc975a80ce634b31f5a08b5"),
    ("block-16.json.gz", "683e9914c17a06829eb0e136c7b95713b5780f9a531eb0797e4c5a0dc9a4aacd"),
    ("block-17.json.gz", "0fa0e1fb22e6fc9741f55fcbc58506d32785628f311a8405bf47efacc404f062"),
    ("block-18.json.gz", "68b78717afcd54b1c52e2a289ab1a4250dcd7e670e46deac3eadb93a1e962e8a"),
    ("summary.json.gz", "765fd948a76e1ab62afbe1a46da5ecf3e537106be53057960fba8678be089870"),
    ("build.json.gz", "96b5ca4a913ea7a13bb14d567f1ace56fcd9e50e24a65ea1d9875375e785c688"),
)


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_edge_cpu
    return http3_delivery_edge_cpu


def test_measured_native_pairs(audit):
    assert {p.name for p in DIRECTORY.iterdir()} == {name for name, _ in PINS}
    for filename, expected in PINS:
        assert sha256((DIRECTORY / filename).read_bytes()).hexdigest() == expected
    plan = audit.ref.load(DIRECTORY / "plan.json.gz")
    assert plan["base"]["inputs"]["source"] == "71dfdf3b0efa6d68ed5eb9ff933d7993db0aed3c"
    assert plan["schema"] == audit.NATIVE
    series = audit.replay(DIRECTORY)
    assert series == audit.ref.load(DIRECTORY / "summary.json.gz")
    assert audit.ref.digest(series) == "2b8a97bcb9ff646ea5fd46fa950e830f593836a569f7e36c71cbd04a0f90d0fd"
    assert series["go_default"] is False and series["release"] == "BLOCKED"
    assert series["successes"] == 9600 and series["primes"] == 192
    assert len(series["blocks"]) == 12
    assert set(series["comparisons"]) == {"pgo/one"}
    for metrics in series["comparisons"]["pgo/one"].values():
        assert all(len(m["ratios"]) == 12 for m in metrics.values())
    assert series["preserved"] is False
    probes = [audit.ref.load(DIRECTORY / f"block-{i:02d}.json.gz")["arms"][0]["observation"]
              for i in range(1, 5)]
    assert sum(r["calls"] for r in probes[:2]) == 21826
    assert sum(r["datagrams"] for r in probes[:2]) == 58593
    assert sum(r["no_room"] for r in probes[:2]) == 140
    assert sum(r["rx_8"] for r in probes[:2]) == 25
    assert sum(r["interrupted"] for r in probes[:2]) == 2
    assert sum(r["counts"]["samples"] for r in probes[2:]) == 899
    assert sum(r["counts"]["symbol"] for r in probes[2:]) == 899


def test_training_digests_and_observers_cannot_be_substituted(audit):
    plan = audit.ref.load(DIRECTORY / "plan.json.gz")
    build = audit.ref.load(DIRECTORY / "build.json.gz")
    training = [audit.ref.load(DIRECTORY / f"block-{i:02d}.json.gz") for i in range(1, 5)]
    audit.check_build(build, plan, training)
    for patch in ({"training": build["training"][::-1]}, {"profile": "0" * 64},
                  {"input_profiles": build["input_profiles"][::-1]},
                  {"candidate": build["candidate"] | {"udp_observer": True}},
                  {"candidate": build["candidate"] | {"sha256": plan["observers"]["socket"]["sha256"]}}):
        with pytest.raises(ValueError):
            audit.check_build(build | patch, plan, training)
    with pytest.raises(ValueError):
        audit.check_observer(training[0]["arms"][0], "pgo", 200)
    with pytest.raises(ValueError):
        audit.compare(audit.ref.load(DIRECTORY / "summary.json.gz")["blocks"][:-1], native=True)
