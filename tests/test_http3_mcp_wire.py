"""Independent MCP evidence refuses fallback, partial replies and unsafe output."""
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'scripts'))
    import http3_mcp_wire
    return http3_mcp_wire


@pytest.mark.parametrize('url', ['https://example.invalid:1234/api/mcp', 'https://localhost:1243/api/mcp',
                                 'https://127.0.0.1:1234/else', 'https://127.0.0.1:1234/api/mcp?x=1'])
def test_client_is_loopback_only(wire, url, monkeypatch):
    monkeypatch.setattr(wire.subprocess, 'run', lambda *_args, **_kwargs: pytest.fail('unexpected transport'))
    with pytest.raises(wire.CheckFailed):
        wire.Wire('curl', url, '3', 'ca').exchange('POST', {})


@pytest.mark.parametrize('actual,trust,good', [('3', 0, True), ('2', 0, False), ('3', 1, False)])
def test_secret_input_and_required_negotiation(wire, monkeypatch, actual, trust, good):
    def run(cmd, **kwargs):
        assert '--http3-only' in cmd and '--insecure' not in cmd
        assert 'PRIVATE' not in str(cmd) + str(kwargs['env'])
        assert b'PRIVATE' in kwargs['input']
        return SimpleNamespace(returncode=0, stdout=f'{{}}\n200 {actual} {trust} application/json'.encode())

    monkeypatch.setattr(wire.subprocess, 'run', run)
    client = wire.Wire('curl', 'https://127.0.0.1:1443/api/mcp', '3', 'ca')
    headers = {'Authorization': 'Bearer PRIVATE'}
    if good:
        assert client.exchange('POST', headers, b'{}') == (200, 'application/json', b'{}')
    else:
        with pytest.raises(wire.CheckFailed):
            client.exchange('POST', headers, b'{}')


@pytest.mark.parametrize('payload,body', [(b'{"jsonrpc":"2.0","id":2}', {'id': 1}),
                                          (b'data: {"id":1}\n\n', [{'id': 1}, {'id': 2}])])
def test_uncorrelated_results_are_rejected(wire, payload, body):
    content_type = 'text/event-stream' if isinstance(body, list) else 'application/json'
    client = SimpleNamespace(exchange=lambda *_: (200, content_type, payload))
    with pytest.raises(wire.CheckFailed):
        wire.exchange_rpc(client, 'test', body, '2025-03-26')


@pytest.mark.parametrize('canary', ['PRIVATE', 'ae_scoped_', 'CLIENT_RANDOM ', 'synthetic-instruction'])
def test_canaries_block_publication(wire, canary):
    from http3_mcp_lab import clean_output
    with pytest.raises(wire.CheckFailed):
        clean_output(f'line {canary} data'.encode(), ['PRIVATE'])
