"""Synthetic TCP/UDP observations inside the owned transport test namespaces."""
from __future__ import annotations

import json
import os
import select
import socket
import socketserver
import struct
import sys
import threading
import time
from contextlib import ExitStack

PORT = 18430
CLIENT_IP = "192.0.2.1"
SERVER_IP = "192.0.2.2"
ALTERNATE_CLIENT_IP = "192.0.2.5"
PACKET = struct.Struct("!I")
ECHO = struct.Struct("!I4sH")


class TCPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True


class TCPEcho(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        while chunk := self.request.recv(16384):
            self.request.sendall(chunk)


class UDPEcho(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        data, connection = self.request
        if len(data) == PACKET.size:
            sequence = PACKET.unpack(data)[0]
            ip, port = self.client_address
            connection.sendto(ECHO.pack(sequence, socket.inet_aton(ip), port), self.client_address)


def serve() -> None:
    with (
        TCPServer((SERVER_IP, PORT), TCPEcho) as tcp,
        socketserver.UDPServer((SERVER_IP, PORT), UDPEcho) as udp,
    ):
        thread = threading.Thread(target=udp.serve_forever, daemon=True)
        thread.start()
        tcp.serve_forever()


def receive_exact(connection: socket.socket, size: int) -> bytes:
    result = bytearray()
    while len(result) < size:
        data = connection.recv(size - len(result))
        if not data:
            raise RuntimeError("synthetic TCP echo closed early")
        result.extend(data)
    return bytes(result)


def tcp_probe() -> dict:
    samples = []
    with socket.create_connection((SERVER_IP, PORT), timeout=5) as connection:
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for _ in range(6):
            start = time.monotonic_ns()
            connection.sendall(b"app-engine-link-check")
            if receive_exact(connection, 21) != b"app-engine-link-check":
                raise RuntimeError("synthetic TCP echo payload changed")
            samples.append((time.monotonic_ns() - start) / 1e6)
        payload = b"x" * (128 * 1024)
        start = time.monotonic_ns()
        connection.sendall(payload)
        if receive_exact(connection, len(payload)) != payload:
            raise RuntimeError("synthetic TCP bulk echo payload changed")
        seconds = (time.monotonic_ns() - start) / 1e9
    return {
        "samples_ms": samples,
        "payload_bytes": len(payload),
        "bulk_round_trip_seconds": seconds,
        "echo_payload_bytes_per_second": len(payload) / seconds,
    }


def udp_probe(count: int) -> dict:
    sent = {}
    received = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.bind((CLIENT_IP, 0))
        client.setblocking(False)
        for sequence in range(count):
            sent[sequence] = time.monotonic_ns()
            client.sendto(PACKET.pack(sequence), (SERVER_IP, PORT))
            collect_until(client, sent[sequence] + 2_000_000, sent, received)
        collect_until(client, time.monotonic_ns() + 750_000_000, sent, received)
    return {
        "sent": count,
        "received": len(received),
        "missing_sequences": [sequence for sequence in sent if sequence not in received],
        "samples": [
            {"sequence": sequence, "rtt_ms": received[sequence]} for sequence in sorted(received)
        ],
    }


def collect_until(
    client: socket.socket, deadline: int, sent: dict[int, int], received: dict[int, float],
) -> None:
    while (remaining := deadline - time.monotonic_ns()) > 0:
        if not select.select([client], [], [], remaining / 1e9)[0]:
            return
        reply, peer = client.recvfrom(ECHO.size)
        if peer != (SERVER_IP, PORT) or len(reply) != ECHO.size:
            continue
        sequence, _, _ = ECHO.unpack(reply)
        if sequence in sent:
            received.setdefault(sequence, (time.monotonic_ns() - sent[sequence]) / 1e6)


def peer_change(alternate: bool) -> dict:
    """Keep one logical client socket while changing the relay's source tuple."""
    with ExitStack() as stack:
        client = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        relay = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        client.bind(("127.0.0.1", 0))
        relay.bind(("127.0.0.1", 0))
        client.settimeout(3)
        relay.settimeout(3)
        logical = client.getsockname()
        peers = []
        for sequence, address in enumerate((CLIENT_IP, ALTERNATE_CLIENT_IP if alternate else CLIENT_IP)):
            upstream = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            upstream.bind((address, 0))
            upstream.settimeout(3)
            client.sendto(PACKET.pack(sequence), relay.getsockname())
            query, caller = relay.recvfrom(PACKET.size)
            upstream.sendto(query, (SERVER_IP, PORT))
            answer, server = upstream.recvfrom(ECHO.size)
            if server != (SERVER_IP, PORT):
                raise RuntimeError("unexpected synthetic server peer")
            relay.sendto(answer, caller)
            returned, _ = client.recvfrom(ECHO.size)
            number, ip, port = ECHO.unpack(returned)
            if number != sequence:
                raise RuntimeError("synthetic UDP relay changed the request sequence")
            peers.append({"address": socket.inet_ntoa(ip), "port": port})
        return {"same_client_socket": client.getsockname() == logical, "observed_peers": peers}


def tcp_available() -> bool:
    try:
        with socket.create_connection((SERVER_IP, PORT), timeout=.25):
            return True
    except OSError:
        return False


def run_role(args: list[str]) -> int:
    # Namespace setup runs with capabilities; workload processes do not.
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    action, *parameters = args
    if action == "exec":
        os.execvpe(parameters[0], parameters, os.environ)
    if action == "server":
        serve()
        return 0
    if action == "ready":
        return 0 if tcp_available() else 1
    if action == "outage":
        result = {"tcp_available": tcp_available()}
    elif action == "observe":
        result = {"tcp": tcp_probe(), "udp": udp_probe(int(parameters[0]))}
    elif action == "peer":
        result = peer_change(parameters == ["alternate"])
    else:
        raise ValueError("unknown synthetic probe role")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_role(sys.argv[1:]))
