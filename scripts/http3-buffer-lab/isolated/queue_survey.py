"""Independent full kernel dumps while every workload component continues to run."""
import gzip
import json
import os
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event

import joint_probe
import live_queues as diag
import queue_changes as q

STEP_NS = 4_931_000
STRIDE = 81
PERIOD_NS = 20_291_667
PAD_NS = 3_000_000
PHASES = 24
MAX_TICKS = 455_000
MAX_DUMPS = 120_000
MAX_OUTPUT = 64 << 20
FILE = "queue-survey.jsonl.gz"
TRIGGERS = ("h2_data_handler", "h2_receive_unread", "stream_send_total", "stream_receive_unread",
            "browser_tls_total", "browser_selector_write_buffer")
COLUMNS = [q.HEADER + q.WIDTH*q.INDEX[n] for n in q.ADAPTER[:3]+TRIGGERS]


def dump(reader, seq, tcp):
    proto = socket.IPPROTO_TCP if tcp else socket.IPPROTO_UDP
    mask = 1 << 1 if tcp else 0xffffffff
    extensions = 1 << (diag.INET_DIAG_INFO-1) | 1 << (diag.INET_DIAG_SKMEMINFO-1)
    request = struct.pack("=BBBBI48x", socket.AF_INET, proto, extensions, 0, mask)
    header = diag.HEADER.pack(diag.HEADER.size+len(request), diag.SOCK_DIAG_BY_FAMILY, 0x301, seq, 0)
    reader.sendto(header+request, (0, 0))
    chunks = []
    for _ in range(64):
        packet, _, flags, sender = reader.recvmsg(131072)
        if not packet or sender[0] != 0 or flags & socket.MSG_TRUNC:
            raise ValueError("invalid kernel datagram")
        chunks.append(packet)
        # Only frame boundaries here. Authenticate sequence, completion and
        # every field later, after releasing the second table read.
        for length in (20, 16):
            if len(packet) >= length and struct.unpack_from("=IH", packet, -length) == (length, 3):
                return chunks
    raise ValueError("kernel dump exceeded the bounded guest batch")


def messages(chunks, sequence):
    done = False
    for packet in chunks:
        if done:
            raise ValueError("trailing kernel response")
        for message in diag.decode(packet, sequence):
            if message is None:
                done = True
            else:
                yield message
    if not done:
        raise ValueError("missing dump completion")


class Source(ExitStack):
    def __init__(self):
        super().__init__()
        diag.check_guest({i.name for i in Path("/sys/class/net").iterdir()}, Path("/proc/cmdline").read_text())
        self.seq = 0
        self.reader = self.enter_context(socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4))
        self.reader.settimeout(0.25)
        self.namespaces = [self.enter_context((Path("/proc/net")/k).open("rb")) for k in ("netstat", "snmp")]

    def capture(self):
        self.seq += 2
        tcp = dump(self.reader, self.seq-1, True)
        udp = dump(self.reader, self.seq, False)
        stack = []
        for stream in self.namespaces:
            stream.seek(0)
            stack.append(stream.read(65537))
        return self.seq, tcp, udp, stack

    @staticmethod
    def decode(data, hops):
        seq, tcp, udp, stack = data
        groups, moved = {}, 0
        for proto, chunks, expected in ((True, tcp, seq-1), (False, udp, seq)):
            for msg in messages(chunks, expected):
                # The kernel can observe an ESTABLISHED match just before
                # the socket changes state. No credit for that entire dump.
                if proto and len(msg) >= diag.MESSAGE_SIZE and msg[0] == socket.AF_INET and msg[1] != 1:
                    moved += 1
                    continue
                diag.add(groups, hops, msg, tcp=proto)
        if "public_udp:edge" not in groups or any(len(part) >= 65537 for part in stack):
            raise ValueError("incomplete kernel survey")
        return groups, joint_probe.parse_counters(p.decode() for p in stack), moved


def trigger(image):
    fields = memoryview(image).cast("Q")
    return sum(fields[k] for k in COLUMNS[:3]), sum(fields[k] for k in COLUMNS[3:])


def packed(image, *, periodic=False):
    row = q.describe(image)
    keys = ("steps", "versions", "managed", "slots", "unmatched")
    if periodic:
        keys += ("app_steps",)
    return {k: row[k] for k in keys} | {
        "levels": [n for g in row["gauges"] for n in g[:2]],
    }


