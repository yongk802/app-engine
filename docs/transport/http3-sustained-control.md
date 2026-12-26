# Sustained HTTP/2 incumbent control and buffer accounting

This receipt covers the standalone App Engine lab on one reference host.
The Go profile requires explicit activation. The incumbent uses
the default conventional profile.

## Comparison design

Both arms ran on Apple M4 Max, on four available Linux ARM64 vCPUs in the
same Debian image, with Python 3.15.2 and OpenSSL 3.5.10. They used the same
publicly trusted leaf, managed fixture, signed owner and player, and one shared
application execution. Both used five minutes of warm-up and 30 minutes of
measurement with zero injected loss. Each lane maintained eight SSE workers
with 24 events of 8 KiB at 40 ms intervals, offered ten shorts per second,
and scheduled one digest-verified 1 MiB upload every five seconds. SSE
completion required all expected events. The application and engine both
ran on loopback. Both preflights verified public MCP with the separate
Nginx client-certificate and bearer gateway. No MCP workload ran during
the measurement window.

The incumbent uses two independent HTTP/2 TCP connections to Nginx 1.26.3.
The prior Go receipt uses HTTP/3 for the owner and HTTP/2 for the player.
The workload clients require matching ALPN, TLS 1.3 with X25519MLKEM768,
and public-chain verification. The incumbent launcher uses default
Uvicorn/FastAPI, with cleartext HTTP/1.1 from Nginx to Uvicorn on loopback.
The Go profile uses HTTP/1.1 over per-generation hybrid mTLS on that hop
and a separate authenticated Nginx-to-Uvicorn MCP hop. Both engines proxy
to the fixture over loopback HTTP/1.1. The incumbent uses HTTP/1.1 upstream
keepalive with 32 idle entries and disables request and response spooling
on the benchmark browser route. The frontend advertises 16 H2 streams per
connection, allows the run to keep connections warm without the default
request-count rollover, and uses an 8 MiB request-body limit to admit the
common 6 MiB pressure probe. The Go bridge opens a fresh backhaul socket for
managed app operations. The standard conventional engine access log and
the Nginx negotiation access log were enabled on that arm. The Go engine
disables browser backhaul access logging.

This is a matched **workload** comparison of two topologies. Differences
include the proxy, logging, the private-hop TLS policy, and reuse patterns.
The candidate arm is the previously saved `745a0a9` run. The source
thereafter added a Go-only per-app execution limit. It does not change
the control's one shared app execution. One historical candidate and
one control run provide descriptive evidence. The frozen paired
performance verdict requires the full block design and impairment
profile. See the [sustained and paired gates](acceptance-gates.md).

Incumbent completed **66,286 of 66,317** measured offers with 31 unexpected outcomes (0.047%).
Go completed **66,442 of 66,465** measured offers with 23 unexpected outcomes (0.035%).
Every unexpected outcome was HTTP 502. Across both arms these requests began
within 7 ms of a scheduled five-second upload boundary and returned within
21 ms. The receipts establish the timing correlation. They contain no
per-hop cause for the 502s.

| Identity and workload | Incumbent succeeded / offered | Go succeeded / offered | Incumbent P95 (ms) | Go P95 (ms) |
| --- | ---: | ---: | ---: | ---: |
| Owner, SSE first event | 14,797 / 14,797 | 14,870 / 14,870 | 14.84 | 71.04 |
| Owner, short request | 17,992 / 18,000 | 17,993 / 18,000 | 9.78 | 55.06 |
| Owner, 1 MiB upload | 358 / 360 | 357 / 360 | 16.80 | 77.15 |
| Player, SSE first event | 14,799 / 14,800 | 14,875 / 14,875 | 14.61 | 70.96 |
| Player, short request | 17,991 / 18,000 | 17,991 / 18,000 | 9.85 | 54.79 |
| Player, 1 MiB upload | 349 / 360 | 356 / 360 | 16.68 | 73.40 |

Incumbent reached 8/8 live SSE streams for owner/player, with means 7.93/7.93.
Go reached 8/8 live SSE streams for owner/player, with means 7.56/7.56.

