"""Private before/after snapshots for the isolated HTTP/3 pressure verifier."""
import asyncio
import hashlib
import json
import os
import socket
import time
from contextlib import nullcontext
from pathlib import Path

SOURCES = ("app", "edge", "engine")
VERSION = 1


def private(directory):
    if (not directory.is_dir() or directory.is_symlink()
            or directory.stat().st_mode & 0o777 != 0o700 or directory.stat().st_uid != os.geteuid()):
        raise ValueError("expected a private directory owned by this process")


class Responder:
    """Run on the existing event loop so the snapshot reads one consistent Python state."""

    def __init__(self, directory, role, sample):
        private(directory)
        if role not in ("engine", "app"):
            raise ValueError("unknown role")
        self.sample = sample
        self.expected = str(directory / "read")
        self.path = directory / role
        self.loop = asyncio.get_running_loop()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        try:
            self.sock.bind(str(self.path))
            self.loop.add_reader(self.sock, self.answer)
        except BaseException:
            self.sock.close()
            raise

    def answer(self):
        query, peer = self.sock.recvfrom(9)
        if peer == self.expected and len(query) == 8:
            answer = json.dumps(self.sample(), separators=(",", ":")).encode()
            self.sock.sendto(query + answer, peer)

    def close(self):
        if not self.loop.is_closed():
            self.loop.remove_reader(self.sock.fileno())
        self.sock.close()
        self.path.unlink(missing_ok=True)


class Producer:
    """Read the credited producer without an HTTP probe or additional request slot."""

    def __init__(self, directory, queues, meter):
        self.live = {}
        self.queues = queues
        self.meter = meter
        self.changes = None
        if (directory.parent/"queue-state").is_file():
            from queue_changes import Table
            self.changes = Table(directory.parent)
        self.endpoint = Responder(directory, "app", self.snapshot)

    def attach(self, window, name, upload):
        # Join only inside the trusted collector. Neither the socket basename
        # nor this one-way tag belongs in the persisted measurements.
        self.live[window] = hashlib.sha256(name).hexdigest()[:32], upload
        if self.changes:
            self.publish(window, "open")
            upload.window = window
            window.observe = self.publish

    def stop(self):
        self.endpoint.close()
        if self.changes:
            self.changes.close()

    def version(self):
        meter = self.meter
        version = meter.opened + meter.closed + meter.sent_bytes + meter.returned_bytes
        return version + meter.upload_transitions + (self.queues.transitions if self.queues else 0)

    def publish(self, window, action="move"):
        tag, upload = self.live[window]
        self.changes.app(action, bytes.fromhex(tag), window.outstanding,
                         len(upload.pending) + upload.previous, self.version())

    def detach(self, window):
        entry = self.live.pop(window, None)
        if self.changes and entry:
            tag, upload = entry
            window.observe = upload.window = None
            self.changes.app("close", bytes.fromhex(tag), 0, 0, self.version() + 1)

    def snapshot(self):
        workers = [0, 0, 0]
        extra = {}
        if self.queues:
            for slot in self.queues.slots:
                item = slot.sample()
                extra[slot.window] = (item["pipe"], item["retained"])
                if "rss" in item:
                    workers[0] += 1
                    workers[1] += item["rss"]
                    workers[2] += item["vms"]
        slots = {key: [window.outstanding, *extra.get(window, (0, 0)), len(upload.pending) + upload.previous]
                 for window, (key, upload) in self.live.items()}
        return {"version": self.version(), "slots": slots, "workers": workers}


def receive(result, role, packet, query):
    if packet[:8] != query or role not in SOURCES or role in result:
        raise ValueError("unexpected, stale or duplicate snapshot")
    result[role] = json.loads(packet[8:])


def combine(parts):
    """Discard private tags before the data can reach a log or trace."""
    edge, app = parts["edge"], parts["app"]
    left, right = edge["slots"], app["slots"]
    slots = sorted([*left.get(k, [0, 0, 0]), *right.get(k, [0, 0, 0, 0])] for k in left.keys() | right.keys())
    return {
        "adapter": {
            "versions": [edge["version"], app["version"]],
            "slots": slots, "workers": app["workers"],
            "unmatched": [len(left.keys() - right.keys()), len(right.keys() - left.keys())],
        },
        "tls": edge["tls"], "quic": edge["quic"], "engine": parts["engine"],
    }


def stable(first, last):
    # RSS can change while a worker is blocked. It has its own sampling
    # domain and never stands in for a data queue.
    return (all(first[k] == last[k] for k in ("tls", "quic", "engine"))
            and all(first["adapter"][k] == last["adapter"][k]
                    for k in ("versions", "slots", "unmatched")))


