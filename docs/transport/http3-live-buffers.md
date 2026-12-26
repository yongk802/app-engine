# Live TLS and QUIC buffer qualification

This receipt covers the standalone Go HTTP/3 lab. The normal launcher
selects the conventional profile by default. The tests used disposable
state and a loopback-only container with the same public leaf, private
hybrid mTLS and signed owner/player fixture as the
[sustained incumbent comparison](http3-sustained-control.md).

Lab source is `796554c` on Apple M4 Max with 4 Linux ARM64 vCPUs.
The measured window exported 359 resource observations. The independent heartbeat's longest gap was 2.009 s.

| Sustained lane | Completed / offered | Other outcomes |
| --- | ---: | --- |
| H3 owner | 33,206 / 33,222 | 16 HTTP 502 |
| H2 player | 33,220 / 33,234 | 13 HTTP 502, 1 transport error |

Conservative summed median RSS was 185.97 MiB in the first five-minute window and 186.95 MiB in the last.
Each component and the conservative sum passed the RSS growth gate.

| Sustained QUIC direction | Injected drops / datagrams | Observed injected loss |
| --- | ---: | ---: |
| Client → edge | 4,574 / 914,915 | 0.4999% |
| Edge → client | 15,362 / 3,072,566 | 0.5000% |

The packet denominator covers warm-up, measured work, and connection shutdown for the sustained client.

## Accounting boundary

P04 specifies 256 KiB of combined request and response payload per stream
and 16 MiB across the adapter. The configured edge charge is 192 KiB per
request (128 KiB receive credit plus two 32 KiB copy buffers). Its 16 MiB
aggregate consists of 32 connection receive credits at 384 KiB plus the two
copy allowances for each of 64 exchanges. A stream credit is already inside
the connection charge. These bounds cover the configured Go edge
reservation. Private TLS, application transport and kernel queues have
separate ownership. See the [frozen envelope](acceptance-gates.md) and
[edge resource evidence](http3-resource-bounds.md).

The lab builds separate instrumented executables with the same Go 1.27.2
and quic-go v0.67.0 sources. The pinned build overlays run only in the
verifier. The load client negotiates H3 for the owner and H2 for the
player, with the same certificate validation and X25519MLKEM768
requirements as the previous receipt. Long-run work is five minutes of
warm-up and 30 minutes of measured SSE, short requests and 1 MiB uploads.
The UDP shim drops every 200th QUIC datagram in each direction and reports
independent outbound and inbound denominators. This deterministic loss test
adds no delay. Its timings describe the instrumented lab.

Capacity preflights verify that the 17th authorized exchange is refused
while another identity makes progress. The slow-reader probes read 4 KiB
from a 200-event SSE response with 64 KiB events, check that the producer
pauses while a sibling is usable, cancel, and verify a 6 MiB upload
digest in the single-reader cases. The aggregate probe holds four slow
H2 and four slow H3 responses on independent HTTP/1.1 backhauls. Each
stream has a distinct probe and reports upstream cancellation before
lease release.

## What the gauges count

| Component | Live measurement |
| --- | --- |
| Go browser TCP and Go client side of private mTLS | Unread ciphertext, decrypted input, handshake input, batched writes and records handed to the TCP writer. Browser-accept and backhaul-dial TLS roles are separate. The two input views reference disjoint unread ranges of one allocation. These gauges count occupied bytes and exclude pool capacity and inactive scratch. |
| CPython private mTLS termination | Input/output MemoryBIO bytes, application-ready plaintext from SSLObject.pending, and the asyncio plaintext write backlog. The combined gauge sums these at one provider hook. Selector transport writes are recorded separately. OpenSSL-internal record allocation and scratch pages have separate ownership. |
| quic-go sender | Bytes in STREAM frames awaiting a send after loss, plus a separate gauge for STREAM payload handed to the packetizer awaiting ACK/loss disposition. The meter also counts queued CRYPTO retransmissions and CRYPTO write staging. The STREAM gauges cover both endpoints and exclude ACK/control frames, packet headers, congestion control metadata and packet-buffer capacity. |
| TCP kernel at each private hop | Socket queue and memory values by endpoint, with supplemental TCP_INFO not-yet-sent bytes. A sum includes one sender endpoint of one hop in one observation. Source and receiver views can contain the same logical data, so different hops are reported separately. |
| Dedicated MCP gateway | Authentication and version probes precede the managed workload. Inner MCP mTLS gauges are recorded separately at the engine. Outer Nginx OpenSSL staging has no concurrent MCP load in this receipt. |

