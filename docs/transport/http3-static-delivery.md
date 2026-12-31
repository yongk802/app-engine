# Static delivery experiments

**Decision stays on hold.** These separate experiments investigate the
[conventional regression](http3-reference-series.md). Follow the
[registered plan](../superpowers/specs/2026-12-31-http3-static-delivery.md)
and keep the [qualification gates](acceptance-gates.md) unchanged.
All arms run only in a private lab. No change to the default server.

The [20-block confirmation](http3-delivery-confirmation.md) adds the
corrected file reader and H3 identity path. It compares them with
the stock, incumbent and Caddy controls on their respective hosts.

## Instrumented control

Source `ce2add450ad04d41c326eb209d27bf5a4693fb04`, [raw counters and client records](../../benchmarks/results/http3-static-delivery/meter-stock-01.json.gz)
(SHA-256 `1112f9a02173b536453f080eff7c707172aa3e5c29ef155c670e955e7dedd14a`). On the M4 Max,
12 isolated launches used four workers, warm and fresh H1 and H2 with
32 timed requests per launch and four additional primes per warm launch.
All 384 timed and 24 prime responses verified. All engines and edges
released their listeners. Each edge verified private TLS 1.3 with a
validated peer chain, X25519MLKEM768 and no resumption on each response.
The same client checks the frontend negotiation and the entire response
payload. Counts include primes, exclude the startup probe, and combine
all launches for the indicated workload.

| Workload | Responses | Private handshakes | Reuses | Mean handshake wall time | Body reads | Body writes | Flush calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Static JSON and file, each 1 MiB | 272 | 272 | 0 | 2.020 ms | 17,408 | 17,408 | 17,680 |
| Small engine JSON | 136 | 16 | 120 | 1.442 ms | 136 | 136 | 271 |

For the large responses there were **64 writes and 65 flush calls per
MiB on average**, with no positive writes of 4 KiB or less. The private
TLS reader delivered 16 KiB on average. The edge's immediate flush
policy also flushes headers. This points to regular fragmentation
between the private TLS reads and the 32 KiB response buffer. It gives
a reason to test two-read coalescing after first data. Header and body
flushes can overlap. Proxy calls do not measure wire frames or packets.

A fresh private connection for every static transfer is intentional
in the original bridge. The general transport can retry a request on
a stale connection, and a URL that looks static can dispatch application
code. The second experiment must preserve single-attempt forwarding
and access checks. Elapsed handshakes can overlap across workers.
Neither their sum nor these instrumented timings establish CPU savings.

### Reproduction

Use the [reference environment](http3-reference-cells.md), pinned client
and an unused output path inside private scratch. In a clean isolated
checkout at the stated source with the pinned offline toolchain run

```sh
"$py" -B scripts/run_http3_delivery_profile.py --client "$client" \
    --name stock --output "$scratch/meter-stock-01"
```

The [runner](../../scripts/run_http3_delivery_profile.py) builds the edge
with `appengine_deliveryprofile`, verifies the clean binary and fixture
sources, then saves `result.json.gz` even on a stopped attempt. The
reader accepts only the fixed numeric shutdown schema. Temporary keys,
host paths and raw logs stay out of the result. The profile cannot be
used to grade an uninstrumented comparison.

## Delivery only

At `8273467bc64a6b7ebe042c65784629221119edcd` the [batch profile](../../benchmarks/results/http3-static-delivery/meter-batch-01.json.gz)
(SHA-256 `c7c04501b43fc9119b2fe0151f44c734ca4e8c7fc782171475dde93cd3c8ddfc`) completed
the same 12 cells with 384 verified timed and 24 verified prime responses.
Use the same command with `--name batch` and a new directory. The
runner selects the `appengine_staticbatch` tag and explicitly sets
`APP_ENGINE_HTTP3_STATIC_LAB=1` only on the disposable engine.

| Per large transfer, including primes | Stock | Batch |
| --- | ---: | ---: |
| Private handshakes | 1 | 1 |
| Positive private body reads | 64 | 64 |
| Proxy body writes | 64 | 33 |
| Proxy flush attempts | 65 | 34 |

The engine confirmed all 272 large transfers and none of the 136 small
responses. Writes fell 48.4% and flush attempts 47.7%. Metadata still used
one body write per response. These are call counts only. Handshake time
and CPU varied between launches. The plain-binary comparison below is
needed to attribute a performance effect.

The private envelope may request evidence only in the explicit standalone
hybrid profile. An untagged edge rejects the lab option. Both the edge and
engine check the request. The engine checks access, app origin, discovery,
containment and direct regular file dispatch before emitting an internal
request-bound proof. Denials, backend replies, aliases, directory index
fallbacks and managed routes cannot enroll. The edge requires matching
SNI, authority and path, a verified private TLS response, one matching
MIME type and a fixed 64 KiB–16 MiB body, then strips proof fields from
outbound headers, informational responses and trailers. Initial scope is
bodyless credential-free H1/H2 GET on a single local app JSON or binary
file. Range, conditional, compressed, credit, gateway and streaming
paths stay outside. The first read is unchanged. Following reads combine
up to two fragments in the same 32 KiB buffer. There is no extra producer
or second loan. Disable the flag and use a standard untagged edge to
roll back. Standard startup keeps conventional Uvicorn.