def kernel_stats(sockets):
    output = {}
    for group, values in sockets.items():
        def count(key, rows=values):
            return sum(row[key] for row in rows)

        queues = [0, 0, 0, 0] if group == "public_udp:edge" else [
            count("receive_queue_bytes"), count("transmit_queue_bytes"), count("transmit_unsent_bytes"),
            max(row["transmit_unsent_bytes"] for row in values),
        ]
        output[group] = [len(values), *queues, count("receive_allocated_bytes"),
                         count("transmit_allocated_bytes"), count("transmit_queued_allocated_bytes"),
                         count("socket_drops")]
    return output


STACK_FIELDS = {
    "Tcp:": {"OutSegs", "InSegs", "RetransSegs"},
    "TcpExt:": {"TCPRcvQDrop", "TCPBacklogDrop", "TCPZeroWindowDrop"},
    "Udp:": {"InDatagrams", "OutDatagrams", "InErrors", "RcvbufErrors", "SndbufErrors"},
}


def network_counters(directory=Path("/proc/net")):
    """Network-namespace totals. These do not identify individual connections."""
    return parse_counters((directory / name).read_text() for name in ("netstat", "snmp"))


def parse_counters(contents):
    result = {}
    for data in contents:
        lines = data.splitlines()
        for keys, values in zip(lines[::2], lines[1::2], strict=True):
            protocol, *fields = keys.split()
            if protocol not in STACK_FIELDS:
                continue
            group, *counts = values.split()
            if group != protocol:
                raise ValueError("mismatched kernel counter fields")
            result.update({k: int(v) for k, v in zip(fields, counts, strict=True) if k in STACK_FIELDS[group]})
    if result.keys() != set.union(*STACK_FIELDS.values()):
        raise ValueError("missing transport counters")
    return result


class SampleTimeout(TimeoutError):
    """Identify just the roles missing from one coherent sampling fence."""

    def __init__(self, missing):
        self.missing = [name for name in SOURCES if name in missing]
        super().__init__("missing live measurement reply")


class Reader:
    def __init__(self, directory):
        private(directory)
        self.seq = 0
        self.direct_scan = None
        self.survey = None
        self.changes = None
        self.directory = directory
        self.origin = directory / "read"
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.settimeout(2)
        self.sock.bind(str(self.origin))

    def close(self):
        self.sock.close()
        self.origin.unlink(missing_ok=True)

    def group(self):
        self.seq += 1
        query = self.seq.to_bytes(8, "big")
        replies = {}
        for name in SOURCES:
            self.sock.sendto(query, str(self.directory / name))
        for _ in SOURCES:
            try:
                packet, peer = self.sock.recvfrom(65536)
            except TimeoutError as exc:
                raise SampleTimeout(set(SOURCES) - replies.keys()) from exc
            if Path(peer).parent != self.directory:
                raise ValueError("unrecognized measurement socket")
            receive(replies, Path(peer).name, packet, query)
        return combine(replies)

    def scan(self, hops, started):
        import http3_socket_memory

        t0 = time.monotonic_ns()
        first = self.group()
        image = self.changes.capture() if self.changes else None
        t1 = time.monotonic_ns()
        if self.direct_scan is None:
            sockets = http3_socket_memory.snapshot(hops, incumbent=False, tcp_unsent=True)
        else:
            sockets = self.direct_scan(hops)
        network = network_counters()
        t2 = time.monotonic_ns()
        last = self.group()
        t3 = time.monotonic_ns()
        extra = {}
        if self.changes:
            from queue_changes import describe
            extra["changes"] = describe(image) if image is not None else None
        return {
            **extra,
            "sequence": self.seq // 2, "elapsed_s": t0 / 1e9 - started,
            "time_ns": [t0, t1, t2, t3], "first": first, "last": last,
            "stable": stable(first, last), "kernel": kernel_stats(sockets), "stack": network,
        }


def resident(pids):
    """Supplement the frozen stat RSS with proportional and private pages when visible."""
    def pages(pid):
        try:
            lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()[1:]
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            return None
        memory = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in lines if line.endswith(" kB")}
        return [memory["Rss"], memory["Pss"], memory["Private_Clean"] + memory["Private_Dirty"]]

    return {role: [pages(pid) for pid in group] for role, group in pids.items()}


async def observe(reader, hops, waiter, started, mode, out):
    interval = 0.487 if mode == "sustained" else 0.041
    extra = nullcontext()
    if mode == "sustained" and getattr(reader, "survey", None) is not None:
        import queue_survey
        extra = queue_survey.observe(reader.directory.parent, out, hops, started, reader.survey)
    with extra, (out / (mode + "-joint.jsonl")).open("x", buffering=1) as stream:
        while True:
            row = await asyncio.to_thread(reader.scan, hops, started)
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
            if waiter.done():
                return
            await asyncio.wait({waiter}, timeout=interval)
