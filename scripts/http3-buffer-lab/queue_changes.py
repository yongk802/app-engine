"""Fixed-size live transition accounting. Only the isolated lab maps the table.

Go and Python publish behind a short exclusive lock per update. Readers
take a nonblocking copy and always release the lock before inspecting a
socket. Transient slot tags exist only in private guest memory.
"""
import mmap
import os
import stat
from contextlib import contextmanager
from struct import Struct

FILE = "queue-state"
MAGIC = 0x41455131
SIZE = 12288
HEADER = 16
WIDTH = 7
SLOTS = 4096
SLOT = Struct("<16sQQQ")
COUNT = 64
ZERO = bytes(16)
ADAPTER = ("upload_credit", "response_copy", "response_credit", "upload_receiver")
H2 = ("h2_receive_unread", "h2_data_handler", "h2_data_scheduled")
H3 = ("stream_receive_unread", "stream_send_total", "h3_small_response")
TLS = tuple(f"{role}_{kind}" for role in ("server", "client") for kind in (
    "raw_input", "plain_input", "handshake_input", "input_total", "batched_output", "record_write",
))
QUIC = ("crypto_retransmit", "crypto_write_pending", "datagram_send_wire", "stream_next_frame",
        "stream_retransmit", "stream_send_retained", "stream_sent_awaiting_ack_or_loss", "stream_write_pending")
ENGINE = tuple(f"{role}_{kind}" for role in ("browser", "mcp") for kind in (
    "bio_input", "bio_output", "plain_read_pending", "plain_write_backlog", "tls_total", "selector_write_buffer",
))
MANAGED = ("managed_read_queue", "managed_selector_write")
NAMES = ADAPTER + H2 + H3 + TLS + QUIC + ENGINE + MANAGED
INDEX = {name: i for i, name in enumerate(NAMES)}
DOMAINS = {"tls": H2 + TLS, "quic": H3 + QUIC, "asyncio_ssl": ENGINE}
GAUGE = Struct("<7Q")
META = Struct("<16Q")


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def costs(data):
    def value(index, owner=0):
        return data[HEADER + WIDTH * index + owner]

    total = sum(value(i) for i in (0, 1, 2, 4, 5, 6, 7, 8, 9))
    owner = sum(value(i, 1) for i in range(3))
    owner += max(sum(value(i, 1) for i in range(j, j+3)) for j in (4, 7))
    return total, owner


def fast_costs(data):
    # Three credit columns and three columns each for HTTP/2 and HTTP/3.
    # The receiver is already charged. A stream uses just one protocol.
    a, h, u, w = HEADER, HEADER + 4*WIDTH, HEADER + 7*WIDTH, WIDTH
    total = (data[a] + data[a+w] + data[a+2*w] + data[h] + data[h+w]
             + data[h+2*w] + data[u] + data[u+w] + data[u+2*w])
    owner = data[a+1] + data[a+w+1] + data[a+2*w+1] + max(
        data[h+1] + data[h+w+1] + data[h+2*w+1], data[u+1] + data[u+w+1] + data[u+2*w+1]
    )
    return total, owner


def capture_slots(image, side):
    start = SLOTS + side * COUNT * SLOT.size
    result = {}
    for tag, a, b, c in SLOT.iter_unpack(image[start:start + COUNT * SLOT.size]):
        if tag != ZERO:
            check(tag not in result, "duplicate live slot")
            result[tag] = (a, b, c)
    return result


def describe(image):
    check(len(image) == SIZE, "short table")
    meta = META.unpack_from(image)
    check(meta[0] == MAGIC and meta[1] % 2 == 0, "incomplete table")
    edge, app = (capture_slots(image, i) for i in (0, 1))
    slots = []
    for tag in edge.keys() | app.keys():
        a, b, c = edge.get(tag, (0, 0, 0))
        _, d, u = app.get(tag, (0, 0, 0))
        slots.append([a, b, c, d, 0, 0, u])
    return {
        "steps": meta[1] // 2, "versions": list(meta[2:7]), "peak": list(meta[7:9]),
        "managed": meta[13], "app_steps": meta[14],
        "opens": list(meta[9:13]), "slots": sorted(slots),
        "unmatched": [len(edge.keys()-app.keys()), len(app.keys()-edge.keys())],
        "gauges": [list(GAUGE.unpack_from(image, (HEADER+i*WIDTH)*8)) for i in range(len(NAMES))],
    }


def open_private(root, create):
    mode = root.lstat()
    check(stat.S_ISDIR(mode.st_mode) and stat.S_IMODE(mode.st_mode) == 0o700
          and mode.st_uid == os.geteuid() and root.resolve() == root, "expected private lab root")
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if create else 0)
    fd = os.open(root / FILE, flags, 0o600)
    try:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1, "invalid queue file")
        if create:
            os.ftruncate(fd, SIZE)
        else:
            check(info.st_size == SIZE, "invalid queue size")
        return fd
    except BaseException:
        os.close(fd)
        raise


