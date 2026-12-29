"""Read-only, numeric TCP verification for the dedicated ARM64 Linux guest.

All queries are about one owned managed socket. Only calibration uses ss
or opens TCP sockets. Never hold the queue publication lock across I/O.
"""
import json
import logging
import socket
import struct
import time
from collections import Counter, deque
from pathlib import Path

import live_queues as diag
import queue_changes as table

PERIOD_NS = 100_000_000
MAX_EVENTS = 24_000
ESTABLISHED = 1
LOOPBACK = "127.0.0.1"
# Linux 6.18 UAPI on arm64. Validate on both ends of a real full socket
# before starting the experiment. The first 104 bytes of tcp_info are
# insufficient for the two 64-bit and 32-bit fields used here.
RECEIVED = 128
FIONREAD, SIOCOUTQNSD, SIOCOUTQ = 0x541B, 0x894B, 0x5411


def info(raw):
    if len(raw) < diag.NOTSENT_OFFSET+4:
        raise ValueError("truncated tcp_info")
    return struct.unpack_from("=Q", raw, RECEIVED)[0], struct.unpack_from("=I", raw, diag.NOTSENT_OFFSET)[0]


def ioctl(sock, code):
    import fcntl

    n, = struct.unpack("=i", fcntl.ioctl(sock, code, bytes(4)))
    if n < 0:
        raise ValueError("negative kernel count")
    return n


def direct(sock):
    raw = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 256)
    received, pending = info(raw)
    return [raw[0], received, ioctl(sock, FIONREAD), ioctl(sock, SIOCOUTQNSD), ioctl(sock, SIOCOUTQ), pending]


def key_for(sock):
    local, peer = sock.getsockname(), sock.getpeername()
    if sock.family != socket.AF_INET or local[0] != peer[0] or local[0] != LOOPBACK:
        raise ValueError("expected an owned IPv4 loopback connection")
    ip = socket.inet_aton(LOOPBACK)
    return struct.pack("!HH4s12x4s12x", local[1], peer[1], ip, ip)


class SocketGone(ValueError):
    """The same local listener was found after a connected socket disappeared."""


def exact_data(message, key):
    if (message and len(message) >= diag.MESSAGE_SIZE and len(key) == 36
            and message[0] == socket.AF_INET and message[1] == 10
            and message[4:8] == key[:2] + bytes(2) and message[8:24] == key[4:20]
            and message[24:40] == bytes(16)):
        raise SocketGone("listener returned instead of connected socket")
    if (not message or len(message) < diag.MESSAGE_SIZE or message[0] != socket.AF_INET
            or len(key) != 36 or message[4:40] != key):
        raise ValueError("wrong socket diagnostic")
    attrs = diag.attributes(message)
    received, pending = info(attrs.get(diag.INET_DIAG_INFO, b""))
    unread, outgoing = struct.unpack_from("=II", message, 56)
    return [message[1], received, unread, pending, outgoing, pending]


def netlink():
    reader = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4)
    reader.setblocking(False)
    return reader


def exact(reader, key, seq):
    req = struct.pack("=BBBBI", socket.AF_INET, socket.IPPROTO_TCP, 1 << (diag.INET_DIAG_INFO-1),
                      0, 1 << ESTABLISHED) + key + struct.pack("=III", 0, 0xffffffff, 0xffffffff)
    header = diag.HEADER.pack(diag.HEADER.size + len(req), diag.SOCK_DIAG_BY_FAMILY, 1, seq, 0)
    reader.sendto(header+req, (0, 0))
    packet, _, flags, sender = reader.recvmsg(65536)
    if not packet or sender[0] != 0 or flags & socket.MSG_TRUNC:
        raise ValueError("incomplete exact kernel response")
    response, = diag.decode(packet, seq)
    return exact_data(response, key)


def status(series, delivered):
    left, middle, right = series
    if (any(row[0] != ESTABLISHED or row[1] != left[1] for row in series)
            or left[2:5] != right[2:5] or left[5] != right[5]):
        return "moving"
    if (left != middle or left[1] != delivered+left[2] or left[3] != left[5]
            or left[3] > left[4] or right != left):
        return "disagree"
    return "ok"


