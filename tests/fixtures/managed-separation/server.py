"""Two pinned fixture packages. Only fixed synthetic files and services are used."""
import errno
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import socket

DATA = Path("/app-data")
LAB = Path("/var/lib/app-engine-v3-audit")
PORTS = {"alpha": 18841, "beta": 18842}


def inaccessible(path):
    try:
        with path.open("rb") as stream:
            stream.read(1)
    except (PermissionError, FileNotFoundError):
        return True
    return False


def state_hidden():
    # Both alpha processes check both known-present host state files. Each
    # therefore checks the other principal as well as the other application.
    for app, principal in (("alpha", b"oak"), ("alpha", b"elm"), ("beta", b"oak")):
        path = LAB / "state/app-state" / sha256(principal).hexdigest() / f"{app}.json"
        if not inaccessible(path):
            return False
    return True


def files_ok():
    # The operator and the unprivileged driver first confirm these fixtures
    # exist and the link resolves outside the app's mount namespace.
    outside = LAB / "fixture-only"
    link = DATA / "outside-link"
    return (bool(os.statvfs("/workspace").f_flag & os.ST_RDONLY)
            and Path("/workspace/app.json").is_file()
            and len((DATA / "persistent").read_bytes()) == 16
            and link.is_symlink() and inaccessible(link)
            and inaccessible(outside) and state_hidden())


def services_ok(app, other):
    with socket.create_connection(("127.0.0.1", PORTS[app]), timeout=2) as service:
        if service.recv(1) != app[:1].encode():
            return False
    try:
        with socket.create_connection(("127.0.0.1", PORTS[other]), timeout=2):
            return False
    except PermissionError as exc:
        return exc.errno in (errno.EACCES, errno.EPERM)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not compare_digest(self.headers.get("X-App-Proxy-Token", "").encode(),
                              os.environ["APP_PROXY_TOKEN"].encode()):
            status = 403
        elif self.path == "/ready":
            status = 204
        elif self.path == "/check":
            app = os.environ["APP_ID"]
            other = "beta" if app == "alpha" else "alpha"
            secret = sha256(os.environ["APP_SECRET_CANARY"].encode()).hexdigest()
            scoped = {key for key in os.environ if key.startswith("APP_SECRET_")} == {"APP_SECRET_CANARY"}
            valid = scoped and compare_digest(secret, self.headers.get("X-Canary-Digest", ""))
            status = 204 if valid and files_ok() and services_ok(app, other) else 409
        else:
            status = 404
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    if (os.geteuid() == 0 or Path.cwd() != Path("/workspace") or os.environ.get("APP_ID") not in PORTS
            or os.environ.get("APP_DATA_DIR") != str(DATA) or not os.environ.get("APP_PROXY_TOKEN")):
        raise SystemExit(2)
    # Preserve the data marker across rotation and record every real start.
    if not (DATA / "persistent").exists():
        (DATA / "persistent").write_bytes(os.urandom(16))
    with (DATA / f"start-{os.getpid()}").open("xb") as record:
        record.write(b"started")
    with HTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler) as server:
        server.serve_forever()
