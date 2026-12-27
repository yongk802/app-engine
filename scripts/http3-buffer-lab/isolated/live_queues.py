"""Shorter kernel scan between unmodified fences, in the private ARM64 VM only.

Read the same fields as the pinned iproute2 ss using Linux 6.18 sock_diag.
Return aggregate observations for known lab hops only. Never persist socket
addresses, kernel identifiers or diagnostics for unrelated endpoints.
"""
import socket
import struct
import time
from pathlib import Path

import http3_socket_memory as reference

HEADER = struct.Struct("=IHHII")
ATTRIBUTE = struct.Struct("=HH")
SOCK_DIAG_BY_FAMILY = 20
INET_DIAG_INFO = 2
INET_DIAG_SKMEMINFO = 7
NLM_F_DUMP_INTR = 16
MEMORY = struct.Struct("=9I")
# include/uapi/linux/{inet_diag.h, sock_diag.h, tcp.h}. Check the ABI
# with actual nonzero queues against ss in the guest before each run.
MESSAGE_SIZE = 72
NOTSENT_OFFSET = 144


def check_guest(interfaces, command):
    if interfaces != {"lo"} or "rdinit=/lab-init" not in command.split():
        raise RuntimeError("expected the dedicated networkless guest")


def decode(packet, seq):
    offset = 0
    while offset < len(packet):
        if offset + HEADER.size > len(packet):
            raise ValueError("short diagnostic header")
        length, kind, flags, current, _ = HEADER.unpack_from(packet, offset)
        if (current != seq or flags & NLM_F_DUMP_INTR or length < HEADER.size or offset + length > len(packet)):
            raise ValueError("incomplete diagnostic response")
        payload = packet[offset + HEADER.size:offset + length]
        offset += (length + 3) & ~3
        if kind == 3:  # NLMSG_DONE
            if offset != len(packet) or payload not in (b"", bytes(4)):
                raise ValueError("incomplete diagnostic dump")
            yield None
        elif kind == SOCK_DIAG_BY_FAMILY:
            yield payload
        else:
            raise ValueError("unexpected diagnostic message")


def attributes(message):
    offset = MESSAGE_SIZE
    found = {}
    while offset < len(message):
        if offset + ATTRIBUTE.size > len(message):
            raise ValueError("short socket attribute")
        length, kind = ATTRIBUTE.unpack_from(message, offset)
        if length < ATTRIBUTE.size or offset + length > len(message):
            raise ValueError("truncated socket field")
        if kind in (INET_DIAG_INFO, INET_DIAG_SKMEMINFO):
            if kind in found:
                raise ValueError("ambiguous socket field")
            found[kind] = message[offset + ATTRIBUTE.size:offset + length]
        offset += (length + 3) & ~3
    return found


def add(groups, hops, message, *, tcp):
    if len(message) < MESSAGE_SIZE or message[0] != socket.AF_INET or (tcp and message[1] != 1):
        raise ValueError("unexpected socket type or state")
    local, peer = struct.unpack_from("!HH", message, 4)
    if not tcp:
        if local not in hops or hops[local][0] != "public_tcp":
            return
        key = "public_udp:edge"
    elif local in hops:
        hop, component, _ = hops[local]
        key = f"{hop}:{component}"
    elif peer in hops:
        hop, _, component = hops[peer]
        key = f"{hop}:{component}"
    else:
        return
    fields = attributes(message)
    memory = fields.get(INET_DIAG_SKMEMINFO, b"")
    if len(memory) != MEMORY.size:
        raise ValueError("missing kernel memory details")
    row = dict(zip(reference._MEMORY_FIELDS.values(), MEMORY.unpack(memory), strict=True))
    if tcp:
        info = fields.get(INET_DIAG_INFO, b"")
        if len(info) < NOTSENT_OFFSET + 4:
            raise ValueError("missing TCP notsent counter")
        row["receive_queue_bytes"], row["transmit_queue_bytes"] = struct.unpack_from("=II", message, 56)
        row["transmit_unsent_bytes"], = struct.unpack_from("=I", info, NOTSENT_OFFSET)
    groups.setdefault(key, []).append(row)


def snapshot(hops):
    check_guest({n.name for n in Path("/sys/class/net").iterdir()}, Path("/proc/cmdline").read_text())
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as reader:
        reader.settimeout(2)
        groups = {}
        for seq, proto in enumerate((socket.IPPROTO_TCP, socket.IPPROTO_UDP), start=1):
            tcp = proto == socket.IPPROTO_TCP
            # Only established IPv4 TCP, and the lab's IPv4 UDP endpoint.
            mask = 1 << 1 if tcp else 0xFFFFFFFF
            flags = (1 << (INET_DIAG_INFO-1)) | (1 << (INET_DIAG_SKMEMINFO-1))
            req = struct.pack("=BBBBI48x", socket.AF_INET, proto, flags, 0, mask)
            hdr = HEADER.pack(HEADER.size+len(req), SOCK_DIAG_BY_FAMILY, 0x301, seq, 0)
            reader.sendto(hdr+req, (0, 0))
            done = False
            while not done:
                packet, _, status, address = reader.recvmsg(65536)
                if not packet or address[0] != 0 or status & socket.MSG_TRUNC:
                    raise ValueError("bad kernel reply")
                for message in decode(packet, seq):
                    if message is None:
                        done = True
                    else:
                        add(groups, hops, message, tcp=tcp)
    if "public_udp:edge" not in groups:
        raise ValueError("missing UDP observation")
    return groups


def calibrate(check=None):
    """Require matching, nonempty TCP and UDP observations before accepting data."""
    check_guest({n.name for n in Path("/sys/class/net").iterdir()}, Path("/proc/cmdline").read_text())
    with socket.socket() as listener, socket.socket() as tx, socket.socket(type=socket.SOCK_DGRAM) as udp:
        for sock in (listener, tx, udp):
            sock.settimeout(2)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        tx.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        # Reuse the same number for UDP without adding a second TCP port.
        udp.bind(listener.getsockname())
        tx.connect(listener.getsockname())
        with listener.accept()[0] as rx:
            tx.sendall(bytes(16384))
            udp.sendto(bytes(256), udp.getsockname())
            time.sleep(0.08)
            hops = {listener.getsockname()[1]: ("public_tcp", "edge", "client")}
            before = reference.snapshot(hops, incumbent=False, tcp_unsent=True)
            direct = snapshot(hops)
            if check:
                check(tx, rx, direct)
            after = reference.snapshot(hops, incumbent=False, tcp_unsent=True)
            if before != direct or direct != after:
                raise ValueError("direct kernel accounting disagreed with ss")
            incoming, = direct["public_tcp:edge"]
            outgoing, = direct["public_tcp:client"]
            datagram, = direct["public_udp:edge"]
            if not (incoming["receive_queue_bytes"] > 0 and outgoing["transmit_unsent_bytes"] > 0
                    and datagram["receive_allocated_bytes"] > 0):
                raise ValueError("missing nonempty calibration data")
            return direct