class Table:
    def __init__(self, root, *, create=False, fast=False):
        import fcntl

        check(not fast or create, "only the creator chooses the measurement profile")

        self.lock = fcntl
        self.fd = open_private(root, create)
        try:
            self.area = mmap.mmap(self.fd, SIZE)
            self.words = memoryview(self.area).cast("Q")
            if create:
                self.words[15] = int(fast)
                self.words[0] = MAGIC
            self.fast = self.words[15] == 1
            if self.words[0] != MAGIC or self.words[15] not in (0, 1):
                self.words.release()
                self.area.close()
                raise ValueError("invalid queue format")
        except BaseException:
            os.close(self.fd)
            raise
        self.owners = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.words.release()
        self.area.close()
        os.close(self.fd)

    @contextmanager
    def write(self, *, charged=True, steps=1):
        f = self.lock
        f.flock(self.fd, f.LOCK_EX)
        try:
            data = self.words
            check(data[1] % 2 == 0, "previous mutation incomplete")
            data[1] += 1
            yield data
            if charged or not self.fast:
                total, owner = fast_costs(data) if self.fast else costs(data)
                data[7] = max(data[7], total)
                data[8] = max(data[8], owner)
            data[1] += 2*steps - 1
        finally:
            f.flock(self.fd, f.LOCK_UN)

    def capture(self):
        f = self.lock
        try:
            f.flock(self.fd, f.LOCK_SH | f.LOCK_NB)
        except BlockingIOError:
            return None
        try:
            check(self.words[0] == MAGIC and self.words[1] % 2 == 0, "incomplete queue publication")
            return self.area[:]
        finally:
            f.flock(self.fd, f.LOCK_UN)

    def update(self, index, old, new, live, largest):
        data = self.words
        i = HEADER + index * WIDTH
        check(0 <= new <= largest <= live and 0 <= old <= data[i]
              and data[i] + new - old == live, "invalid queue turnover")
        data[i] = live
        data[i+1] = largest
        if new != old:
            data[i+2] += 1
            data[i+3 if new > old else i+4] += abs(new-old)
            data[i+5] = max(data[i+5], live)
            data[i+6] = max(data[i+6], new)

    def engine_batch(self, changes):
        # One synchronous TLS snapshot may change several uncharged fields.
        # Keep a separate step, turnover and version for every changed gauge.
        check(self.fast and 0 < len(changes) <= len(ENGINE), "invalid engine batch")
        with self.write(charged=False, steps=len(changes)) as data:
            for name, old, new, live, largest, version in changes:
                check(name in ENGINE and old != new and data[6] + 1 == version, "engine sequence")
                self.update(INDEX[name], old, new, live, largest)
                data[6] = version

    def engine(self, name, old, new, live, largest, version):
        with self.write(charged=False) as data:
            check(name in ENGINE and old != new and data[6] + 1 == version, "engine sequence")
            self.update(INDEX[name], old, new, live, largest)
            data[6] = version

    def managed(self, name, old, new, live, largest):
        with self.write(charged=False) as data:
            check(name in MANAGED and old != new, "invalid private queue change")
            self.update(INDEX[name], old, new, live, largest)
            data[13] += 1

    def update_owner(self, key, old, new):
        if not self.fast:
            values = [row[key-1] for row in self.owners.values()]
            self.update(key, old, new, sum(values), max(values, default=0))
            return
        i = HEADER + key * WIDTH
        largest = self.words[i+1]
        if old == largest and new < old:
            largest = max((row[key-1] for row in self.owners.values()), default=0)
        self.update(key, old, new, self.words[i]+new-old, max(new, largest))

    def app(self, action, tag, credit, upload, version):
        with self.write() as data:
            check(len(tag) == 16 and tag != ZERO and version > data[3], "app sequence")
            if action == "open":
                check(tag not in self.owners and len(self.owners) < COUNT and not (credit or upload),
                      "unpaired or excess fixture owner")
                used = {item[0] for item in self.owners.values()}
                index = next(i for i in range(COUNT) if i not in used)
                self.owners[tag] = (index, 0, 0)
                data[11] += 1
            check(action in ("open", "move", "close") and tag in self.owners, "missing fixture owner")
            index, before, pending = self.owners[tag]
            if action == "close":
                check(credit == upload == 0, "invalid close")
                del self.owners[tag]
                tag = ZERO
                data[12] += 1
            else:
                self.owners[tag] = (index, credit, upload)
            SLOT.pack_into(self.area, SLOTS + (COUNT + index)*SLOT.size, tag, 0, credit, upload)
            for key, old, new in ((2, before, credit), (3, pending, upload)):
                if new != old:
                    self.update_owner(key, old, new)
            data[3] = version
            data[14] += 1
