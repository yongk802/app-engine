"""Independent, finite loopback MCP requests through a pinned curl transport."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

PROTOCOLS = {'1.1': '--http1.1', '2': '--http2', '3': '--http3-only'}
LOCAL = '127.0.0.1'
MACHINE = 'mcp.deployment.test'
BROWSER = 'play.deployment.test'


class CheckFailed(Exception):
    """A fixed, safe invariant name with no client payload or credentials."""


def require(check, reason):
    if not check:
        raise CheckFailed(reason)


def config_line(key, value):
    require(value.isascii() and value.isprintable(), 'invalid fixture input')
    return f'{key} = {json.dumps(value)}\n'


@dataclass
class Wire:
    curl: str
    url: str
    protocol: str
    ca: str | None = None
    identity: str | None = field(default=None, repr=False)

    def exchange(self, method, headers, body=b''):
        parsed = urlsplit(self.url)
        scheme = 'https' if self.ca else 'http'
        host, port = parsed.hostname, parsed.port
        require(host in {LOCAL, MACHINE, BROWSER} and port and 1024 <= port <= 65535
                and self.url == f'{scheme}://{host}:{port}/api/mcp'
                and (self.ca or (self.protocol == '1.1' and host == LOCAL))
                and method in {'POST', 'GET', 'DELETE'}, 'unexpected endpoint')
        recipe = [config_line('url', self.url), config_line('request', method),
                  config_line('resolve', f'{host}:{port}:{LOCAL}')]
        if self.ca:
            recipe.append(config_line('cacert', self.ca))
        if self.identity:
            require(host == MACHINE, 'unexpected client role')
            recipe.extend([config_line('cert', self.identity + '.crt'), config_line('key', self.identity + '.key')])
        for name, value in headers.items():
            if name.lower() in {'authorization', 'content-type', 'accept', 'mcp-protocol-version', 'origin'}:
                recipe.append(config_line('header', f'{name}: {value}'))
        if body:
            require(len(body) <= 160 * 1024 and body.startswith((b'{', b'[')), 'unexpected body')
            recipe.append(config_line('data-raw', body.decode('ascii')))
        # Values, including the one-use fixture credentials, stay off process lists.
        result = subprocess.run([
            self.curl, '-q', '--silent', '--max-time', '8', '--noproxy', '*', '--max-filesize', '1048576',
            PROTOCOLS[self.protocol], '--config', '-', '--write-out',
            '\\n%{response_code} %{http_version} %{ssl_verify_result} %{content_type}',
        ], capture_output=True, input=''.join(recipe).encode(), timeout=10,
            env={'PATH': os.environ['PATH'], 'HOME': str(Path.cwd())})
        require(result.returncode == 0, f'curl request failed ({result.returncode})')
        payload, metadata = result.stdout.rsplit(b'\n', 1)
        status, version, trust, content_type = metadata.decode('ascii').split(' ', 3)
        require(version == self.protocol and trust == '0', 'wrong transport or certificate check')
        return int(status), content_type, payload


def exchange_rpc(wire, token, obj, version, expected=200, *, method='POST', extra=None):
    headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if version:
        headers['MCP-Protocol-Version'] = version
    headers.update(extra or {})
    body = json.dumps(obj, separators=(',', ':')).encode() if obj is not None else b''
    status, content_type, raw = wire.exchange(method, headers, body)
    require(status == expected, f'expected HTTP {expected}, received {status}')
    if status != 200:
        require(status != 202 or not raw, 'nonempty notification reply')
        return status
    if isinstance(obj, list):
        require(content_type.startswith('text/event-stream'), 'not an SSE batch')
        reply = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b'data: ')]
        require([r['id'] for r in reply] == [r['id'] for r in obj if 'id' in r], 'batch correlation failed')
    else:
        require(content_type.startswith('application/json'), 'not a JSON reply')
        reply = json.loads(raw)
        require(reply.get('jsonrpc') == '2.0' and reply['id'] == obj['id'], 'correlation failed')
    return reply
