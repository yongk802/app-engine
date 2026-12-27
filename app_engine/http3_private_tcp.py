"""TCP policy limited to the standalone Go lab's private IPv4 listeners."""
import socket


class PrivateListener(socket.socket):
    """Set before listen, then enforce on accept independently of OS inheritance."""

    def __init__(self, *, nodelay: bool = True):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.nodelay = nodelay
        self._configure(self)

    def _configure(self, sock: socket.socket) -> None:
        if self.nodelay:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                sock.close()
                raise

    def accept(self):
        child, address = super().accept()
        self._configure(child)
        return child, address
