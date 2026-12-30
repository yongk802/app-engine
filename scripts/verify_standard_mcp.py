"""Correlate standard MCP grants with real loopback tool effects on each transport."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import ssl
import subprocess
import sys
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

import httpx

from http3_mcp_lab import clean_output, declared_tool, environment, serving
from http3_mcp_wire import BROWSER, LOCAL, MACHINE, Wire, CheckFailed, exchange_rpc, require
from http3_private_fixture import build, deploy, service
from verify_http3_private_policy import go_build

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / 'scripts/probe_standard_mcp.py'
TOOL = 'app__notes__mark'
READ = 'apps_read_state'
WRITE = 'apps_write_state'
DISCOVER = [READ, WRITE]
MARCH = '2025-03-26'


def request(i, method, **params):
    return {'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params}


def tool(i, name, **arguments):
    return request(i, 'tools/call', name=name, arguments=arguments)


def sdk_probe(python, wire, token, root):
    data = json.dumps({'wire': asdict(wire), 'token': token}).encode()
    child = subprocess.run([python, '-B', SDK], cwd=root, capture_output=True, timeout=40,
                           input=data, env={'HOME': str(root), 'PATH': os.environ['PATH'], 'PYTHONNOUSERSITE': '1'})
    clean_output(child.stdout + child.stderr, [token])
    require(child.returncode == 0, 'independent SDK verification failed')
    result = json.loads(child.stdout)
    require(result['client'] == 'mcp' and result['version'] == '1.30.0' and result['read'] == 'allowed'
            and result['write'] == 'denied' and result['protocol'] == '2025-11-25'
            and {r['protocol'] for r in result['exchanges']} == {wire.protocol}, 'SDK result mismatch')
    return result


def version_probe(wire, version, reader, writer, calls):
    before = len(calls)
    steps = []

    def post(tag, message, token=reader, expected=200):
        result = exchange_rpc(wire, token, message, version, expected)
        steps.append({'step': tag, 'status': expected, 'effects': len(calls) - before})
        return result

    init = request(1, 'initialize', protocolVersion=version, capabilities={},
                   clientInfo={'name': 'loopback-reference', 'version': '1'})
    initialized = post('initialize', init)['result']
    require(initialized['protocolVersion'] == version and initialized['capabilities'] == {'tools': {}},
            'capability or version mismatch')
    post('initialized', {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, expected=202)
    require(post('ping', request(2, 'ping'))['result'] == {}, 'unexpected ping reply')
    listing = post('discover', request('3', 'tools/list'))['result']
    require(sorted(t['name'] for t in listing['tools']) == DISCOVER, 'wrong discovery grant')
    read = post('read', tool(4, READ, app_id='notes'))['result']
    require(not read['isError'] and read['structuredContent']['state'] == {}, 'read failed')
    disallowed = [
        ('different_app', tool(5, READ, app_id='other')),
        ('discovery_only', tool(6, WRITE, app_id='notes', revision=read['structuredContent']['revision'],
                                state={'instruction': 'synthetic-instruction'})),
        ('private_tool', tool(7, TOOL, action='mark')),
    ]
    for tag, item in disallowed:
        denied = post(tag, item)['result']
        require(denied['isError'] and 'outside' in denied['content'][0]['text'], 'missing grant denial')
    require(post('unknown_method', request(8, 'resources/list'))['error']['code'] == -32601,
            'unadvertised resource support')
    require(post('bad_cursor', request(9, 'tools/list', cursor='-1'))['error']['code'] == -32602,
            'cursor control failed')
    require(len(calls) == before, 'a refusal reached the tool')
    require(post('writer_initialize', init, writer)['result']['protocolVersion'] == version, 'writer initialization')
    post('writer_ready', {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, writer, 202)
    visible = post('writer_discover', request(2, 'tools/list'), writer)['result']['tools']
    require([t['name'] for t in visible] == [TOOL], 'incorrect declared tool')
    changed = post('invoke', tool(3, TOOL, action='mark'), writer)['result']
    require(not changed['isError'] and changed['structuredContent'] == {'count': before + 1}
            and len(calls) == before + 1, 'wrong effect count')
    batch = [request(10, 'ping'), request('11', 'tools/list')]
    events = post('batch', batch, expected=200 if version == MARCH else 400)
    if version == MARCH:
        require(events[0]['result'] == {} and events[1]['result'] == listing, 'wrong SSE batch contents')
    return {'version': version, 'observed_http': wire.protocol, 'steps': steps, 'effects': len(calls) - before,
            'ids_checked': True, 'batch_events': 2 if version == MARCH else 0}


def owner_tokens(client, secrets):
    launcher = client.get('/')
    require(launcher.status_code == 200, 'local launcher unavailable')
    found = re.findall(r"'X-App-Engine-Admin':'([A-Za-z0-9_-]+)'", launcher.text)
    require(len(found) == 1, 'fixture admin capability missing')
    secrets.extend(found)
    client.headers['x-app-engine-admin'] = found[0]
    plan_url = '/api/backend-plans/notes'
    plan = client.get(plan_url)
    require(plan.status_code == 200 and client.post(plan_url + '/approve', json=plan.json()).status_code == 200,
            'synthetic backend approval failed')

    def issue(name, execute, discovery):
        issued = client.post('/api/assistant/scoped-keys', json={
            'name': name, 'apps': ['notes'], 'tools': execute, 'discover_tools': discovery,
        })
        require(issued.status_code == 200, 'scoped issuance failed')
        entry = issued.json()
        secrets.extend([entry['key'], entry['id']])
        return entry
    return issue('read', [READ], DISCOVER), issue('act', [TOOL], [TOOL])


def verify_wire(wire, reader, writer, calls):
    rows = [version_probe(wire, version, reader, writer, calls) for version in deploy.MCP_VERSIONS]
    ping = request(1, 'ping')
    controls = {
        'missing_bearer': exchange_rpc(wire, None, ping, MARCH, 401),
        'unknown_version': exchange_rpc(wire, reader, ping, 'invalid', 400),
        'wrong_origin': exchange_rpc(wire, reader, ping, MARCH, 403, extra={'Origin': 'https://example.invalid'}),
        'get': exchange_rpc(wire, reader, None, None, 405, method='GET'),
        'delete': exchange_rpc(wire, reader, None, None, 405, method='DELETE'),
    }
    return {'versions': rows, 'controls': controls, 'effects': sum(r['effects'] for r in rows)}


def local(root, options, edge):
    root.mkdir(mode=0o700)
    port, = deploy.free_ports(1)
    env, ca = environment(root, port, edge)
    base = ('https' if edge else 'http') + f'://{LOCAL}:{port}'
    secrets = []
    output = {}
    with declared_tool(root) as calls, serving(env, root, ROOT, secrets):
        trust = ssl.create_default_context(cafile=ca) if ca else True
        with httpx.Client(base_url=base, verify=trust, trust_env=False, timeout=6) as client:
            reader, writer = owner_tokens(client, secrets)
            for version in (['1.1', '2', '3'] if edge else ['1.1']):
                wire = Wire(options.curl, base + '/api/mcp', version, ca)
                item = verify_wire(wire, reader['key'], writer['key'], calls)
                item['sdk'] = sdk_probe(options.sdk_python, wire, reader['key'], root)
                output[version] = item
            revoked = client.delete('/api/assistant/scoped-keys/' + writer['id'])
            require(revoked.status_code == 204, 'revocation failed')
            final = exchange_rpc(wire, writer['key'], tool(4, TOOL, action='mark'), MARCH, 401)
            require(not (root / 'state/saves/owner/notes.json').exists(), 'denied write persisted')
        require(len(calls) == 3 * len(output), 'wrong number of POST effects')
    clean_output(json.dumps(output).encode(), secrets)
    return {'lanes': output, 'effects': len(calls), 'revoked': final, 'ports_released': True}


def public_role(root, options):
    lab = build(root, deploy.free_ports(4), options.edge, strict=True, udp=True)
    # A public browser session cannot mint an mTLS identity. Provision both
    # fixture grants offline before starting the sole engine state owner.
    sys.path.insert(0, str(ROOT))
    from app_engine.scoped_keys import ScopedKeys

    store = ScopedKeys(root / 'state')
    read = store.create('reader', ['notes'], [READ], discover_tools=DISCOVER)['key']
    mark = store.create('app', ['notes'], [TOOL], discover_tools=[TOOL])['key']
    lab.env['APP_ENGINE_PUBLIC_APPS'] = 'notes'
    secrets = [read, mark, lab.token, lab.env['APP_ENGINE_ADMIN_SECRET'], lab.env['APP_ENGINE_MCP_PROXY_SECRET']]
    machine = Wire(options.curl, f'https://{MACHINE}:{lab.ports[1]}/api/mcp', '1.1',
                   str(lab.bundle / 'atrium/ca.crt'), str(lab.bundle / 'atrium/atrium-client'))
    browser = Wire(options.curl, f'https://{BROWSER}:{lab.ports[0]}/api/mcp', '3', str(lab.ca))
    with declared_tool(root) as calls:
        from app_engine.backend_bindings import binding_fingerprint
        from app_engine.public_origin import Accounts

        manifest = json.loads((root / 'apps/notes/app.json').read_text())
        fingerprint, _ = binding_fingerprint('notes', root / 'apps/notes', manifest['entry_point'])
        Accounts.load(root / 'state').approve_plan(fingerprint)
        with serving(lab.env, root, ROOT, secrets), service(lab, gateway=lab):
            denied = public_controls(machine, browser, lab.bundle, mark)
            require(not calls, 'identity control reached a tool')
            verified = verify_wire(machine, read, mark, calls)
            require(len(calls) == 3 and not (root / 'state/saves/owner/notes.json').exists(), 'unexpected effect')
    result = {'dedicated': verified, 'controls': denied, 'ports_released': True}
    clean_output(json.dumps(result).encode(), secrets)
    return result


def public_controls(machine, browser, bundle, token):
    # Test the actual tool, so application dispatch counts cover role denials.
    forbidden = tool(42, TOOL, action='mark')
    wrong = replace(machine, identity=str(bundle / 'engine/app-engine-client'))
    missing = replace(machine, identity=None)
    return {
        'missing_mtls': exchange_rpc(missing, token, forbidden, MARCH, 400),
        'wrong_role': exchange_rpc(wrong, token, forbidden, MARCH, 403),
        'no_bearer': exchange_rpc(machine, None, forbidden, MARCH, 401),
        'browser_h3_without_session': exchange_rpc(browser, token, forbidden, MARCH, 401),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edge', required=True, type=Path)
    parser.add_argument('--sdk-python', required=True, type=Path)
    parser.add_argument('--curl', required=True)
    options = parser.parse_args()
    require(sys.version_info[:2] == (3, 15) and hasattr(ssl.SSLContext, 'set_groups'), 'need verified Python TLS')
    meta = go_build(options.edge, 'app-engine-http3-edge')
    revision = deploy.command('git', '-C', ROOT, 'rev-parse', 'HEAD')
    require(revision == meta['revision'] and not deploy.command('git', '-C', ROOT, 'status', '--porcelain'),
            'source and Go artifact must be from the same clean revision')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='app-engine-mcp-') as temporary:
        folder = Path(temporary)
        cases = {}
        for lane, edge in [('incumbent', None), ('go-lab', options.edge)]:
            print('Checking', lane, file=sys.stderr, flush=True)
            cases[lane] = local(folder / lane, options, edge)
        print('Checking dedicated mTLS', file=sys.stderr, flush=True)
        cases['public_role'] = public_role(folder / 'public_role', options)
    def normalize(obj):
        return [{k: v for k, v in r.items() if k != 'observed_http'} for r in obj]

    canonical = cases['incumbent']['lanes']['1.1']
    for lane in [*cases['go-lab']['lanes'].values(), cases['public_role']['dedicated']]:
        for key in ('versions', 'controls', 'effects'):
            require((normalize(lane[key]) == normalize(canonical[key])) if key == 'versions'
                    else lane[key] == canonical[key], 'incumbent behavior mismatch')
    report = {
        'source': revision, 'edge': meta, 'platform': platform.platform(), 'machine': platform.machine(),
        'curl': deploy.command(options.curl, '-q', '--version').splitlines()[0].split()[1],
        'python': platform.python_version(), 'ssl': ssl.OPENSSL_VERSION, 'cases': cases,
        'go_enabled_by_default': False, 'status': 'PASS',
        'scope': 'synthetic loopback, standard finite MCP, March batch content and dispatch counts',
    }
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == '__main__':
    try:
        main()
    except CheckFailed as exc:
        # Emit only explicit invariant names and codes, never transport diagnostics.
        print('MCP qualification failed', str(exc), file=sys.stderr)
        raise SystemExit(2) from None
    except Exception as exc:
        print('MCP qualification error', type(exc).__name__, file=sys.stderr)
        raise SystemExit(2) from None
