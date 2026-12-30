"""Pin the initial environment and every ordered conventional attempt."""
from pathlib import Path
import gzip
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks/results/2026-12-30-readiness"


def test_preserved_registration_replays_the_frozen_protocol_and_cell_order(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import run_http3_static_reference as runner
    raw = (RESULTS / "static-registration-4f448d0.json.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "4d09621fe5b10c88aed1090624a7bc2c25881ee8a21714389aa215c4830f8177"
    data = json.loads(gzip.decompress(raw))
    pins = data["inputs"]
    assert data == runner.registration(pins)
    assert pins["runner"] == "4f448d0047cd76d6ec53e9a7f930f4c7dada0b84"
    assert pins["client"] == {"source": "d59a5740bda2eeb46237f9e8d81dc552dac130b9",
                              "sha256": "c774b5610fc2b5b39d85247d0467a914fb5fab8a594041aa2439fca43c914b20", "gomaxprocs": 4}
    assert pins["gates"] == runner.GATES
    assert pins["go"] == "go1.27.5"
    assert pins["reference"] == "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
    assert pins["edge_source"] == "e9502dd0d6167bb3336f3373a328b7415c17e69c"
    assert pins["proof_sha256"] == "c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc"
    for name, expected in runner.GATES.items():
        assert hashlib.sha256((ROOT / "docs/transport" / name).read_bytes()).hexdigest() == expected
    package = RESULTS / "package-e9502dd.json"
    assert hashlib.sha256(package.read_bytes()).hexdigest() == pins["proof_sha256"]
    proof = json.loads(package.read_bytes())
    assert proof["edges"]["darwin-arm64"]["sha256"] == pins["edge_sha256"]
    assert proof["nginx_sha256"] == pins["nginx"]["sha256"]
    assert proof["libraries"]["nginx"] == pins["nginx"]["libraries"]
