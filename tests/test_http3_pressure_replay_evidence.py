"""Keep compiler-specific measurements separate from historical replay."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"
VERIFIER = "b7d1761f04cecdb2d4a5aed4380f4981327a569e"
PINS = {
    "p04-replay-b7d1761.json": "c9b084347a3bfad7e78e384af687aefcf9454c117a51f9b005979225dbfee38d",
}


def checked(name):
    data = (RESULTS / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == PINS[name]
    return json.loads(data)


def test_historical_replay_kept_the_original_verdict_and_all_bytes():
    row = checked("p04-replay-b7d1761.json")
    path = "benchmarks/results/2026-12-29-http3-p04-upload/p04.json"
    assert row["source"] == VERIFIER and row["historical_file"] == path
    expected = (ROOT / path).read_bytes()
    assert row["scope"] == "offline historical replay only"
    assert row["observed_bytes"] == row["archived_bytes"] == len(expected)
    assert row["observed_sha256"] == row["archived_sha256"] == hashlib.sha256(expected).hexdigest()
    assert row["exact_replay"] is True and row["exit"] == 0 and row["status"] == "PASS"
    assert row["go_default"] is False and row["release"] == "BLOCKED"