def measure(reader, source, tick, t0, *, regular):
    left = reader.capture()
    if left is None:
        return {"tick": tick, "time": t0, "skip": "contended"}
    if not regular and not all(active := trigger(left)):
        return {"tick": tick, "time": t0, "skip": "inactive", "levels": active}
    t1 = time.monotonic_ns()
    raw = source.capture()
    t2 = time.monotonic_ns()
    right = reader.capture()
    t3 = time.monotonic_ns()
    return {"tick": tick, "time_ns": [t0, t1, t2, t3], "regular": regular, "data": (raw, left, right)}


def process(record, source, hops, *, periodic=False):
    if "skip" in record:
        return record
    raw, left, right = record.pop("data")
    groups, stack, moved = source.decode(raw, hops)
    return {**record, "first": packed(left, periodic=periodic),
            "last": packed(right, periodic=periodic) if right is not None else None, "same": left == right,
            "kernel": joint_probe.kernel_stats(groups), "stack": stack, "raced": moved}


def attempt(reader, source, hops, tick, t0, *, regular):
    return process(measure(reader, source, tick, t0, regular=regular), source, hops)


def revisions(image):
    if image is None:
        return None
    meta = q.META.unpack_from(image)
    return [meta[1]//2, *meta[2:7], meta[13], meta[14]]


def periodic_attempt(reader, source, hops, tick, start):
    # Both pads and the kernel read are outside all writer locks. The
    # same raw dump serves both widths. Decode only after the final read.
    before = reader.capture()
    ready = time.monotonic_ns()
    time.sleep(PAD_NS/1e9)
    record = measure(reader, source, tick, time.monotonic_ns(), regular=True)
    time.sleep(PAD_NS/1e9)
    finish = time.monotonic_ns()
    after = reader.capture()
    record["outer_ns"] = [start, ready, finish, time.monotonic_ns()]
    record["outer"] = [revisions(before), revisions(after)]
    return process(record, source, hops, periodic=True)


def advance(last, row):
    return row["tick"]//STRIDE if row.get("last") is not None and not row["raced"] else last


def collect(reader, hops, started, stop, path, *, periodic=False):
    if os.sched_getaffinity(0) != {0}:
        raise RuntimeError("an independent guest observer must stay on the sampler CPU")
    step = PERIOD_NS if periodic else STEP_NS
    origin = round(started*1e9)
    last = before = -1
    count = scans = skipped = 0
    with Source() as source, path.open("xb") as output, gzip.GzipFile(
        filename="", fileobj=output, mode="wb", compresslevel=1, mtime=0
    ) as stream:
        while not stop.is_set():
            delay = origin + (before+1)*step - time.monotonic_ns()
            if delay > 0 and stop.wait(delay/1e9):
                break
            t0 = time.monotonic_ns()
            tick = (t0-origin)//step
            if tick <= before:
                continue
            skipped += tick-before-1
            before = tick
            if periodic:
                record = periodic_attempt(reader, source, hops, tick, t0)
            else:
                record = attempt(reader, source, hops, tick, t0, regular=tick//STRIDE > last)
                last = advance(last, record)
            count += 1
            scans += int("skip" not in record)
            stream.write((json.dumps(record, separators=(",", ":"))+"\n").encode())
            if scans > MAX_DUMPS or count > MAX_TICKS or output.tell() > MAX_OUTPUT:
                raise RuntimeError("independent observer budget exhausted")
    result = {"origin_ns": origin, "step_ns": step, "stride": 1 if periodic else STRIDE, "ticks": count,
              "skipped": skipped, "dumps": scans, "bytes": path.stat().st_size}
    if result["bytes"] > MAX_OUTPUT:
        raise RuntimeError("closed observer stream exceeds budget")
    if periodic:
        result["pad_ns"] = PAD_NS
    return result


@contextmanager
def observe(root, out, hops, started, receipt):
    stop = Event()
    with q.Table(root) as table, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(collect, table, hops, started, stop, out / FILE,
                             periodic=receipt.get("profile") == "periodic")
        try:
            yield
        finally:
            stop.set()
            receipt.update(future.result(timeout=3))


def calibration(rx, reference):
    port = rx.getsockname()[1]
    with Source() as source:
        raw = source.capture()
        groups, _, moved = source.decode(raw, {port: ("public_tcp", "edge", "client")})
    if moved or groups != reference:
        raise ValueError("full survey differs from calibrated nonempty queues")
    return joint_probe.kernel_stats(groups)
