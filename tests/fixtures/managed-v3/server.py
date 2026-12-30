"""Offline managed test service. All requests including readiness need the proxy token."""

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import os


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        supplied = self.headers.get("X-App-Proxy-Token", "").encode()
        expected = os.environ["APP_PROXY_TOKEN"].encode()
        if not expected or not compare_digest(supplied, expected):
            self.send_response(403)
            body = b""
        elif self.path == "/ready":
            self.send_response(204)
            body = b""
        else:
            self.send_response(200)
            body = b"managed demo\n"
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler) as service:
        service.serve_forever()
