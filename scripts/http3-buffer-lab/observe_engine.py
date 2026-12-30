"""Observe the pinned asyncio SSL provider in the disposable App Engine lab."""

import atexit
import functools
import json
import os
import runpy
import sys
import time
from asyncio import sslproto
from contextlib import nullcontext
from pathlib import Path

MCP = int(os.environ["APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT"])
ENG = Path(__file__).resolve().parents[2] / "engine.py"
REPORT_INTERVAL_NS = 250_000_000
PREFIX = "app-engine buffers "


class Staging:
    def __init__(self, output=None):
        self.output = output
        self.live = {}
        self.version = 0
        self.endpoint = None
        self.directory = None
        self.gauges = {}
        self.changes = None
        self.mcp_probe = None
        self.largest = {}
        self.next_report = time.monotonic_ns() + REPORT_INTERVAL_NS

    def snapshot(self):
        # A raw selector write can drain without a TLS callback. Re-read
        # every previously occupied protocol on this event loop at both fences.
        for protocol in tuple(self.live):
            sample(protocol, staging=self)
        return {"version": self.version, "bytes": {
            name: [gauge["live_bytes"], max((row.get(name, 0) for row in self.live.values()), default=0)]
            for name, gauge in self.gauges.items()
        }}

    def update(self, protocol, values):
        if self.directory is not None and self.endpoint is None:
            from joint_probe import Responder
            self.endpoint = Responder(self.directory, "engine", self.snapshot)
        before = self.live.get(protocol, {})
        if self.changes is not None and self.changes.fast:
            if values != before:
                self._sample(protocol, before, values)
        else:
            self._individual(protocol, before, values)
        if any(values.values()):
            self.live[protocol] = values
        else:
            self.live.pop(protocol, None)
        if time.monotonic_ns() >= self.next_report:
            self.report()

    def _sample(self, protocol, before, values):
        updates = []
        for name, size in values.items():
            gauge = self.gauges.get(name)
            if gauge is None:
                gauge = self.gauges[name] = {
                    "live_bytes": 0, "window_peak_bytes": 0, "window_owner_peak_bytes": 0, "changes": 0,
                }
            old = before.get(name, 0)
            if old == size:
                continue
            self.version += 1
            gauge["changes"] += 1
            gauge["live_bytes"] += size-old
            gauge["window_peak_bytes"] = max(gauge["window_peak_bytes"], gauge["live_bytes"])
            gauge["window_owner_peak_bytes"] = max(gauge["window_owner_peak_bytes"], size)
            largest = self.largest.get(name, 0)
            if largest == old and size < old:
                largest = max((row.get(name, 0) for owner, row in self.live.items() if owner is not protocol),
                              default=0)
            self.largest[name] = max(largest, size)
            updates.append((name, old, size, gauge["live_bytes"], self.largest[name], self.version))
        if updates:
            self.changes.engine_batch(updates)
            if self.mcp_probe is not None and values.get("mcp_tls_total", 0) != before.get("mcp_tls_total", 0):
                self.mcp_probe.observe(protocol, values)

    def _individual(self, protocol, before, values):
        for name, size in values.items():
            gauge = self.gauges.setdefault(
                name,
                {"live_bytes": 0, "window_peak_bytes": 0, "window_owner_peak_bytes": 0, "changes": 0},
            )
            change = size - before.get(name, 0)
            if change:
                gauge["live_bytes"] += change
                gauge["changes"] += 1
                self.version += 1
                if self.changes:
                    largest = max((row[name] for owner, row in self.live.items()
                                   if owner is not protocol and name in row), default=0)
                    self.changes.engine(name, before.get(name, 0), size, gauge["live_bytes"],
                                        max(largest, size), self.version)
            gauge["window_peak_bytes"] = max(gauge["window_peak_bytes"], gauge["live_bytes"])
            gauge["window_owner_peak_bytes"] = max(gauge["window_owner_peak_bytes"], size)

    def clear(self, protocol):
        self.update(protocol, dict.fromkeys(self.live.get(protocol, {}), 0))

    def report(self):
        row = {"provider": "asyncio_ssl", "time_ns": time.time_ns(), "gauges": self.gauges}
        output = self.output if self.output is not None else sys.stderr
        output.write(PREFIX + json.dumps(row, separators=(",", ":")) + "\n")
        output.flush()
        for gauge in self.gauges.values():
            gauge["window_peak_bytes"] = gauge["live_bytes"]
            gauge["window_owner_peak_bytes"] = 0
            gauge["changes"] = 0
        for values in self.live.values():
            for name, size in values.items():
                field = self.gauges[name]
                field["window_owner_peak_bytes"] = max(field["window_owner_peak_bytes"], size)
        self.next_report = time.monotonic_ns() + REPORT_INTERVAL_NS