## Private connection reuse

The `appengine_staticlease` tag enables a distinct treatment, selected
with `--name lease`. Use `--name both` for coalescing plus leases. Neither
requires the earlier managed read experiment. Combining either with
managed read reuse in the static profile is rejected.

The edge holds at most one idle HTTP/1.1 socket per frontend and 16
such sockets across all frontends. Metadata retains the other 16 idle
slots. Handshakes and all other private connections share the original
128-socket limit. Reuse requires the same frontend, canonical authority,
path and allowed header values. Each attempt has a new authenticated
envelope and request ID. No session tickets or automatic retries. Idle
expiry is one second, absolute expiry ten seconds. Expiry is checked at
checkout and return. A connection with an active request never accepts
a concurrent request.

A changed binding cannot enter dynamic execution on a leased socket.
The engine repeats the normal checks and refuses an entry point, alias
or index fallback on that socket. A fresh probe may return the ordinary
dynamic result but cannot retain the connection. Downstream short writes,
failed flushes, closed clients, cancellation, access failure or invalid
proof retire the socket. A known-dead idle socket can be replaced before
dispatch. A lost reply fails that exchange with no second attempt.

### Preliminary measurements and a corrected regression

At `817699bd9074a1366f8f8bc8e9f28d0b9a8c632c`, the
[lease profile](../../benchmarks/results/http3-static-delivery/meter-lease-01.json.gz)
and [combined profile](../../benchmarks/results/http3-static-delivery/meter-both-01.json.gz)
both completed 12 launches and 408 verified exchanges. Private handshakes
for warm large transfers fell from 144 to 16 including primes. All 128
fresh large transfers required new private handshakes. The combined arm
also reduced body writes to 33 per MiB. All private read and socket
counts returned to zero. Digests are pinned in the
[replay tests](../../tests/test_http3_static_delivery_records.py).

Those workloads did not change files. Independent review identified a
compatibility error in this revision. The new regression test reproduced
two incorrect 502 responses when an enrolled 64 KiB file was replaced
with a 32 KiB or zero-byte file. A valid response outside the size bounds
now passes through without batching and the connection retires. Missing
proof or invalid framing on a reused success still fails closed. Both
replacements, changed permissions, changed credentials, missing and stale
proof, interrupted bodies, lost replies, known-closed sockets and failed
downstream writes are covered in the
[lease tests](../../scripts/http3-edge/static_lease_test.go).

### Pre-fix measurement discrepancy on the metadata control

At `f0d6bd3e41bb68760333d279601a334e7ed36bd4` after the resize correction,
the [stock](../../benchmarks/results/http3-static-delivery/meter-stock-02.json.gz) fresh H2 and
[batch](../../benchmarks/results/http3-static-delivery/meter-batch-02.json.gz) warm H1 small
metadata checks failed the original accounting rule. The first saw
32 responses, four dials and 29 reuse events. The second saw 36 responses,
four dials and 33 reuse events. Client bytes, statuses and negotiations
verified in both. The [lease](../../benchmarks/results/http3-static-delivery/meter-lease-02.json.gz)
and [combined](../../benchmarks/results/http3-static-delivery/meter-both-02.json.gz) attempts
completed. Neither failed observation is promoted to a pass.

Go 1.27.5 `net/http/transport.go` races `queueForIdleConn` with dialing.
An in-progress dial can complete after an idle socket has served the
request. The pool may then add that new connection to its idle list.
`TestDeliveryPoolCanDialAndReuseForOneRequest` holds a second dial while
the first private socket becomes idle. It reproduces exactly two written
requests, two hybrid handshakes, one fresh assignment and one reuse.
The earlier records lack the events to prove this explanation for those
individual exchanges.

The revised diagnostic counts `WroteRequest` and both kinds of `GotConn`
assignment, plus a dial started and reuse observed on the same trace.
Require one successful private write per transfer. New assignments,
pool reuses and explicit lease checkouts must total the transfer count.
Successful TLS dials must equal new assignments plus new explicit leases
and the measured overlap. This overlap is allowed only for metadata.
Cold static transfers must have zero lease hits. The original screen
and release thresholds are unchanged.

### Corrected four-way check

At `f52f75a0b760b8e55d2ea0b00a331845dfd76de6` all 48 launches completed.
All 1,536 timed and 96 prime responses passed the byte, protocol, policy
and resource checks. Each transfer generated exactly one private request
write. The stock and batch controls each measured one simultaneous dial
and reuse in their 136 small metadata responses. There were no such
overlaps in the static responses. Every launch released its listeners
and the lease builds reported zero active or parked reads and zero
remaining private sockets at shutdown.

