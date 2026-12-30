"""Independent observer alternatives for the private instrumentation diagnostic."""
import time

import httpx


def install(variant, observer, dispatch):
    """Select once, before installing the per-operation and HTTPX hooks."""
    if variant not in ("control", "stream", "tls", "both"):
        raise ValueError("unknown instrumentation diagnostic")
    original = observer.sample
    if variant in ("stream", "both"):
        dispatch.timed_stream = TimedStream
    if variant in ("tls", "both"):
        observer.sample = idle_sampler(observer)
    return {"version": 1, "variant": variant, "stream": dispatch.timed_stream is TimedStream,
            "tls": observer.sample is not original}


class TimedStream(httpx.AsyncByteStream):
    """One class with per-response state. Never capture a source in a class closure."""

    __slots__ = ("source", "span")

    def __init__(self, source, span):
        self.source = source
        self.span = span

    async def __aiter__(self):
        span = self.span
        span[3] = time.monotonic_ns()
        async for chunk in self.source:
            if chunk and not span[4]:
                span[4] = time.monotonic_ns()
            yield chunk

    async def aclose(self):
        await self.source.aclose()


def idle_sampler(observer):
    """Keep every provider read. Avoid rebuilding an unchanged, drained row."""
    original = observer.sample
    fields = observer.SAMPLE_FIELDS
    required = {prefix: frozenset(names) for prefix, names in fields.items()}

    def sample(protocol, *, staging=observer.STAGING):
        if staging.changes is None or not staging.changes.fast:
            return original(protocol, staging=staging)
        transport = protocol._transport
        address = transport.get_extra_info("sockname") if transport is not None else None
        if not address or protocol._sslobj is None:
            staging.clear(protocol)
            return
        prefix = "mcp_" if address[1] == observer.MCP else "browser_"
        incoming, outgoing = protocol._incoming.pending, protocol._outgoing.pending
        backlog, pending = protocol._write_buffer_size, protocol._sslobj.pending()
        total = incoming + outgoing + backlog + pending
        selector = transport.get_write_buffer_size()
        if (not (incoming or outgoing or backlog or pending or selector)
                and protocol not in staging.live
                and required[prefix] <= staging.gauges.keys()
                and (staging.directory is None or staging.endpoint is not None)):
            # No new gauge, mutation, retirement or responder setup. A report
            # may still be due, including peaks from another active owner.
            if observer.time.monotonic_ns() >= staging.next_report:
                staging.report()
            return
        sizes = incoming, outgoing, backlog, pending, total, selector
        staging.update(protocol, dict(zip(fields[prefix], sizes, strict=True)))

    return sample
