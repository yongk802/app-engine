# Go lab resource bounds

The Go profile stays opt-in. Its TCP and QUIC listeners share 32
connection permits. HTTP/2 advertises 16 concurrent streams and
HTTP/3 grants 16 bidirectional request streams per connection.
The edge admits 64 simultaneous HTTP exchanges across all connections.
At exchange capacity it sends HTTP 503 before forwarding the request.
App Engine separately admits 16 authorized managed proxy exchanges
per identity across protocols and leases. The runtime reserves at most
16 active managed executions per app. Preparation and startup own a
reservation. A ready execution matching the requested scope remains
reusable. After an incomplete stop the reservation stays held while
the process is still tracked.

| Accounted area | Limit |
| --- | ---: |
| Provider receive window per H2 or H3 request stream | 128 KiB |
| Provider receive window per H2 or H3 connection | 384 KiB |
| Upload read and response copy buffers | 32 KiB per direction per exchange |
| Maximum accounted per request stream | 192 KiB within the 256 KiB gate |
| Maximum accounted at the edge | 16 MiB |

The aggregate charge is 32 connection receive windows at 384 KiB plus
64 exchanges at 64 KiB. The proxy feeds the upstream from a bounded
read and uses a synchronous copy downstream. It retains at most 64
response copy buffers for reuse. On shutdown it reports the admitted
connection and exchange peaks, refusals, and allocated and idle response
buffers. The reserve is a bound on receive credits and edge copy
buffers. QUIC retransmission, TLS and kernel queues, the private
backhaul and the managed application's socket queues are outside that
reserve. The lab samples per-component TCP queue lengths and records
kernel defaults and maxima separately.

The [frozen envelope](acceptance-gates.md) and the [previous identity
admission run](http3-identity-admission.md) define the fixture and the
release gates.

## Bounded verification

- Wire checks hold 16 TCP and 16 QUIC connections concurrently, verify
  refusal on both protocols at shared capacity, and confirm that freeing
  QUIC permits another TCP connection. H2 settings and the H3 stream
  allocator verify the 16-stream limit.
- A blocking upstream fixture verifies refusal of the 65th exchange,
  recovery after release, bounded copy reads, and upstream closure when
  the downstream stops. A separate wire test holds live H2 and H3
  responses through shutdown and confirms backhaul reclamation.
- The public-chain lab uses independent connections for the per-identity
  overflow probes so transport stream admission cannot hide the HTTP
  429. It still checks the other identity and post-drain recovery.
- The public-chain pressure fixture offers up to 200 fast 64 KiB SSE
  events while the client consumes only 4 KiB. It verifies that the
  producer stops progressing during the pause, a sibling request remains
  usable, and the producer observes cancellation. Each lane then checks
  a 6 MiB upload by size and SHA-256.
- The execution fixture holds 15 distinct instances of one app, raises
  two ordinary launch requests for the last slot, reuses an existing
  scope and starts a different app at capacity. It frees a held slot,
  observes that launch stop, and verifies the rejected scope can
  recover. The existing owner API carries these preflight requests.

The previous launcher admitted both last-slot contenders, leaving
17 distinct executions active. The corrected revision `52893f1`
returned HTTP 200 for one contender and HTTP 503 with
`app_capacity_limit` for the other. Same-scope reuse, a different app,
and a replacement after release all succeeded. All fixture processes
exited. The integrated H2, H3, and mixed identity probes passed on
the alternate connection. Both slow-reader checks and full upload
digests passed in the integrated smoke run.

The integrated revision passed 83 native Python tests. Three existing
shell-wrapper tests exited 127 on both builds in the Alpine image.
The launcher resolves `/bin/sh` to `/bin/busybox` there, and invoking
the latter with a script path returns 127. The descendant cleanup test
passed with the container init process and on macOS. The isolated
Linux focused admission tests passed, and the Go suite passed with
the race detector. The active-stream
shutdown test reclaimed both backhauls in about three seconds.

[Execution before](../../benchmarks/results/2026-12-26-http3-resource-bounds/execution-before.json) ·
[Execution after](../../benchmarks/results/2026-12-26-http3-resource-bounds/execution-after.json) ·
[Integrated smoke summary](../../benchmarks/results/2026-12-26-http3-resource-bounds/integrated-smoke.json) ·
[Go wire and race checks](../../benchmarks/results/2026-12-26-http3-resource-bounds/go-wire-and-race.txt)

## Sustained edge measurement

Runtime `745a0a9` completed the five-minute warm-up and 30-minute measured
window with the public chain and strict hybrid TLS. The later integrated
revision `52893f1` adds application launch admission. It separately
passed the public-chain mixed smoke and the full per-app capacity test.
The sustained window used the edge revision with the per-identity
admission policy.

| Workload | H3 owner succeeded / offered | H2 player succeeded / offered |
| --- | ---: | ---: |
| Managed SSE | 14,870 / 14,870 | 14,875 / 14,875 |
| Short requests | 17,993 / 18,000 | 17,991 / 18,000 |
| 1 MiB uploads | 357 / 360 | 356 / 360 |

In total, 66,442 of 66,465 measured offers succeeded. The measured window recorded 23 unexpected outcomes (23 HTTP 502).
Intentional preflight refusals are recorded separately.

| Component | First window median RSS (MiB) | Last window median RSS (MiB) | Change (MiB) | CPU time (s) |
| --- | ---: | ---: | ---: | ---: |
| App Engine | 95.34 | 96.73 | +1.39 | 300.86 |
| Go edge | 20.35 | 21.42 | +1.06 | 184.01 |
| Managed app | 53.25 | 53.56 | +0.31 | 70.21 |
| Nginx | 17.56 | 17.56 | +0.00 | 0.00 |
| Conservative sum | 186.40 | 189.14 | +2.75 | 555.08 |

All components and the conservative sum passed the frozen RSS check.
Shifting the window boundaries five seconds either way preserved the verdicts.
Both open leases became unavailable after release, the app was reaped,
and no owned processes remained. The edge peak was
6 connections and 26 exchanges
over the whole lab run. It retained 25 idle
out of 25 allocated response buffers
at shutdown, with zero active connections or exchanges.

The slow-reader cancellation was observed within
47.2 ms over H2 and
48.3 ms over H3.
The managed producer held its event count steady between polls
300 ms apart on both lanes. Sampled TCP queues show additional
backhaul buffering outside the edge reserve. Full P04 still needs
the matched incumbent arm and complete accounting across the
provider and app layers. The [matched follow-up](http3-sustained-control.md)
records the incumbent run and the provider and private-hop socket
measurements, with the remaining accounting limits. Deployment and recovery
qualification remain separate.

[Machine-readable measurements](../../benchmarks/results/2026-12-26-http3-resource-bounds.json) ·
[Raw observations](../../benchmarks/results/2026-12-26-http3-resource-bounds)

## Reproduce

Repeat the [isolated runner setup](http3-resource-policy.md#reproduce)
against this checkout. Pass `--execution-capacity-only` to run the
separate execution fixture. The normal verifier records the capacity
and pressure checks, then runs the five-minute warm-up and 30-minute
candidate profile. Keep its observation files in container tmpfs until
the runner exits.