| Role | Incumbent RSS first → last (MiB) | Go RSS first → last (MiB) | Incumbent CPU (s) | Go CPU (s) |
| --- | ---: | ---: | ---: | ---: |
| Nginx | 18.65 → 18.75 | 17.56 → 17.56 | 58.41 | 0.00 |
| App Engine | 79.92 → 79.97 | 95.34 → 96.73 | 235.12 | 300.86 |
| Go edge | — | 20.35 → 21.42 | — | 184.01 |
| Managed app | 54.00 → 54.27 | 53.25 → 53.56 | 71.00 | 70.21 |
| Conservative sum | 152.69 → 152.99 | 186.40 → 189.14 | 364.53 | 555.08 |

CPU seconds per 1,000 completed requests were **5.50 incumbent** and **8.35 Go**,
a 52% increase for Go at this mix. Go P95 was 4.4 to 5.6 times the incumbent
across the six rows. Both arms met every RSS growth threshold with 60 samples
in each five-minute RSS window. The greatest observer heartbeat gap was 2.006 s
for the incumbent and 2.012 s for Go. Both closed their two signed leases,
reaped the shared fixture process and stopped with zero lab processes remaining.

[Incumbent receipt](../../benchmarks/results/2026-12-26-http3-sustained-control.json) · [Incumbent raw receipts](../../benchmarks/results/2026-12-26-http3-sustained-control) · [Go sustained receipt](../../benchmarks/results/2026-12-26-http3-resource-bounds.json)

## Provider and private-hop buffer accounting

The 192 KiB per-stream charge is 128 KiB in H2/H3 receive credit plus two
32 KiB edge copy allowances. The 16 MiB aggregate reserve is 32 connection
credits at 384 KiB plus 64 exchange allowances at 64 KiB.
The per-stream receive credit is already inside its connection credit.
The 32 KiB request read limit caps an individual read. The reverse proxy
uses one 32 KiB response buffer per synchronous copy, with up to 64
allocated and reusable. These are the explicitly charged edge resources.
Headers, TLS staging, outgoing provider retransmission state, and
kernel socket memory have distinct accounting. See the
[edge configuration](../../scripts/http3-edge/main.go),
[reservation](../../scripts/http3-edge/resource_bounds.go) and
[proxy and private connection policy](../../scripts/http3-edge/bridge.go).

| Layer and direction | Configured limits and scope |
| --- | --- |
| Go H2 frontend, upload | 128 KiB stream and 384 KiB connection receive credits. H2 maximum read frame size is 16 KiB. Header parsing has a separate 64 KiB configured limit. These are protocol or parser limits. |
| Go H2 frontend, download | Peer flow control and synchronous response writes bound app-driven progress. The Go TLS record plaintext limit is 16 KiB. The TLS implementation also holds record input/output and handshake state. A TLS record limit alone provides no total allocation bound. |
| Go H3 frontend, upload and download | Receive credits match H2. quic-go v0.67.0 bounds the ordinary packet buffer at 1,452 B, GSO packet buffers at 20 KiB, the send queue at eight entries per connection, and its out-of-order crypto stream buffer at 16 KiB per crypto stream. The congestion-window maximum is 10,000 packets, new sending stops at 20,000 outstanding packets, and tracking has a 25,000-packet limit. The default incoming unidirectional stream limit is 100 per connection, distinct from the 16 bidirectional request streams. Packet slots, congestion in flight and retransmission state use different accounting. No whole-provider retransmission occupancy was measured. |
| Go to engine browser backhaul, both directions | HTTP/1.1 over mTLS. Go permits up to 128 backend TCP sockets across the transports and 32 cached idle sockets for the reusable path. HTTP/1 buffers default to 4 KiB of buffered I/O each way. Managed calls use fresh TLS connections. The engine side uses CPython asyncio TLS with a 256 KiB receive scratch buffer and read/write flow-control high-water thresholds of 256/512 KiB. The TLS read and write BIOs and the TCP socket have separate state. The asyncio thresholds can be crossed by a callback or a write before flow control applies. |
| Nginx frontend, upload | HTTP/2 body preread is 64 KiB per request and receive scratch is 256 KiB per worker. In the streaming request path the body buffer is sized to hold the initial stream window, 64 KiB here. The v1.26.3 receive credit at connection level is 2³¹−1 bytes, a wire allowance distinct from those buffers. The control disabled browser request spooling. The 8 MiB body limit governs admission, and App Engine counts the same body quota as it pulls bytes. |
| Nginx frontend, download and engine backhaul | HTTP/2 response chunks default to 8 KiB and Nginx SSL send buffering to 16 KiB. The unbuffered proxy uses a one-page upstream read buffer (4 KiB on this image). The upstream browser hop has plain TCP socket queues in both directions. Nginx's OpenSSL allocation and kernel socket memory are separate from the listed Nginx buffers. |
| Engine Uvicorn and managed gateway, upload | Pinned Uvicorn 0.54.0 selects h11 0.16.0 with CPython asyncio. Its HTTP body high-water mark pauses reads after 64 KiB and can overshoot by incoming data already delivered. The gateway pulls request body chunks through an async iterator to httpx. |
| Engine managed gateway and app, download | httpcore 1.0.9 reads at most 64 KiB per HTTP/1 body read. The fixture yields one event at a time and the gateway awaits downstream sends. The asyncio write buffer, parser state, app object encoding, and kernel queues are separate. There is no combined per-stream byte counter for this hop. |
| Dedicated MCP path | The public Nginx mTLS gateway is present in both arms. The candidate adds a second, private mTLS connection with the same asyncio TLS behavior to the one engine process. The generated gateway inherits Nginx request and response buffering and a one-page response header buffer with eight one-page response buffers. The engine enforces its 256 KiB body limit on /api/mcp. MCP completed its authentication/version preflight outside both the sustained workload and the slow-reader probes. The private MCP hop has configuration evidence only for this receipt. |