def calibrate(survey=None):
    evidence = {}

    def check(tx, rx, full):
        if survey is not None:
            import queue_survey
            survey["calibration"] = queue_survey.calibration(rx, full)
        with netlink() as reader:
            for index, (role, sock) in enumerate((("edge", rx), ("client", tx)), start=1):
                row, = full["public_tcp:"+role]
                series = [direct(sock), exact(reader, key_for(sock), index), direct(sock)]
                names = ("receive_queue_bytes", "transmit_unsent_bytes", "transmit_queue_bytes")
                if status(series, 0) != "ok" or [row[k] for k in names] != series[1][2:5]:
                    raise ValueError("live TCP calibration disagreed with ss")
                evidence[role] = series

    return {"full": diag.calibrate(check), "exact": evidence}


class Pending:
    """Managed I/O only. Live owners use private object references, never exported."""
    def __init__(self, changes):
        self.table = changes
        self.live = {}
        self.received = 0
        self.remainder = 0
        self.removed = 0
        self.retired = 0

    def set(self, owner, name, n):
        key = owner, name
        old = self.live.get(key, 0)
        if n == old:
            return
        if n:
            self.live[key] = n
        else:
            del self.live[key]
        levels = [v for (_, k), v in self.live.items() if k == name]
        self.table.managed(name, old, n, sum(levels), max(levels, default=0))


class ManagedQueue(deque):
    """Mirror the three mutation methods used by pinned AnyIO's StreamProtocol."""
    def __init__(self, pending):
        super().__init__()
        self.pending = pending
        self.delivered = 0
        self.size = 0
        self.owner = object()

    def adjust(self, n):
        self.size += n
        self.pending.set(self.owner, "managed_read_queue", self.size)

    def append(self, value):
        super().append(value)
        self.delivered += len(value)
        self.pending.received += len(value)
        self.adjust(len(value))

    def appendleft(self, value):
        super().appendleft(value)
        self.pending.remainder += len(value)
        self.adjust(len(value))

    def popleft(self):
        value = super().popleft()
        self.pending.removed += len(value)
        self.adjust(-len(value))
        return value

    def __del__(self):
        if self.size:
            self.pending.retired += self.size
            self.adjust(-self.size)


def conservation(sock, queue):
    """Only compare cumulative delivery while TCP has a stationary receive count."""
    def counters():
        tcp = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 256)
        return tcp[0], info(tcp)[0]

    before = counters()
    unread = ioctl(sock, FIONREAD)
    if before[0] != ESTABLISHED or before != counters():
        return "moving", unread
    return ("ok" if queue.delivered + unread == before[1] else "disagree"), unread


