"""Published live reference only. Never infer behavior for a subsequent build."""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / 'benchmarks/results/2026-12-30-readiness'
SOURCE = '2fe2d9229d4054a558973af170b0bb1b881f0ade'


def read(name, digest):
    path = BASE / name
    assert not path.is_symlink()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    data = json.loads(path.read_bytes())
    assert data['source'] == SOURCE
    return data


def test_frozen_mcp_transcript_covers_every_path_and_effect():
    data = read('mcp-macos-arm64.json', '633533efadb7254ca8a9dc30f8a56296f3a8f0e87e3e946cf60c2365b17db3bc')
    focused = read('focused-macos-arm64.json', '02b602912fc90e9ea4ab91c37cb35fd03c0fb0de92f11bb12797444d9b094641')
    assert focused['unchanged_source'] and focused['result'].startswith('438 passed')
    assert data['edge']['revision'] == SOURCE and data['status'] == 'PASS'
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
