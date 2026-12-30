"""Temporary inventories and real, loopback-only standalone MCP processes."""
from __future__ import annotations

import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from http3_mcp_wire import LOCAL, require
from transport_benchmark_tls import _make_certificate


@contextmanager
def declared_tool(root: Path):
    """A private sink counts every app POST, independently of its MCP response."""
    calls = []

    class Sink(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get('content-length', '-1'))
            calls.append((self.path, size))
            if self.path != '/mark' or not 1 <= size <= 512 or json.loads(self.rfile.read(size)) != {'action': 'mark'}:
                self.send_error(400)
                return
            body = json.dumps({'count': len(calls)}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with HTTPServer((LOCAL, 0), Sink) as server:
        server.timeout = 3
        app = root / 'apps/notes'
        app.mkdir(parents=True)
        (app / 'app.json').write_text(json.dumps({
            'id': 'notes', 'label': 'Notes', 'icon': 'N',
            'entry_point': f'http://{LOCAL}:{server.server_port}',
        }))
        (app / 'app-tools.json').write_text(json.dumps({'schema_version': 1, 'tools': [{
            'name': 'mark', 'path': '/mark', 'description': 'Count a synthetic effect',
            'inputSchema': {'type': 'object', 'properties': {'action': {'type': 'string'}},
                            'additionalProperties': False, 'required': ['action']},
        }]}))
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield calls
        finally:
            server.shutdown()
            thread.join(timeout=3)
            require(not thread.is_alive(), 'app fixture still active')


def environment(root, port, edge):
    env = {
        'PATH': os.environ['PATH'], 'HOME': str(root), 'TMPDIR': str(root),
        'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
        'APP_ENGINE_HOST': LOCAL, 'APP_ENGINE_PORT': str(port),
        'APP_ENGINE_APPS_DIR': str(root / 'apps'), 'APP_ENGINE_STATE_DIR': str(root / 'state'),
    }
    ca = None
    if edge:
        verify, _ = _make_certificate(root)
        ca = str(root / 'ca.pem')
        root_der, = verify.get_ca_certs(binary_form=True)
        Path(ca).write_text(ssl.DER_cert_to_PEM_cert(root_der))
        env.update({
            'APP_ENGINE_TRANSPORT_PROFILE': 'go-lab', 'APP_ENGINE_NATIVE_HTTP3': '1',
            'APP_ENGINE_HTTP3_ADVERTISE': '1', 'APP_ENGINE_HTTP3_EDGE_BINARY': str(edge),
            'APP_ENGINE_HTTP3_CERT_FILE': str(root / 'server.pem'),
            'APP_ENGINE_HTTP3_KEY_FILE': str(root / 'server.key'),
            'APP_ENGINE_HTTP3_TLS_PROFILE': 'hybrid-required',
        })
    return env, ca


def listening(port):
    with socket.socket() as client:
        client.settimeout(0.2)
        return client.connect_ex((LOCAL, port)) == 0


def clean_output(output, secrets):
    known = ['ae_scoped_', 'PRIVATE KEY-----', 'Bearer ', 'CLIENT_RANDOM ',
             'TRAFFIC_SECRET', 'synthetic-instruction', *secrets]
    require(len(output) < 262144 and not any(s.encode() in output for s in known if s),
            'sensitive or excessive diagnostic output')


@contextmanager
def serving(env, root, source, secrets):
    port = int(env['APP_ENGINE_PORT'])
    require(env['APP_ENGINE_HOST'] == LOCAL and 1024 <= port <= 65535 and not listening(port), 'bind precondition')
    with (root / 'fixture.log').open('w+b') as log:
        with subprocess.Popen([sys.executable, '-B', '-m', 'app_engine'], cwd=source, env=env,
                              stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                              start_new_session=True) as child:
            try:
                deadline = time.monotonic() + 15
                while child.poll() is None and time.monotonic() < deadline:
                    if listening(port):
                        break
                    time.sleep(0.04)
                else:
                    raise ValueError('standalone MCP fixture failed to start')
                yield child.pid
                require(child.poll() is None, 'engine exited during the probe')
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait(timeout=3)
                    raise ValueError('fixture cleanup exceeded deadline') from None
                log.seek(0)
                clean_output(log.read(262144), secrets)
                require(not listening(port), 'TCP port not released')
                if env.get('APP_ENGINE_NATIVE_HTTP3') == '1':
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                        udp.bind((LOCAL, port))