STAGING = Staging()
SAMPLE_FIELDS = {
    prefix: tuple(prefix+key for key in ("bio_input", "bio_output", "plain_write_backlog", "plain_read_pending",
                                         "tls_total", "selector_write_buffer"))
    for prefix in ("mcp_", "browser_")
}


def sample(protocol, *, staging=STAGING):
    transport = protocol._transport
    address = transport.get_extra_info("sockname") if transport is not None else None
    if not address or protocol._sslobj is None:
        staging.clear(protocol)
        return
    prefix = "mcp_" if address[1] == MCP else "browser_"
    if staging.changes is not None and staging.changes.fast:
        incoming, outgoing = protocol._incoming.pending, protocol._outgoing.pending
        backlog, pending = protocol._write_buffer_size, protocol._sslobj.pending()
        total = incoming + outgoing + backlog + pending
        sizes = incoming, outgoing, backlog, pending, total, transport.get_write_buffer_size()
        staging.update(protocol, dict(zip(SAMPLE_FIELDS[prefix], sizes, strict=True)))
        return
    values = {
        "bio_input": protocol._incoming.pending,
        "bio_output": protocol._outgoing.pending,
        "plain_write_backlog": protocol._write_buffer_size,
        "plain_read_pending": protocol._sslobj.pending(),
    }
    # OpenSSL's application-ready plaintext excludes the still encrypted
    # input BIO. Selector write buffering is reported as a separate layer.
    values["tls_total"] = sum(values.values())
    values["selector_write_buffer"] = transport.get_write_buffer_size()
    staging.update(protocol, {prefix + field: value for field, value in values.items()})


def observe(method):
    @functools.wraps(method)
    def wrapped(protocol, *args):
        sample(protocol)
        try:
            return method(protocol, *args)
        finally:
            sample(protocol)

    return wrapped


def install():
    provider = sslproto.SSLProtocol
    for name in ("_do_handshake", "_process_outgoing", "_do_read", "_do_write", "_write_appdata"):
        setattr(provider, name, observe(getattr(provider, name)))

    original = provider.connection_lost

    def lost(protocol, error):
        try:
            original(protocol, error)
        finally:
            STAGING.clear(protocol)

    provider.connection_lost = lost


def observed_transport(*, register=atexit.register, equal_expiry=False, nodelay=False):
    import httpx

    from app_engine.http3_backpressure import managed_limits, socket_options

    counts = {name: 0 for name in (
        "ConnectError", "ReadError", "WriteError", "RemoteProtocolError",
        "ConnectTimeout", "PoolTimeout", "WriteTimeout", "other", "returned_502",
    )}

    tracing = bool(os.environ.get("LAB_SCHEDULE"))
    span = nullcontext
    if tracing:
        import dispatch_engine

        span = dispatch_engine.upstream

    class ObservedTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            try:
                with span():
                    response = await super().handle_async_request(request)
            except httpx.HTTPError as exc:
                kind = type(exc).__name__
                counts[kind if kind in counts else "other"] += 1
                raise
            if tracing and (record := dispatch_engine.CURRENT.get()):
                response.stream = dispatch_engine.timed_stream(response.stream, record)
            if response.status_code == 502:
                counts["returned_502"] += 1
            return response

    limits = httpx.Limits() if equal_expiry else managed_limits()

    def report():
        policy = {"idle_expiry_s": limits.keepalive_expiry, "connect_retries": 0}
        print("app-engine private-policy " + json.dumps(policy), file=sys.stderr, flush=True)
        print("app-engine private-requests " + json.dumps(counts), file=sys.stderr, flush=True)

    register(report)
    options = socket_options()
    if nodelay:
        import socket

        options.append((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1))
    return ObservedTransport(
        trust_env=False, socket_options=options, limits=limits, retries=0,
    )


