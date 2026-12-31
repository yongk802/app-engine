"""Keep failures and clean-up evidence independently of any later measurements."""
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "benchmarks/results/http3-static-delivery"
FIRST = [
    ("plan.json.gz", "726676e5505d7016ebad443351a8c3ebc1ecdb39d04ea04fe03b076b5edc3f3a"),
    ("block-01.json.gz", "239e778b0a24b0549b59fc0bffd53303e8f1be4bd82ef6b34d61e5375f951fdd"),
]


@pytest.fixture
def path(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import http3_delivery_path
    return http3_delivery_path


def stopped(path, folder, pins, revision):
    assert {f.name for f in folder.glob("*.json.gz")} == {filename for filename, _ in pins}
    for filename, pin in pins:
        assert hashlib.sha256((folder / filename).read_bytes()).hexdigest() == pin
    plan = path.ref.load(folder / "plan.json.gz")
    assert plan["inputs"]["source"] == revision and plan["go_default"] is False and plan["release"] == "BLOCKED"
    block = path.ref.load(folder / pins[-1][0])
    assert block["plan"] == path.ref.digest(plan) and block["status"] == "stopped"
    with pytest.raises(ValueError):
        path.observation(block, plan["schedule"][block["number"] - 1], plan)
    return block


def test_first_nginx_failed_prime(path):
    block = stopped(path, BASE / "linux-delivery-path-probe-stopped-1", FIRST,
                    "113b1556c13e73b8adc492b92a9de8c8a565baa1")
    arm, = block["arms"]
    assert arm["name"] == "nginx" and arm["cleanup"] == {"app": "absent", "shape": "absent"}
    assert path.mixed.verify_shape(arm["after"], "nginx_h2", None, path.path.SEEDS[0], True)
    files, metadata = arm["result"]["cells"]
    assert files["successes"] == 32 and files["errors"] == files["prime_errors"] == 0
    assert metadata["prime_errors"] == 1 and metadata["issued"] == 0
    assert [p["status"] for p in metadata["primes"]] == [200, 200, 502, 200]
