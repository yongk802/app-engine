"""Per-connection TCP_NODELAY readbacks in the networkless measurement only."""
import functools
import json
import socket
from collections import defaultdict


class Audit:
    def __init__(self, required):
        self.counts = defaultdict(lambda: [0, 0])
        self.required = required
        self.probes = None

    def record(self, role, sock):
        counters = self.counts[role]
        enabled = bool(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
        counters[0] += 1
        counters[1] += enabled
        if self.required and enabled != 1:
            raise RuntimeError("missing TCP_NODELAY on private lab socket")

    def write(self, path):
        with path.open("x") as output:
            json.dump(self.counts, output)
        if self.probes is not None:
            self.terminals(path.parent / "app-cancel.json")

    def terminals(self, path):
        """The bounded fixture dictionary survives a failed client poll."""
        import re

        rows = []
        for name, receipt in self.probes.items():
            match = re.fullmatch(r"resource-pressure-h([23])(?:-([1-9][0-9]?))?", name)
            if match:
                rows.append([int(match[1]), int(match[2] or 0), receipt.observed_ns,
                             receipt.event_count, receipt.state == "cancelled"])
        with path.open("x") as output:
            json.dump(rows, output)

    def listener(self, base, classify):
        audit = self

        class Measured(base):
            def bind(self, address):
                super().bind(address)
                self.role = classify(address[1])
                audit.record(self.role + "_listener", self)

            def accept(self):
                conn, address = super().accept()
                try:
                    audit.record(self.role + "_server", conn)
                except Exception:
                    conn.close()
                    raise
                return conn, address

        return Measured

    def watch_clients(self, probe=None):
        # Only in the dedicated engine process. The managed gateway uses
        # HTTPX/AnyIO. Its direct health probe uses http.client instead.
        import http.client

        from httpcore import AnyIOBackend

        connect = AnyIOBackend.connect_tcp
        health = http.client.HTTPConnection.connect

        @functools.wraps(connect)
        async def managed_connection(backend, *args, **kwargs):
            stream = await connect(backend, *args, **kwargs)
            try:
                self.record("managed_client", stream.get_extra_info("socket"))
                if probe is not None:
                    probe.enroll(stream)
            except Exception:
                await stream.aclose()
                raise
            return stream

        @functools.wraps(health)
        def health_connection(client):
            health(client)
            if client.host == "127.0.0.1":
                self.record("health_client", client.sock)

        AnyIOBackend.connect_tcp = managed_connection
        http.client.HTTPConnection.connect = health_connection