Go counters update at provider buffer transitions and export window
high-water values every 250 ms. The asyncio probes observe callback
boundaries and export when activity crosses each reporting interval.
Tables use windows wholly within the named phase. High-water values from
different gauges or phases are separate observations. See
[CPython SSL buffer semantics](https://docs.python.org/3/library/ssl.html),
[OpenSSL pending plaintext](https://docs.openssl.org/3.5/man3/SSL_pending/),
[QUIC loss and acknowledgement accounting](https://www.rfc-editor.org/rfc/rfc9002.html#section-2),
[Linux TCP_INFO byte accounting](https://github.com/torvalds/linux/blob/v6.18/net/ipv4/tcp.c),
and [iproute2 socket reporting](https://github.com/iproute2/iproute2/blob/v6.15.0/misc/ss.c).

Values are KiB and show the largest individual connection or stream followed by the largest simultaneous total for that gauge.

| Provider and buffer | Sustained after warm-up, single / total | Mixed slow readers, single / total |
| --- | ---: | ---: |
| Go edge, browser TLS unread input | 40.00 / 40.00 | 0.20 / 0.20 |
| Go edge, browser TLS record write | 8.07 / 8.07 | 16.02 / 16.02 |
| Go edge, private TLS unread input | 18.00 / 68.52 | 40.00 / 88.26 |
| Go edge, private TLS record write | 16.02 / 24.04 | 1.39 / 2.77 |
| Engine, private TLS combined staging | 510.68 / 920.00 | 513.27 / 4105.65 |
| Engine, private TLS outgoing BIO | 8.06 / 8.06 | 513.27 / 4105.65 |
| Engine, private TLS incoming BIO | 510.68 / 920.00 | 1.39 / 1.39 |
| Engine, private TLS plaintext write backlog | 8.04 / 8.04 | 56.28 / 56.28 |
| Engine, private selector write queue | 0.00 / 0.00 | 105.68 / 752.70 |
| Go edge, QUIC STREAM waiting to retransmit | 1.38 / 1.38 | 0.00 / 0.00 |
| Go edge, QUIC STREAM awaiting ACK/loss | 21.58 / 28.79 | 32.00 / 32.01 |
| Load client, QUIC STREAM waiting to retransmit | 2.44 / 2.44 | 0.00 / 0.00 |
| Load client, QUIC STREAM awaiting ACK/loss | 30.79 / 30.79 | 0.19 / 0.78 |
| Go edge, QUIC CRYPTO waiting to retransmit | 0.00 / 0.00 | 0.00 / 0.00 |
| Load client, QUIC CRYPTO waiting to retransmit | 0.00 / 0.00 | 1.47 / 1.47 |

Each aggregate probe held eight distinct responses across two identities. All reported a producer pause and upstream cancellation.

| Mixed slow-reader sender | Full run Send-Q, max single / one hop (MiB) | Follow-up unsent, max single / one hop (MiB) |
| --- | ---: | ---: |
| Engine to Go edge | 2.49 / 19.47 | 2.49 / 19.76 |
| App to engine | 4.00 / 29.39 | 3.99 / 30.31 |

The full run observed 513.27 KiB in the outgoing TLS BIO on one private
HTTP/1.1 response connection. In the follow-up, unsent bytes exceeded
16 MiB in 50 of 54 socket observations on the engine-to-edge hop and in
52 of 56 observations on the app-to-engine hop. The larger one-hop
observation was 30.31 MiB of unsent bytes on the plaintext managed-app
sender. That observation excludes bytes already sent and awaiting ACKs.

**P04 end-to-end buffer check failed.** The configured Go edge reservation is 192 KiB per request and 16 MiB aggregate, within the adapter budget. One private TLS connection exceeded 256 KiB, and the not-yet-sent TCP backlog exceeded 16 MiB at a single hop across several concurrent responses. Neither counterexample sums overlapping buffers across hops.

All three authorization and admission preflights passed. Both leases were released and the app process exited. The final provider snapshots showed zero live staged bytes on the client, edge and engine. No lab processes remained.

[Provider summary](../../benchmarks/results/2026-12-26-http3-live-buffers.json) · [Sustained workload summary](../../benchmarks/results/2026-12-26-http3-live-buffers/resource-summary.json) · [TCP unsent confirmation](../../benchmarks/results/2026-12-26-http3-live-buffers/unsent-summary.json) · [Raw observations](../../benchmarks/results/2026-12-26-http3-live-buffers)

The [managed backpressure experiment](http3-backpressure.md) repeats the
two counterexamples with receiver-controlled private windows, bounded
TLS callbacks and a rollback run. Its scope is the cooperative lab.

## Reproduce

Use the Debian image and loopback-only setup from the
[resource lab instructions](http3-resource-policy.md#reproduce). Build
the two observer binaries in a scratch directory outside the checkout.
The module sources are copied locally and the overlay runner uses pinned
dependencies already present in the Go module cache.

```sh
overlay=$(python3 scripts/http3-buffer-lab/build_overlay.py "$scratch/overlay")
(
  cd scripts/http3-edge
  export GOOS=linux GOARCH=arm64 CGO_ENABLED=0 GOPROXY=off GOSUMDB=off
  go build -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/edge" .
  go build -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/resource-client" ./cmd/resource-client
)
```

Use these binaries for the verifier and append `--live-buffers --loss-every 200`
to the normal Go lab invocation. Preserve observations on tmpfs while the
lab runs. Add `--tcp-unsent --warmup 2 --measure 8 --sample 0.5` for
the short private-hop confirmation. Run
`python3 scripts/summarize_http3_live_buffers.py <raw-directory>` for
the provider receipt and `python3 scripts/summarize_http3_resource_policy.py
<raw-directory>` for the request, connection and resident-memory receipt.
