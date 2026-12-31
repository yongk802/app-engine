"""Digest pins, independent replay and invalidation of the sealed H3 evidence."""
import copy
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "benchmarks/results/http3-static-delivery/linux-probe-2"
TRIAL = ROOT / "benchmarks/results/http3-static-delivery/linux-timing-2"
PROBE_PINS = (
    ("plan.json.gz", "5766ccf0618b8a89daa368851e63a294186ad1b49baf286030125e706102d8bf"),
    ("block-01.json.gz", "6c956cdd6b4a6df6859269ff37604dd679aafa659daabf690c99c5a1f459eb79"),
)
PINS = (
    ("plan.json.gz", "28ccb0e1f9e67e970d84ae54b25b5fc48f676b586969e86f715eef4cbdd0f41e"),
    ("block-01.json.gz", "c61e5450143e01f841339234fc8c39fe2a1d8f94acb546d3896a368680dff8e0"),
    ("block-02.json.gz", "eb208c444e8a8d7f7df5cfe1400e656b5043ecc42d069d3d6a2830bc5b28514d"),
    ("block-03.json.gz", "03121b4ba5d9b73d7981b0f88f2fc59c1f2e9e9ab8877c513c7680ea046ecad5"),
    ("block-04.json.gz", "e4cca637b443dc761a491f1d325e9967f197d1332ed17fabbc8346bd87fbb7a7"),
    ("block-05.json.gz", "294bcc9168318386c4b57fa8eed1dd244c5a28b0bc3ee975c2b672cfef29588a"),
    ("block-06.json.gz", "208be7610abc889e5364e4726fc33aed49bfe5b1678354e3b2c4eb8098754fb8"),
    ("block-07.json.gz", "dea50df337e3bfea6d2c7f95d469ffa589c8c860212cf60edb58248d49209ca3"),
    ("block-08.json.gz", "d31a27ff602c7cf08ea55c812c76805bec340c25dec3ef97fb76614b0f9bd323"),
    ("block-09.json.gz", "44c03e79aa98251efbad92126a6c6b17467e72cf2975e67b0fc0274d984f68ae"),
    ("block-10.json.gz", "b40d54ccad204573b584525ad2e87e447bbba097956e6a109fe44faa5e7e18c1"),
    ("block-11.json.gz", "2fca74ccbf671c6cabb87f70d45c777b3f3620ded81f40c99cb8044194ca9a41"),
    ("block-12.json.gz", "1635a55c00b4d4fb9073e477212e366b64254f72f2ae9559a8cd49823b7e5091"),
    ("summary.json.gz", "a01ffb0a7e4a69664ef88eeb9da515e5cac9a75d14ce3e7a2974c54777ff5240"),
)


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_replay
    return http3_delivery_replay


def test_exact_evidence_and_cpu_on_both_processes(study):
    for folder, pins in ((PROBE, PROBE_PINS), (TRIAL, PINS)):
        for file, digest in pins:
            assert hashlib.sha256((folder / file).read_bytes()).hexdigest() == digest
    plan = study.ref.load(TRIAL / "plan.json.gz")
    assert plan["inputs"]["source"] == "dfff94a9338d68ee7ad954fe4b87521ca3371245"
    assert plan["probe"]["block"] == study.ref.digest(study.ref.load(PROBE / "block-01.json.gz"))
    saved = study.ref.load(TRIAL / "summary.json.gz")
    assert study.replay(TRIAL, PROBE) == saved
    assert saved["complete"] and saved["go_default"] is False and saved["release"] == "BLOCKED"
    assert saved["successes"] == saved["expected"] == 55296 and saved["primes"] == 864
    assert saved["probe"] == {"successes": 1152, "primes": 72}
    assert len(saved["comparisons"]) == len(study.PAIRS) == 14


def test_no_credit_for_changed_http_tls_lease_delivery_cpu_or_release(study):
    plan = study.ref.load(TRIAL / "plan.json.gz")
    block = study.ref.load(TRIAL / "block-01.json.gz")
    first = plan["schedule"][0]
    for field, bad in (("http", "HTTP/2.0"), ("alpn", "h2"), ("tls", {}), ("reused", 0),
                       ("issued", 255), ("expected_sha256", "c" * 64), ("bracket_ns", 1), ("p99_ns", 42)):
        changed = copy.deepcopy(block)
        next(a for a in changed["arms"] if a["name"] == "both")["cells"][0][field] = bad
        with pytest.raises(ValueError):
            study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    changed["arms"][0]["cells"][1]["cpu"]["processes"]["engine"]["cpu_ns"] += 100_000_000
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    changed = copy.deepcopy(block)
    next(a for a in changed["arms"] if a["name"] == "both")["counters"]["private_reads"]["hits"] -= 1
    with pytest.raises(ValueError):
        study.observation(changed, first, plan)
    for field, bad in (("go_default", True), ("release", "PASS"), ("mode", "probe")):
        with pytest.raises(ValueError):
            study.check_plan(dict(plan, **{field: bad}))