class Probe:
    def __init__(self, changes, directory):
        diag.check_guest({i.name for i in Path("/sys/class/net").iterdir()}, Path("/proc/cmdline").read_text())
        self.changes = changes
        self.pending = Pending(changes)
        self.reader = netlink()
        self.path = directory / "queue-probe.json"
        self.events = (directory / "queue-kernel.jsonl").open("x", buffering=65536)
        self.count = self.next = self.peak = self.connections = self.callbacks = self.capped = 0
        self.tally = {"before": Counter(), "after": Counter()}
        self.failures = Counter()

    def enroll(self, stream):
        socket_stream = stream._stream
        transport, protocol = socket_stream._transport, socket_stream._protocol
        key_for(transport._sock)
        if (transport.get_protocol() is not protocol or transport.get_write_buffer_size()
                or type(protocol.read_queue) is not deque or protocol.read_queue):
            raise ValueError("expected a new, idle AnyIO transport")
        queue = ManagedQueue(self.pending)
        protocol.read_queue = queue
        transport._lab_managed = queue
        self.connections += 1

    def sample(self, sock, delivered):
        t0 = time.monotonic_ns()
        before = self.changes.capture()
        t1 = time.monotonic_ns()
        kernel = [direct(sock), exact(self.reader, key_for(sock), self.count+1), direct(sock)]
        t2 = time.monotonic_ns()
        after = self.changes.capture()
        t3 = time.monotonic_ns()
        event = {
            "sequence": self.count+1, "time_ns": [t0, t1, t2, t3], "kernel": kernel, "delivered": delivered,
            "state": table.describe(before) if before is not None else None,
            "end": table.META.unpack_from(after)[1] // 2 if after is not None else None,
            "same": before is not None and before == after,
        }
        self.events.write(json.dumps(event, separators=(",", ":"))+"\n")
        self.count += 1

    def check(self, sock, queue, phase):
        # A measurement error must fail qualification, never suppress an application read.
        try:
            result, unread = conservation(sock, queue)
            self.peak = max(self.peak, unread)
            self.tally[phase][result] += 1
            if phase == "before":
                self.callbacks += 1
                now = time.monotonic_ns()
                if now >= self.next:
                    self.next = now + PERIOD_NS
                    if self.count < MAX_EVENTS:
                        self.sample(sock, queue.delivered)
                    else:
                        self.capped += 1
        except Exception as error:  # noqa: BLE001 - every observer failure invalidates the run
            name = type(error).__name__
            self.failures[name] += 1
            if self.failures[name] == 1:
                logging.getLogger(__name__).error("Lab TCP observation failed (%s)", name)

    def close(self):
        self.events.close()
        self.reader.close()
        pending = self.pending
        summary = {
            "connections": self.connections, "callbacks": self.callbacks, "events": self.count,
            "max_unread": self.peak, "conservation": self.tally, "failures": self.failures, "capped": self.capped,
            "received": pending.received, "remainder": pending.remainder, "removed": pending.removed,
            "retired": pending.retired, "live_owners": len(pending.live), "period_ns": PERIOD_NS,
        }
        self.path.write_text(json.dumps(summary, separators=(",", ":"))+"\n")


def install_selector(probe, observe):
    from asyncio import selector_events, sslproto

    selector = selector_events._SelectorSocketTransport
    original = selector._read_ready
    assign = selector.__setattr__

    def read(transport):
        queue = getattr(transport, "_lab_managed", None)
        if queue is None or transport._conn_lost:
            return original(transport)
        sock = transport._sock
        probe.check(sock, queue, "before")
        try:
            return original(transport)
        finally:
            probe.check(sock, queue, "after")

    def changed(transport, key, value):
        assign(transport, key, value)
        if key == "_buffer_size":
            # Includes autonomous partial drains, fatal clears and writelines.
            queue = getattr(transport, "_lab_managed", None)
            if queue is not None:
                probe.pending.set(queue.owner, "managed_selector_write", value)
            elif isinstance(protocol := getattr(transport, "_protocol", None), sslproto.SSLProtocol):
                observe(protocol)

    selector._read_ready = read
    selector.__setattr__ = changed


def install_bio(observe, methods=("read", "write", "do_handshake", "unwrap")):
    """Observe each SSLObject operation, including successive reads in one callback."""
    import functools
    import ssl
    import weakref
    from asyncio import sslproto

    create = sslproto.SSLProtocol.__init__

    @functools.wraps(create)
    def attach(protocol, *args, **kwargs):
        create(protocol, *args, **kwargs)
        protocol._sslobj._lab_protocol = weakref.ref(protocol)

    def wrap(method):
        @functools.wraps(method)
        def observed(obj, *args, **kwargs):
            owner = getattr(obj, "_lab_protocol", None)
            if not owner or (protocol := owner()) is None:
                return method(obj, *args, **kwargs)
            observe(protocol)
            try:
                return method(obj, *args, **kwargs)
            finally:
                observe(protocol)
        return observed

    sslproto.SSLProtocol.__init__ = attach
    for name in methods:
        setattr(ssl.SSLObject, name, wrap(getattr(ssl.SSLObject, name)))


def start(root, staging, observe):
    staging.changes = table.Table(root)
    probe = Probe(staging.changes, root/"dispatch")
    install_selector(probe, observe)
    install_bio(observe)
    return probe
