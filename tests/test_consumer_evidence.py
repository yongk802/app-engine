"""Frozen independent consumer builds and POSIX runs only."""
import hashlib
import json
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1] / "benchmarks/results/2026-12-30-readiness"


def read(name, sha):
    path = BASE / name
    assert not path.is_symlink()
    content = path.read_bytes()
    assert hashlib.sha256(content).hexdigest() == sha
    return json.loads(content)


@pytest.mark.parametrize("revision,tests,count,report", [
    ("2a227bf86fb0c5961949ec80070102843de3324a",
     "4e04e3602d556e02b935491e3cb97b38224fa663332f4174fbe1d97f03720fa7", 3,
     "e778de364e9cb2208b61e6495224dceafe73d92b830c5b9ef3b67f1e5f9490db"),
    ("7b413424441f00811da590eb929c968f5c0dc42e",
     "f5599356c5436bb2569e0f4fb69ac0714dde4fe30c3580c9a0dc640b35d9292e", 4,
     "412929ce94df3a8dd331b0f7f09a51470c75b01cddce3895dd981dda0312ea76"),
])
def test_clean_build_and_cancellation(revision, tests, count, report):
    run = read(f"consumer-{revision[:7]}.json", report)
    suite = read(f"consumer-tests-{revision[:7]}.json", tests)
    assert run["source"] == suite["source"] == revision
    assert run["clean_source"] and run["repeated_build_equal"] and suite["unchanged_source"]
    assert suite["result"].startswith(f"{count} passed")
    assert run["build"]["status"] == "BUILT" and run["test_id"] == "Q-L02"
    assert [item["python"] for item in run["runs"]] == ["3.12.15", "3.15.2"]
    for item in run["runs"]:
        assert item["status"] == "PASS" and item["artifact_sha256"] == run["build"]["artifact_sha256"]
        assert item["interface"] == "1.0" and item["ipc"] == "unix"
        assert item["distinct_correlated_ids"] == len(item["exchanges"]) == 5
        assert item["cancelled_producers"] == item["cleanups"] == 1
        assert item["remaining_connections"] == item["remaining_server_tasks"] == 0
        assert item["context"]["duplicate"] == "refused_before_dispatch"
