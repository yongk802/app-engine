"""Recheck all observed overflow and ordinary-reader outcomes and costs."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks/results/http3-static-delivery/mac-overflow-confirmation"
SOURCE = "b3be1f81d45e2dcd4ccdf24dc742e6c5f96cea01"
PINS = [
    ("plan.json.gz", "864af65bfc80885d3590d07904aa9c88e303666094f404d39cb620812f31b3f5"),
    ("block-01.json.gz", "fd7b3df70e463bf408e26240e24d826870b1660630d0d3003534a5374aa61fef"),
    ("block-02.json.gz", "ebc42d9fefdeffb90143ccb51c0d2fd70844b891e6b931523de40e710b37e2a0"),
    ("block-03.json.gz", "3e988f36b95e58be2faf2e3380ac40b745340d258389bfeecf35b92ddebe079c"),
    ("block-04.json.gz", "8a7fa4c346145025b99d0102d86f5ad16e37c38ae73d2b30d7967528f4ffd123"),
    ("block-05.json.gz", "a59bcfebd3064f7fe29e1c303cfb5f0c016db52cb87d51b19314c6385dc4a238"),
    ("block-06.json.gz", "3676ebd8b16a1c3e73dbd8cc7801b4921c6667cf444943084387c62399e1ff73"),
    ("block-07.json.gz", "a0f0810b468af7396d3d96ec5aa0f3f4c79d6d41085a0505445d9070b5eccf9d"),
    ("block-08.json.gz", "fb0b39bc6a8f933efad22f80d20f391d3155035ee70746f7c1eafb56717019d6"),
    ("block-09.json.gz", "a2c7635853e86c18680cdc8633c89a61c90a17e22be423361bf671a365c09aed"),
    ("block-10.json.gz", "9fabe65de570809eb7879a77b23c0a193eed851f87ce54ed1a2d8dd5c92daab4"),
    ("block-11.json.gz", "a104849afe16014b88b6c3de0901a2d6dd9bc01295a2db8db009adee1b49b8ca"),
    ("block-12.json.gz", "fd082bb00f91422ea52931d11a32249b70c041f30b4ad308347fb88300af72ba"),
    ("block-13.json.gz", "ae32e2065c09ec0b3f7e2322ee83cbbcae4d1346e33b6cdc968e0277420c162c"),
    ("block-14.json.gz", "d86467a7fd2c71933edd500a046b70d467b0ad776b9d0ccea2f8061cd3955e1a"),
    ("block-15.json.gz", "89546dfa3cd60fbeb4499c0b425114bb854f3659c193f458799b9e62bedfc4fa"),
    ("block-16.json.gz", "8c817664bbf4444dda8e708a945351a5d422c4f5685efdaf78b12d96638f760c"),
    ("block-17.json.gz", "f9abadb5ea475f145b85bf271b14419564a9ab6a3aa242f846f150d18a6807a2"),
    ("block-18.json.gz", "9275849c45d02f1e13390822bff0c833c7fd0b2a99ac8b31958b56d3f902da98"),
    ("block-19.json.gz", "bc83b0bd0e6dd14118441747b0325e60619f3263ead604c9e0fad32c474bcf6d"),
    ("block-20.json.gz", "5ffcfb1210e34de94eaa63575be14efc9f2cc9dcfb435412f80bee89bc298684"),
    ("summary.json.gz", "049a3ad4adf173c7ac93193619f3c9a0a17d01ed52531df100c819ff3ed98113"),
    ("probe-warm.json.gz", "3ca9b018dd0587b1f3f11fcc614b2f5da6778daff56d14bdedd5bb7fc360feb4"),
    ("load.json.gz", "8ed505d9794ae211ae38f2a72283c426e065c654621e01aebf22112550de9a5f"),
]


@pytest.fixture
def experiment(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_checked_overflow
    return run_http3_checked_overflow


def test_confirmation_replays_checked_and_original_archives(experiment):
    assert {p.name for p in FOLDER.glob("*.json.gz")} == {name for name, _ in PINS}
    for name, digest in PINS:
        assert hashlib.sha256((FOLDER / name).read_bytes()).hexdigest() == digest
    observer = experiment.ref.load(FOLDER / "load.json.gz")
    assert observer["cores"] == 16 and observer["step_ns"] == 15_000_000_000
    assert observer["samples"] and all(len(sample) == 5 and min(sample) >= 0 for sample in observer["samples"])
    plan = experiment.ref.load(FOLDER / "plan.json.gz")
    assert plan["schema"] == experiment.CONFIRM_SCHEMA
    assert plan["environment"]["source"] == SOURCE
    result = experiment.replay(FOLDER)
    assert result == experiment.ref.load(FOLDER / "summary.json.gz")
    assert result["release"] == "BLOCKED" and result["go_default"] is False and result["complete"]
    assert result["successes"] == 245760 and result["primes"] == 3840
    assert result["probe"] == {"successes": 384, "primes": 192}
    pair = result["comparisons"]["checked/ordinary"]
    assert len(pair) == 6 and len(result["blocks"]) == 20
    for key, metrics in pair.items():
        assert set(metrics) == {"throughput", "cpu", "first_p95", "first_p99", "p95", "p99"}
        for name, effect in metrics.items():
            expected = [b["arms"]["checked"][key][name] / b["arms"]["ordinary"][key][name]
                        for b in result["blocks"]]
            assert effect["ratios"] == expected


def test_no_credit_for_unaccounted_or_incomplete_delivery(experiment):
    plan = experiment.ref.load(FOLDER / "plan.json.gz")
    spec = plan["schedule"][1]
    block = experiment.ref.load(FOLDER / "block-01.json.gz")
    for patch in ({"shared_active": 1}, {"shared_peak": 0}, {"shared_completed": 0},
                  {"shared_refused": 1}, {"shared_failed": 1}, {"fallback": 0}, {"failed": 1}):
        changed = copy.deepcopy(block)
        arm = next(a for a in changed["arms"] if a["treatment"] == "checked")
        arm["workers"].update(patch)
        with pytest.raises(ValueError):
            experiment.observation(changed, spec, plan)
    for key in ("issued", "successes", "p99_ns"):
        changed = copy.deepcopy(block)
        changed["arms"][0]["cells"][0][key] -= 1
        with pytest.raises(ValueError):
            experiment.observation(changed, spec, plan)
    changed = copy.deepcopy(block)
    arm = next(a for a in changed["arms"] if a["treatment"] == "checked")
    for k in experiment.study.SHARED:
        del arm["workers"][k]
    with pytest.raises(ValueError):
        experiment.observation(changed, spec, plan)
    for fields in ({"earlier": SOURCE}, {"release": "PASS"}, {"advertise": True},
                   {"archives": dict.fromkeys(plan["archives"], plan["archives"]["ordinary"])}):
        with pytest.raises(ValueError):
            experiment.check_plan(plan | fields)