def enable_credit_experiment(directory: Path):
    # Only the networkless verifier composes these overrides. Neither the
    # public launcher nor an application can opt into them through a header.
    from app_engine import http3_lab, runtime

    if (sys.platform != "linux" or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
            or os.environ.get("APP_ENGINE_PUBLIC_APPS") != "transport-managed"
            or os.environ.get("APP_ENGINE_TRANSPORT_PROFILE") != "go-lab"
            or not directory.is_dir() or directory.resolve() != directory
            or directory.stat().st_mode & 0o777 != 0o700):
        raise SystemExit("the private credit experiment requires the isolated cooperative lab")
    mode = os.environ.get("LAB_SCHEDULE")
    nodelay = mode == "private"
    receipt = None
    if variant := os.environ.get("LAB_INSTRUMENT_COST"):
        if (not nodelay or os.environ.get("LAB_JOINT") != "1" or os.environ.get("LAB_MCP_QUEUES")
                or not (directory.parent / "queue-state").is_file()):
            raise SystemExit("observer comparison requires the isolated private queue diagnostic")
        import dispatch_engine
        import instrument_cost

        receipt = instrument_cost.install(variant, sys.modules[__name__], dispatch_engine)
    if mode in ("private", "private-control"):
        from private_tcp import Audit

        audit = Audit(nodelay)
        probe = None
        if nodelay and (directory.parent / "queue-state").is_file():
            sys.path[:0] = [str(ENG.parent / "scripts"), str(Path(__file__).resolve().parent / "isolated")]
            import queue_kernel

            probe = queue_kernel.start(directory.parent, STAGING, sample)
            atexit.register(probe.close)
            if receipt is not None:
                if not STAGING.changes.fast:
                    raise SystemExit("observer comparison requires the fast queue ledger")
                with (directory.parent / "instrument-cost.json").open("x") as output:
                    json.dump(receipt, output)
            if os.environ.get("LAB_MCP_QUEUES") == "1":
                import mcp_engine

                STAGING.mcp_probe = mcp_engine.Probe(STAGING.changes, directory.parent / "dispatch")
                atexit.register(STAGING.mcp_probe.close)
        audit.watch_clients(probe)
        http3_lab.PrivateListener = audit.listener(http3_lab.PrivateListener, lambda port: "mcp" if port == MCP else "browser")
        atexit.register(audit.write, directory.parent / "dispatch" / "engine-tcp.json")
    # Leave all historical measurement profiles, including the randomized
    # one-response comparison, on their original listener policy.
    http3_lab.run_lab = functools.partial(http3_lab.run_lab, credit_directory=directory, private_nodelay=nodelay)
    runtime.DefaultAppGateway = functools.partial(
        runtime.DefaultAppGateway,
        transport=observed_transport(equal_expiry=os.environ.get("LAB_EQUAL_EXPIRY") == "1", nodelay=nodelay),
    )


if __name__ == "__main__":
    if sys.version_info[:3] != (3, 15, 2):
        raise SystemExit("the live TLS observer requires the pinned CPython 3.15.2 lab")
    sys.path.insert(0, str(ENG.parent))
    # Python and Go previously wrote framed JSON to a shared log. A
    # newline split between two writes can corrupt both frames.
    target = os.environ.get("LAB_ASYNCIO_TELEMETRY")
    with (Path(target).open("x") if target else nullcontext(sys.stderr)) as output:
        STAGING.output = output
        install()
        if directory := os.environ.get("LAB_PRIVATE_CREDITS"):
            enable_credit_experiment(Path(directory))
            if os.environ.get("LAB_JOINT") == "1":
                STAGING.directory = Path(directory).parent / "joint"
                if mode := os.environ.get("LAB_SCHEDULE"):
                    import dispatch_engine

                    dispatch_engine.install(Path(directory).parent / "dispatch", timing=mode != "wire",
                                            paired=mode == "paired")
        try:
            runpy.run_path(str(ENG), run_name="__main__")
        finally:
            if STAGING.endpoint:
                STAGING.endpoint.close()
            STAGING.report()
