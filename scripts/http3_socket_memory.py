"""Sample Linux kernel socket memory by hop in the isolated resource lab."""

import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path

# ss reports TCP queue lengths and socket memory as distinct fields.
_SOCKET_MEMORY = re.compile(r"\bskmem:\(([^)]*)\)")
_TCP_NOT_SENT = re.compile(r"\bnotsent:(\d+)\b")
_MEMORY_FIELDS = {
    "r": "receive_allocated_bytes",
    "rb": "receive_limit_bytes",
    "t": "transmit_allocated_bytes",
    "tb": "transmit_limit_bytes",
    "f": "forward_allocated_bytes",
    "w": "transmit_queued_allocated_bytes",
    "o": "option_allocated_bytes",
    "bl": "backlog_allocated_bytes",
    "d": "socket_drops",
}


def _listening_tcp_ports(pid):
    owned = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if target.startswith("socket:["):
            owned.add(target[8:-1])
    entries = Path("/proc/net/tcp").read_text().splitlines()[1:]
    return {
        int(fields[1].partition(":")[2], 16)
        for fields in map(str.split, entries)
        if fields[3] == "0A" and fields[9] in owned
    }


def socket_hops(ports, pids, *, incumbent):
    public, mcp, conventional_engine, private_mcp = ports
    engine_ports = _listening_tcp_ports(pids["engine"][0])
    app_ports = _listening_tcp_ports(pids["app"][0])
    if not incumbent:
        engine_ports.remove(private_mcp)
    if len(engine_ports) != 1 or len(app_ports) != 1:
        raise ValueError("expected one engine browser listener and one managed listener")
    engine, = engine_ports
    app, = app_ports
    if incumbent and engine != conventional_engine:
        raise ValueError("incumbent browser backhaul did not use its assigned port")
    return {
        public: ("public_tcp", "nginx" if incumbent else "edge", "client"),
        mcp: ("public_mcp", "nginx", "client"),
        engine: ("browser_backhaul", "engine", "nginx" if incumbent else "edge"),
        app: ("managed_app", "app", "engine"),
        **({private_mcp: ("mcp_backhaul", "engine", "nginx")} if not incumbent else {}),
    }


def _rows(*args):
    output = subprocess.run(
        ["ss", "-H", "-O", "-n", "-m", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=2,
    ).stdout
    return output.splitlines()


def _port(address):
    return int(address.rsplit(":", 1)[1]) if not address.endswith(":*") else 0


def _memory(line):
    memory = _SOCKET_MEMORY.search(line)
    if not memory:
        raise ValueError("ss omitted kernel socket memory")
    result = {}
    for field in memory[1].split(","):
        key = field.rstrip("0123456789")
        if key in _MEMORY_FIELDS:
            result[_MEMORY_FIELDS[key]] = int(field[len(key):])
    if len(result) != len(_MEMORY_FIELDS):
        raise ValueError("ss omitted a required socket memory field")
    return result


def snapshot(hops, *, incumbent, tcp_unsent=False):
    groups = {}
    options = ("-i",) if tcp_unsent else ()
    for line in _rows("-t", *options, "state", "established"):
        receive, transmit, local, peer, _ = line.split(maxsplit=4)
        local_port, peer_port = _port(local), _port(peer)
        if local_port in hops:
            hop, component, _ = hops[local_port]
            key = f"{hop}:{component}"
        elif peer_port in hops:
            hop, _, component = hops[peer_port]
            key = f"{hop}:{component}"
        else:
            continue
        fields = {
            "receive_queue_bytes": int(receive),
            "transmit_queue_bytes": int(transmit),
            **_memory(line),
        }
        if tcp_unsent:
            # Pinned Linux/iproute2 omits tcpi_notsent_bytes when it is zero.
            unsent = _TCP_NOT_SENT.search(line)
            fields["transmit_unsent_bytes"] = int(unsent[1]) if unsent else 0
        groups.setdefault(key, []).append(fields)
    if not incumbent:
        browser, = (port for port, hop in hops.items() if hop[0] == "public_tcp")
        for line in _rows("-u", "-a"):
            _, _, _, local, _, _ = line.split(maxsplit=5)
            if _port(local) == browser:
                groups.setdefault("public_udp:edge", []).append(_memory(line))
    return groups


def summarize(samples):
    by_hop = defaultdict(list)
    for sample in samples:
        for hop, sockets in sample.get("socket_memory", {}).items():
            if sockets:
                by_hop[hop].append(sockets)
    return {
        hop: {
            "samples_with_sockets": len(groups),
            "max_observed_sockets": max(map(len, groups)),
            "fields": {
                field: {
                    "min_single_socket": min(sock[field] for group in groups for sock in group),
                    "max_single_socket": max(sock[field] for group in groups for sock in group),
                    "max_simultaneous_sum": max(sum(sock[field] for sock in group) for group in groups),
                }
                for field in groups[0][0]
            },
        }
        for hop, groups in by_hop.items()
    }
