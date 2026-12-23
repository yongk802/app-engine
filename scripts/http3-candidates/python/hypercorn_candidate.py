"""Run the original App Engine ASGI app directly on Hypercorn in the trial lab."""

import argparse
import asyncio
import os
import signal
import ssl
import sys
from importlib import import_module
from pathlib import Path

from hypercorn.asyncio import serve
from hypercorn.config import Config

FIXTURE = Path("/tmp/http3-proxy-control")


class TrialConfig(Config):
    def create_ssl_context(self) -> ssl.SSLContext:
        tls = super().create_ssl_context()
        assert tls is not None
        tls.minimum_version = ssl.TLSVersion.TLSv1_3
        tls.maximum_version = ssl.TLSVersion.TLSv1_3
        tls.options |= ssl.OP_NO_TICKET
        tls.num_tickets = 0
        return tls


async def run(listen: str) -> None:
    sys.path.insert(0, "/opt/app-engine-incumbent")
    engine = import_module("engine")
    (FIXTURE / "in-process-version.txt").write_text(engine.ENGINE_VERSION)
    config = TrialConfig()
    config.bind = [listen]
    config.quic_bind = [listen]
    config.certfile = str(FIXTURE / "server.pem")
    config.keyfile = str(FIXTURE / "server.key")
    config.graceful_timeout = 1
    config.shutdown_timeout = 2
    config.errorlog = "-"
    stopped = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopped.set)
    await serve(engine.app, config, shutdown_trigger=stopped.wait)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", required=True)
    args = parser.parse_args()
    if args.listen != "127.0.0.1:22443" or os.environ.get("AE_LAB_SERVER_IP") != "127.0.0.1" or os.geteuid() == 0:
        parser.error("use the isolated App Engine network lab")
    asyncio.run(run(args.listen))


if __name__ == "__main__":
    main()
