# Go lab resource bounds

The Go profile stays opt-in. Its TCP and QUIC listeners share 32
connection permits. HTTP/2 advertises 16 concurrent streams and
HTTP/3 grants 16 bidirectional request streams per connection.
The edge admits 64 simultaneous HTTP exchanges across all connections.
At exchange capacity it sends HTTP 503 before forwarding the request.
App Engine separately admits 16 authorized managed proxy exchanges
per identity across protocols and leases. An application overload
refuses the 17th distinct managed execution for that app. A ready
execution matching the requested scope remains reusable.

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

Repeat the [isolated runner setup](http3-resource-policy.md#reproduce)
against this checkout. Pass `--execution-capacity-only` to run the
separate execution fixture. The normal verifier records the capacity
and pressure checks, then runs the five-minute warm-up and 30-minute
candidate profile. Keep its observation files in container tmpfs until
the runner exits.