| Treatment | Warm static handshakes (144 transfers) | Fresh static handshakes (128 transfers) | Body writes per MiB | Flushes per MiB |
| --- | ---: | ---: | ---: | ---: |
| [Stock](../../benchmarks/results/http3-static-delivery/meter-stock-03.json.gz) | 144 | 128 | 64 | 65 |
| [Batch](../../benchmarks/results/http3-static-delivery/meter-batch-03.json.gz) | 144 | 128 | 33 | 34 |
| [Lease](../../benchmarks/results/http3-static-delivery/meter-lease-03.json.gz) | 16 | 128 | 64 | 65 |
| [Both](../../benchmarks/results/http3-static-delivery/meter-both-03.json.gz) | 16 | 128 | 33 | 34 |

All four arms measured 16 metadata handshakes and 136 metadata body
writes. Each lease-enabled build reduced warm static handshakes by
88.9% including primes. Neither changed the requirement for a new
handshake when the frontend closed.

## Ten-block conventional screen

[Design](../superpowers/specs/2026-12-31-http3-delivery-controls.md) and
[registration](../../benchmarks/results/http3-static-delivery/conventional/plan.json.gz)
`24a563a26b9e0601f701fcb6cecc005fcb900578c37b321a28a6e01a8df50ea2`.
The [runner](../../scripts/run_http3_delivery_screen.py) and Go
variants at `754f268ef77241c6da7d87142b1fe8915b84f4d4` used
the same pinned client, M4 Max, hybrid TLS, and four-worker warm profiles.
Run from that revision in a clean private checkout with the toolchain
above. Use `"$py" -B scripts/run_http3_delivery_screen.py --client "$client" --output "$scratch/screen"`.
The [analysis](../../scripts/http3_delivery_screen.py) takes that
directory as its only argument. The [replay test](../../tests/test_http3_delivery_screen_evidence.py)
pins all ten raw blocks and re-derives the [summary](../../benchmarks/results/http3-static-delivery/conventional/summary.json.gz).

All **76,800 timed requests and 1,200 primes** verified. No failed or
dropped work. All 50 paired server launches cleaned up. There were 256
timed requests per cell and ten paired blocks. Table entries are
median paired ratios with 95% bootstrap bounds. Higher throughput and
lower CPU or latency are preferable. CPU includes both serving processes.
The latency column covers the entire response. P99 is unavailable.

| Both compared with stock Go | Throughput | CPU per response | p95 |
| --- | ---: | ---: | ---: |
| H1 file | 1.374 [1.143, 1.630] | 0.764 [0.721, 0.801] | 0.722 [0.648, 1.028] |
| H1 large JSON | 0.978 [0.810, 1.205] | 0.777 [0.751, 0.812] | 1.040 [0.882, 1.241] |
| H2 file | 1.295 [1.062, 1.546] | 0.788 [0.772, 0.818] | 0.836 [0.674, 0.963] |
| H2 large JSON | 1.411 [1.024, 1.707] | 0.774 [0.756, 0.793] | 0.730 [0.530, 0.969] |

The four large CPU intervals all favor the new path. Lease-only CPU
ratios were 0.751, 0.779, 0.798 and 0.797 respectively. Adding batching
to reuse did not establish a further CPU win in any cell. It improved
H2 completion p95 on files and large JSON relative to lease alone.
Treat any apparent benefit on the unoptimized metadata path with care.
That control showed substantial variability. Intervals are per
comparison and do not provide a simultaneous guarantee.

| Both compared with incumbent nginx | Throughput | CPU per response | p95 |
| --- | ---: | ---: | ---: |
| H1 file | 0.815 [0.702, 0.988] | 1.281 [1.224, 1.298] | 1.227 [0.766, 1.733] |
| H1 large JSON | 0.916 [0.683, 1.072] | 1.230 [1.189, 1.338] | 1.087 [0.823, 1.432] |
| H1 metadata | 0.736 [0.447, 1.888] | 1.272 [1.111, 1.644] | 1.315 [0.516, 5.890] |
| H2 file | 0.921 [0.854, 1.236] | 1.431 [1.374, 1.534] | 1.059 [0.804, 1.262] |
| H2 large JSON | 1.013 [0.686, 1.592] | 1.362 [1.304, 1.488] | 1.235 [0.489, 2.009] |
| H2 metadata | 1.541 [1.009, 1.912] | 1.312 [1.207, 1.471] | 0.658 [0.351, 1.198] |

**Hold activation.** All six CPU intervals exceed 1.10 against the
secured incumbent. For example, median H2 file CPU per request was
3.03 ms at the Go edge and 4.29 ms in the engine. The corresponding
incumbent medians were 1.40 ms and 3.72 ms. Each process is higher,
with the edge contributing more of that example's difference. This
is a stack comparison. The private link in Go still has mutual TLS
while the incumbent uses a plaintext local connection. The measurements
cannot attribute all of the remaining difference to encryption.

The separately registered [Linux HTTP/3 study](http3-delivery-linux.md)
compares these four Go builds with nginx H2 and Caddy H3 on one guest.
All corrected timing requests arrived. The large-response gains over
stock Go did not establish a gain over either control.