Sources for provider values and their units are the
[pinned Go HTTP/1 transport](https://github.com/golang/go/blob/go1.27.2/src/net/http/transport.go),
[Go TLS record limits](https://github.com/golang/go/blob/go1.27.2/src/crypto/tls/common.go),
[quic-go packet limits](https://github.com/quic-go/quic-go/blob/v0.67.0/internal/protocol/params.go),
[quic-go send queue](https://github.com/quic-go/quic-go/blob/v0.67.0/send_queue.go),
[CPython asyncio TLS](https://github.com/python/cpython/blob/v3.15.2/Lib/asyncio/sslproto.py),
[CPython flow-control constants](https://github.com/python/cpython/blob/v3.15.2/Lib/asyncio/constants.py),
[Uvicorn h11 receive loop](https://github.com/encode/uvicorn/blob/0.54.0/uvicorn/protocols/http/h11_impl.py),
[httpcore HTTP/1.1](https://github.com/encode/httpcore/blob/1.0.9/httpcore/_async/http11.py),
[Nginx HTTP/2 directives](https://nginx.org/en/docs/http/ngx_http_v2_module.html),
[Nginx 1.26.3 H2 receive path](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/v2/ngx_http_v2.c),
[Nginx proxy](https://nginx.org/en/docs/http/ngx_http_proxy_module.html),
[Nginx TLS](https://nginx.org/en/docs/http/ngx_http_ssl_module.html)
[MCP gateway template](../../scripts/setup-mtls.sh),
[App Engine request limits](../../app_engine/request_limits.py)
and the [App Engine gateway](../../app_engine/gateway.py).

The full runs and short socket diagnostics used the same producer and pressure
client. In each probe the producer paused across two observations 300 ms apart
while a sibling request still completed. The client read 4 KiB before pausing.

| Probe | Source | Events before pause (of 200) | Cancellation observed (ms) | Verified upload (MiB) |
| --- | --- | ---: | ---: | ---: |
| Incumbent H2 | full run | 113 | 3.90 | 6 |
| Go H2 | full run | 141 | 47.21 | 6 |
| Go H3 | full run | 137 | 48.33 | 6 |
| Incumbent H2 | socket diagnostic | 142 | 12.81 | 6 |
| Go H2 | socket diagnostic | 141 | 43.99 | 6 |
| Go H3 | socket diagnostic | 137 | 47.04 | 6 |

The pressure samples below report maxima per individual service-side socket, in MiB.

| Probe / socket side | RX queue | TX queue | Effective RX limit | Effective TX limit |
| --- | ---: | ---: | ---: | ---: |
| Incumbent H2 / browser_backhaul:engine | 0.000 | 3.997 | 2.140 | 4.000 |
| Incumbent H2 / browser_backhaul:nginx | 0.205 | 0.000 | 0.247 | 2.505 |
| Incumbent H2 / managed_app:app | 0.000 | 3.997 | 1.112 | 4.000 |
| Incumbent H2 / managed_app:engine | 0.471 | 0.000 | 0.784 | 2.505 |
| Incumbent H2 / public_tcp:nginx | 0.000 | 0.000 | 0.125 | 2.505 |
| Go H2 / browser_backhaul:edge | 0.037 | 0.156 | 0.125 | 2.505 |
| Go H2 / browser_backhaul:engine | 0.141 | 2.467 | 5.110 | 2.505 |
| Go H2 / managed_app:app | 0.000 | 3.992 | 0.685 | 4.000 |
| Go H2 / managed_app:engine | 1.577 | 0.000 | 1.639 | 2.505 |
| Go H2 / public_tcp:edge | 0.000 | 0.004 | 0.946 | 2.505 |
| Go H3 / browser_backhaul:edge | 0.037 | 0.000 | 0.125 | 2.505 |
| Go H3 / browser_backhaul:engine | 0.000 | 2.467 | 4.391 | 2.505 |
| Go H3 / managed_app:app | 0.000 | 3.674 | 2.185 | 4.000 |
| Go H3 / managed_app:engine | 1.608 | 0.000 | 1.645 | 2.505 |
| Go H3 / public_udp:edge | — | — | 8.000 | 8.000 |

The rows above use the highest sampled value in each column. The kernel
showed up to **2.47 MiB** queued on a single Go browser backhaul socket in
the engine-to-edge direction, and up to **3.99 MiB** queued on a single
managed-app sender socket. The incumbent accumulated up to **4.00 MiB**
on each private hop, using separate per-hop maxima. The Go UDP listener had
effective **8 MiB RX and TX** allowances for the shared socket, with no
observed drops and zero sampled receive/send charges in the pressure probe.
The provider requests at least 7 MiB on Linux and the lab kernel records
4 MiB maximum user settings in each direction. Linux reports effective
socket buffer sizes using doubled values for bookkeeping. See the
[quic-go Linux UDP buffer target](https://github.com/quic-go/quic-go/blob/v0.67.0/internal/udp/conn_linux.go)
and [Linux socket options](https://man7.org/linux/man-pages/man7/socket.7.html).

Kernel thresholds are effective per socket. Linux reports memory charged to
a socket, receive/send buffer limits, backlog and drops separately from TCP
sequence-space queue lengths. Separate endpoints can reflect the same bytes
in flight. Use per-side instantaneous maxima and separate memory fields.
Buffer limits, resident memory and sampled queue lengths are separate
measurements. The brief upload may complete between samples. See
[Linux socket diagnostics](https://man7.org/linux/man-pages/man7/sock_diag.7.html).

[Incumbent socket summary](../../benchmarks/results/2026-12-26-http3-sustained-control/socket-control-summary.json) ·
[Go socket summary](../../benchmarks/results/2026-12-26-http3-sustained-control/socket-go-summary.json)

P04 remains open. The matched control, RSS checks, cleanup, and sampled
kernel accounting are recorded. A full combined pending-payload bound for
the provider and private application chain still needs evidence, including
TLS staging and outgoing QUIC retransmission occupancy under pressure.
The observed kernel queues show why the edge's 16 MiB reservation and an
end-to-end payload bound require separate evidence. Both arms also recorded
unexpected HTTP 502s, so these runs do not establish a performance
qualification pass. The [live-buffer follow-up](http3-live-buffers.md)
reports the observed TLS staging, QUIC retransmission queues and TCP
not-yet-sent backlog against the end-to-end byte limits.

## Reproduce

Follow the [networkless resource-lab setup](http3-resource-policy.md#reproduce)
and keep observations on tmpfs until each run exits. To collect the
incumbent, build the resource client as shown there and replace
`--edge /tools/edge` with `--incumbent`. Keep the default 300-second
warm-up and 1,800-second measurement. Use `--socket-memory --warmup 2
--measure 8 --sample 0.25` with each arm in an independent diagnostic run.
The kernel observer uses `ss` from the pinned container image and assigns
sockets to hops by configured or discovered listener ports. It archives
counts and byte values without IPs, ports, or request identifiers. Run
`scripts/summarize_http3_resource_policy.py` against each raw directory
to reproduce the summaries.
