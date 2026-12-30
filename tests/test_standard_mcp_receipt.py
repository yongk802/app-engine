"""Published live reference only. Never infer behavior for a subsequent build."""
import hashlib
import json
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1] / 'benchmarks/results/2026-12-30-readiness'
SOURCE = '2fe2d9229d4054a558973af170b0bb1b881f0ade'


def read(name, digest, source):
    path = BASE / name
    assert not path.is_symlink()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    data = json.loads(path.read_bytes())
    assert data['source'] == source
    return data


@pytest.mark.parametrize("source,transcript,suite,count", [
    (SOURCE, ("mcp-macos-arm64.json", "633533efadb7254ca8a9dc30f8a56296f3a8f0e87e3e946cf60c2365b17db3bc"),
     ("focused-macos-arm64.json", "02b602912fc90e9ea4ab91c37cb35fd03c0fb0de92f11bb12797444d9b094641"), 438),
    ("60731af230feb3bcbc82aa1994a3aac3d877a509",
     ("mcp-60731af.json", "8f563887c371478d6e77b98ce18f53f37c9b2f6a13c42dc6ed9d85f4de731919"),
     ("integrated-60731af.json", "21e5a69c5f9ef4b8e064499d0a412bbd644d1378e31a4ac6020c065853229aee"), 566),
])
def test_frozen_mcp_transcript_covers_every_path_and_effect(source, transcript, suite, count):
    data = read(*transcript, source)
    focused = read(*suite, source)
    assert focused['unchanged_source'] and focused['result'].startswith(f'{count} passed')
    verify_mcp(data, source)


def test_mcp_on_staged_go_edge():
    source = 'e9502dd0d6167bb3336f3373a328b7415c17e69c'
    data = read('mcp-e9502dd.json', '07f0daa62e167ce57570a3547d6024ec06c87fdaefa5d18d3a38c1b8e489c513', source)
    assert data['edge']['sha256'] == '091b381ef3a4af4ee60feb85c6af96c40d50033162b0bc5c473a1f49d9f016c1'
    verify_mcp(data, source)


def verify_mcp(data, source):
    assert data['edge']['revision'] == source and data['status'] == 'PASS'
    assert data['go_enabled_by_default'] is False
    cases = data['cases']
    public = cases['public_role']
    assert public['controls'] == {'missing_mtls': 400, 'wrong_role': 403, 'no_bearer': 401,
                                   'browser_h3_without_session': 401}
    lanes = [('1.1', public['dedicated'])]
    for name, protocols in (('incumbent', {'1.1'}), ('go-lab', {'1.1', '2', '3'})):
        group = cases[name]
        assert group['ports_released'] and set(group['lanes']) == protocols and group['revoked'] == 401
        for protocol, lane in group['lanes'].items():
            sdk = lane['sdk']
            assert sdk['protocol'] == '2025-11-25' and sdk['session'] == 'stateless'
            assert sdk['read'] == 'allowed' and sdk['write'] == 'denied'
            assert [r['status'] for r in sdk['exchanges'] if r['method'] == 'POST'] == [200, 202, 200, 200, 200]
            assert all(r['protocol'] == protocol for r in sdk['exchanges'])
            lanes.append((protocol, lane))
    for protocol, lane in lanes:
        assert [r['version'] for r in lane['versions']] == ['2025-11-25', '2025-06-18', '2025-03-26']
        assert lane['controls'] == {'missing_bearer': 401, 'wrong_origin': 403, 'unknown_version': 400,
                                    'get': 405, 'delete': 405}
        for row in lane['versions']:
            assert row['observed_http'] == protocol and row['ids_checked'] and row['effects'] == 1
            assert [s['step'] for s in row['steps'] if s['effects']] == ['invoke', 'batch']
            assert row['batch_events'] == (2 if row['version'] == '2025-03-26' else 0)
    assert public['ports_released'] and sum(lane['effects'] for _, lane in lanes) == 15
