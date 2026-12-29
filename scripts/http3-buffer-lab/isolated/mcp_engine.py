"""Numeric observations at private MCP TLS transitions in the disposable guest."""
import errno
import json
import logging
import socket
from time import monotonic_ns

import mcp_gateway
import queue_changes as table
import queue_kernel as kernel

NAMES = tuple(name for name in table.ENGINE if name.startswith("mcp_"))
MAX_EVENTS = 96_000
MAX_LINE = 640


def tcp(sock):
    counts = kernel.direct(sock)
    memory = kernel.diag.MEMORY
    # Linux arm64 SO_MEMINFO uses the same SK_MEMINFO layout as SOCK_DIAG.
    mem = memory.unpack(sock.getsockopt(socket.SOL_SOCKET, 55, memory.size))
    return counts + [mem[0], mem[5], mem[8]]


def ledger(raw):
    if raw is None:
        return None
    data = table.describe(raw)
    lanes = [s[0] for s in data["slots"]]
    # No slot tags, addresses or application data leave this process.
    return [data["steps"], data["versions"][-1], sum(g[0] for g in data["gauges"][:3]),
            lanes.count(2), lanes.count(3), sum(data["unmatched"]),
            data["gauges"][table.INDEX["mcp_tls_total"]][0]]


def series(sock, reader, number):
    first = tcp(sock)
    if first[0] != kernel.ESTABLISHED:
        return [first]
    try:
        middle = kernel.exact(reader, kernel.key_for(sock), number)
    except (OSError, kernel.SocketGone) as exc:
        if isinstance(exc, OSError) and exc.errno != errno.ENOTCONN:
            raise
        last = tcp(sock)
        if last[0] == kernel.ESTABLISHED:
            raise
        # A proven teardown race is retained and cannot earn a witness.
        return [first, [], last]
    return [first, middle, tcp(sock)]


class Probe:
    def __init__(self, changes, directory):
        self.changes = changes
        self.events = (directory / mcp_gateway.ENGINE).open("xb", buffering=65536)
        self.reader = kernel.netlink()
        self.samples = self.errors = self.overflow = 0

    def observe(self, protocol, values):
        # A failed observation invalidates the receipt. Never block a TLS
        # operation on a shared lock or change its exception handling.
        if self.samples >= MAX_EVENTS:
            self.overflow += 1
            return
        try:
            sock = getattr(protocol._transport, "_sock", None)
            begin = monotonic_ns()
            left = self.changes.capture()
            readings = series(sock, self.reader, self.samples+1) if sock is not None and sock.fileno() >= 0 else []
            right = self.changes.capture()
            end = monotonic_ns()
            row = [self.samples+1, begin, end, [values[name] for name in NAMES],
                   ledger(left), readings, ledger(right)]
            payload = (json.dumps(row, separators=(",", ":")) + "\n").encode()
            if len(payload) > MAX_LINE:
                self.overflow += 1
                return
            self.events.write(payload)
            self.samples += 1
        except Exception as error:  # noqa: BLE001 - any reader error disqualifies the trial
            self.errors += 1
            if self.errors == 1:
                logging.getLogger(__name__).error("MCP queue measurement failed (%s)", type(error).__name__)

    def close(self):
        try:
            self.events.write(f"[0,{self.samples},{self.errors},{self.overflow}]\n".encode())
        finally:
            self.events.close()
            self.reader.close()
