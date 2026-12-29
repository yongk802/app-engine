# Simultaneous MCP buffers and the P04 periodic check

## What the callback measurements prove

[Reproduction and rollback](../../scripts/http3-buffer-lab/isolated/README.md#mcp-gateway-buffer-measurements)
cover the [design](../superpowers/specs/2026-12-29-http3-mcp-queues.md),
[inputs](../../benchmarks/results/2026-12-29-http3-mcp-queues-inputs.json)
and the pinned worktrees. The same nginx 1.26.3 Debian executable and
OpenSSL 3.5.10 library ran on all four profiles. Two offline arm64 builds
of the [loadable filter](../../scripts/http3-buffer-lab/isolated/nginx/ngx_http_p04_module.c)
produced the same stripped module. The guest loads it only when the
private observer flag is present.

### Gateway

The single nginx worker reports lengths inside its synchronous
[request and response filter callbacks](https://nginx.org/en/docs/dev/development_guide.html).
A request observation counts the current unconsumed input chain. The
header hook counts the body already present in the upstream response
buffer. An output callback counts the chain about to be forwarded to
the client. A log callback marks HTTP completion and may follow the
client's final read. It is not a socket-close measurement. The replay
keeps all three data phases within one successful, correlated call.
The separate file range and temporary-file offset cannot earn a
memory observation. The stored offset is a logical length. The guest
uses tmpfs, whose page usage is outside the process RSS figures.

The worker reads the TCP socket, reads its own TLS counters, then
reads the socket again before returning control to nginx. The public
connection owns request and output observations. Only the private
connection can contribute the TLS and TCP readings for an upstream
header observation. Those two sockets are queried sequentially.
The worker owns the filter buffer and SSL object throughout the hook. A qualifying observation requires all three conditions on one leg.

* The active filter or upstream buffer contains memory bytes.
* OpenSSL has immediately readable application plaintext or the nginx
  TLS write buffer has pending bytes. [SSL_pending](https://docs.openssl.org/3.5/man3/SSL_pending/)
  excludes unprocessed records. The pending-data bit is not a byte
  count. A zero [BIO query](https://docs.openssl.org/3.5/man3/BIO_ctrl/)
  can also mean that the operation is unsupported.
* The repeated established TCP readings agree on cumulative receive,
  unread, unsent, outgoing, memory and drop counters. The
  [not-sent field](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/tcp.h)
  must match [SIOCOUTQNSD](https://github.com/torvalds/linux/blob/v6.18/net/ipv4/tcp.c).
  Some bytes must be unread or unsent. ACK-only bytes are ineligible.

The ingress total uses the current nginx input memory, distinct pending
plaintext in OpenSSL and unread wire bytes in the kernel at a single
callback. Ciphertext may include record overhead. Never add the BIO
queries, socket allocator charges, file offsets, separate peaks or
duplicate header and output observations. The maximum describes these
visible queues at sampled times. It cannot establish all high-water
marks or an upper bound on internal OpenSSL allocations.

As a cross-check, when four TCP readings stay unchanged across two
consecutive input callbacks and the previous plaintext queue covers
the next chunk, the decrease in ready plaintext must equal the input
chain increase. Within one sequential JSON call, cumulative filtered
bytes plus remaining ready plaintext may neither go backwards nor
exceed the content length. The final input and response totals must
also agree with the exact client byte counts.

### Private engine

A separate [engine observer](../../scripts/http3-buffer-lab/isolated/mcp_engine.py)
runs on each change of the private MCP TLS total. It brackets a direct
socket read, a connection-specific kernel diagnostic and a second
direct read with two nonblocking snapshots of the queue ledger. It
records input and output BIO bytes, pending plaintext and plaintext
write backlog. A selector backlog is tracked separately. A stable
comparison requires matching direct reads and agreement with the
middle diagnostic. Each successful measured call needs a comparable
reading with positive TLS occupancy. Connection teardown, contention
and changing state remain in the raw capture. They do not qualify.

A stronger private overlap requires the same ledger revision, live
MCP TLS bytes, unread or unsent private TCP data, positive managed
charges and entries on both managed protocols. A fully paired example
also requires every managed slot to match. Charges can cover the same
data at different boundaries. An engine overlap and a gateway overlap
are separate observations, even when they belong to one call. The
worker has no access to the engine's ledger or its identities.

The [counter replay](../../scripts/http3_mcp_queue_analysis.py)
separates TCP payload from [socket memory and cumulative drops](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/sock_diag.h).
A repeatedly observed positive counter does not represent a new loss
on each read. Loss injection applies only to the managed QUIC lane.
The MCP traffic here uses authenticated HTTP/1.1 on its dedicated
gateway, without tool execution or an MCP transport change.

## Preflights and corrective controls

The first three guests used `3bf327c`. All 22 ordinary calls succeeded
with and without the observer. All six larger calls in the instrumented
pilot returned 500 after the first 8,192 bytes. The callback traces had
no upstream for those responses. Their queue activity receives no credit.

A separate loopback HTTP control with the identical nginx executable
reproduced a permission error on a 147,456-byte body. The mode 0700
parent excluded the worker even though it owned the child directory.
The same request and four smaller controls all succeeded after relocating
only the [client body temporary directory](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_body_temp_path)
to the guest's existing nginx tmpfs. The engine root stayed private.
The isolated control checked the worker UID. The guest receipts check
the spool directory's nonzero owner, mode 0700 and terminal emptiness.

The failed pilot retained 411 of 412 engine transitions. Output at
24 bytes followed by input at 24 bytes left a 24-byte gap in serial
turnover, between established and closed socket readings. In a separate
loopback TCP control a close with unread data produced ENOTCONN and a
lookup that no longer matched the connection. This reproduces a
plausible race. The lost event's exact cause remains unknown. On the
corrected build a disconnected peer or a returned local listener can
be classified as a race only if the second direct read proves the
socket left ESTABLISHED. No raced sample may pass.

All corrected preflights used `c083d3a` and delivered 22 discovery
calls each. The larger profile pads every fourth read-only JSON-RPC
request with [permitted JSON whitespace](https://www.rfc-editor.org/rfc/rfc8259#section-2).
The parser ceiling stays at 160 KiB. Each arm uses the same versions,
authorization, 750 ms deadline and one call per second.

| Corrected run | Managed successes / offers | Eligible exact observations | Fully paired |
| --- | ---: | ---: | ---: |
| Ordinary | 729 / 729 | 4 | 0 |
| Ordinary repeat | 728 / 728 | 7 | 6 |
| Observed | 728 / 728 | 7 | 3 |
| Padded observed | 733 / 733 | 6 | 1 |
| Padded | 731 / 731 | 6 | 2 |

The first ordinary attempt failed exact-sample coverage. Its one
permitted repeat passed. Neither attempt changes the other's result.
The corrected instrumented short runs recorded 165 and 379 gateway
callbacks and 517 and 578 engine TLS transitions respectively. Each
had at least 13 stable private TCP comparisons per measured successful
call. All 48 comparable plaintext transfers agreed on 391,194 bytes
in the padded arm. There were 64 positive gateway callbacks and 29
fully paired private overlaps across its five measured large uploads.
