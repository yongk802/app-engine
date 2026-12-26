"""Private Linux socket policy for the explicitly selected HTTP/3 credit lab.

The verifier pins CPython and Uvicorn. Never change process-wide defaults or
apply these selector details to the conventional server or MCP listener.
"""

import socket
import sys

from uvicorn.protocols.http.h11_impl import H11Protocol

CHUNK = 16 * 1024


def socket_options() -> list[tuple[int, int, int]]:
    options = [
        (socket.SOL_SOCKET, socket.SO_SNDBUF, CHUNK),
        (socket.SOL_SOCKET, socket.SO_RCVBUF, CHUNK),
    ]
    if sys.platform == "linux":
        options.append((socket.IPPROTO_TCP, socket.TCP_NOTSENT_LOWAT, CHUNK // 2))
    return options


def configure_socket(sock: socket.socket) -> None:
    for level, option, value in socket_options():
        sock.setsockopt(level, option, value)


def configure_transport(transport, *, tls: bool) -> None:
    limits = {"high": CHUNK, "low": CHUNK // 4}
    transport.set_write_buffer_limits(**limits)
    if tls:
        # A watermark alone still permits the entire next recv_into callback.
        # Restrict only this TLS connection, including its raw TCP writer.
        protocol = transport._ssl_protocol
        protocol.max_size = CHUNK
        transport.set_read_buffer_limits(**limits)
        protocol._transport.set_write_buffer_limits(**limits)
    else:
        transport.max_size = CHUNK


class BoundedHTTP(H11Protocol):
    def connection_made(self, transport):
        try:
            configure_socket(transport.get_extra_info("socket"))
            configure_transport(transport, tls=transport.get_extra_info("ssl_object") is not None)
        except Exception:
            transport.abort()
            raise
        super().connection_made(transport)
