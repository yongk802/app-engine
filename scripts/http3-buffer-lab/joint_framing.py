"""Independent h11/TLS frame-size calibration on ephemeral in-memory lab peers."""
import json
import platform
import secrets
import ssl
import sys
import tempfile
from pathlib import Path

import h11

GROUP = "X25519MLKEM768"


def response():
    """Construct the same chunked HTTP/1.1 body write that Uvicorn passes to TLS."""
    server = h11.Connection(h11.SERVER)
    server.receive_data(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
    server.next_event()
    server.next_event()
    server.send(h11.Response(status_code=200, headers=[(b"content-type", b"application/octet-stream")]))

    def body(size):
        return server.send(h11.Data(data=b"x" * size))

    return body


def contexts(root):
    from app_engine.http3_lab import _backhaul_credentials, _write_private

    trust = _backhaul_credentials(root, secrets.token_hex(16), tls_profile="hybrid-required")
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cadata=trust.server_ca_pem)
    client.minimum_version = client.maximum_version = ssl.TLSVersion.TLSv1_3
    client.set_alpn_protocols(["http/1.1"])
    client.set_groups(GROUP)
    cert, key = root / "client.pem", root / "client.key"
    _write_private(cert, trust.client_cert_pem)
    _write_private(key, trust.client_key_pem)
    client.load_cert_chain(cert, key)
    cert.unlink()
    key.unlink()
    return client, trust.server_context


def handshake(client, server):
    c_in, s_in = ssl.MemoryBIO(), ssl.MemoryBIO()
    c_out, s_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    left = client.wrap_bio(c_in, c_out, server_hostname="127.0.0.1")
    right = server.wrap_bio(s_in, s_out, server_side=True)
    ready = set()
    for _ in range(12):
        for peer, outgoing, incoming in ((left, c_out, s_in), (right, s_out, c_in)):
            try:
                peer.do_handshake()
                ready.add(peer)
            except ssl.SSLWantReadError:
                pass
            if outgoing.pending:
                incoming.write(outgoing.read())
        if len(ready) == 2:
            break
    if len(ready) != 2 or c_in.pending or s_in.pending or any(
        p.version() != "TLSv1.3" or not p.getpeercert() or p.selected_alpn_protocol() != "http/1.1" for p in ready
    ):
        raise ValueError("incomplete or unverified private TLS exchange")
    return right, s_out, left, c_in


def measure():
    with tempfile.TemporaryDirectory() as private:
        server, outgoing, client, incoming = handshake(*contexts(Path(private)))
    body = response()
    data = {}
    for n in (1, 8192, 16376, 16384):
        values = []
        for _ in range(16):
            chunk = body(n)
            if outgoing.pending or server.write(chunk) != len(chunk):
                raise ValueError("unexpected partial write")
            values.append(outgoing.pending)
            incoming.write(outgoing.read())
            decoded = bytearray()
            while len(decoded) < len(chunk):
                payload = client.read(16384)
                if not payload:
                    raise ValueError("early EOF")
                decoded.extend(payload)
            if decoded != chunk or incoming.pending or client.pending():
                raise ValueError("payload validation failed")
        data[n] = {"h11_bytes": len(chunk), "tls_wire_bytes": values}
    return {
        "python": platform.python_version(), "openssl": ssl.OPENSSL_VERSION, "h11": h11.__version__,
        "alpn": server.selected_alpn_protocol(), "version": server.version(),
        "required_group": GROUP, "cipher": server.cipher()[0], "verified_both_peers": True, "sizes": data,
    }


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    print(json.dumps(measure(), indent=2, sort_keys=True))
