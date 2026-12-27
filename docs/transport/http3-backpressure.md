# Managed backpressure in the standalone HTTP/3 lab

This experiment addresses the [two P04 buffer failures](http3-live-buffers.md).
Go remains off by default. The pressure profile requires a second explicit
opt-in, a loopback-only Linux namespace, a cooperative managed fixture and
the hybrid-required TLS policy. The conventional launcher, the dedicated
MCP gateway, and Atrium require no changes.

[Replayable comparison](../../benchmarks/results/2026-12-26-http3-backpressure.json) ·
[Input traces and control runs](../../benchmarks/results/2026-12-26-http3-backpressure/) ·
[Design and rollback](../superpowers/specs/2026-12-26-http3-backpressure-design.md)

The [eager producer follow-up](http3-producer-queues.md) tests what
happens when a producer hands ASGI an entire 3 MiB body. It also measures
HTTP/2 scheduling, HTTP/3 staging and QUIC send queues. The new tests
leave the sustained result below unchanged.

## Candidate result

All **66,590 measured requests** succeeded on `764bb09`, with 77,689
successful offers across warm-up, measurement and drain. There were no
unexpected refusals, scheduling misses, backhaul failures, bad digests or
HTTP 502s. The two deliberate upload cancellations were classified from
the request contexts. All three server providers reported from within
the first 101 ms through the end of the run. The longest export gap was
615 ms. The independent two-second heartbeat had a maximum gap of 2.015 s
rounded up. The 10 MiB growth check passed for every component and their
conservative sum. These results describe this managed lab only.

| Eight paused responses | Original | Candidate | Rollback | Limit |
| --- | ---: | ---: | ---: | ---: |
| Single engine TLS exchange | 525,584 B | 16,436 B | 525,584 B | 262,144 B |
| Unsent TCP, engine to edge | 20,660,340 B | 565 B | 20,722,179 B | 16,777,216 B |
| Unsent TCP, application to engine | 26,254,462 B | 32,768 B | 29,068,395 B | 16,777,216 B |

The rollback completed all 380 offers including warm-up and drain. It
restored the original 192 KiB edge reservation and reproduced both
private overflows with the same edge and client binaries as the candidate.
This verifies removal of the experiment. The old pressure behavior still
fails the buffer check.

Across the full candidate including controls and phase boundaries, the
largest observed engine TLS staging on a single connection was 73,379 B.
In the sustained phase the largest one-hop sample was 74,115 B unsent
on the app sender. After warm-up, the engine TLS peak was 27,270 B, Go's
private TLS input reached 16,516 B on one connection, and the edge and
client QUIC STREAM retransmission peaks were 1,420 B and 1,261 B.
Their corresponding single-stream peaks awaiting ACK or loss were
16,460 B and 29,577 B. Each of these is a separate gauge.

| Measured work | HTTP/2 player | HTTP/3 owner |
| --- | ---: | ---: |
| Short requests | 18,000 / 18,000 | 18,000 / 18,000 |
| 1 MiB uploads | 360 / 360 | 360 / 360 |
| Completed 24-event SSE responses | 14,938 / 14,938 | 14,932 / 14,932 |
| Short request p95 | 54.329 ms | 55.116 ms |
| First event p95 | 56.357 ms | 57.937 ms |
| Upload p50 / p95 | 71.474 / 87.030 ms | 73.220 / 100.691 ms |

The owner negotiated H3 and the player negotiated H2 with verified TLS
1.3 and X25519MLKEM768. The UDP shim dropped 4,492 of 898,419 client
datagrams (0.49999%) and 15,411 of 3,082,352 server datagrams (0.49998%).
The profile does not establish a universal speedup. For example, the
[earlier unbounded run](../../benchmarks/results/2026-12-26-http3-live-buffers/resource-summary.json)
had 57.829 ms and 59.789 ms median uploads over H2 and H3. The revised
run added about 13 ms to each median. The earlier run used a separate
schedule and had errors. Its latency samples contain only successes.

| Process | First median RSS | Last median RSS | Change | CPU seconds |
| --- | ---: | ---: | ---: | ---: |
| Engine | 96.61 MiB | 98.40 MiB | +1.79 MiB | 301.17 |
| Edge | 21.55 MiB | 21.76 MiB | +0.21 MiB | 185.88 |
| App | 55.76 MiB | 55.76 MiB | 0 MiB | 95.38 |
| Nginx | 17.63 MiB | 17.63 MiB | 0 MiB | 0.00 |
| Summed observations | 191.83 MiB | 193.50 MiB | +1.67 MiB | 582.43 |

The summed row uses the median of per-sample sums. CPU spans 1,794.705 s
between measured samples. Final live TLS and QUIC gauges reached zero.
All 77,837 edge controllers and 77,828 producer windows were released.
The edge opens a controller before managed authorization and the producer
opens a window only when the fixture receives a request. Their counts
therefore differ. At release, both original leases became unavailable,
the child exited in 545 ms and all tracked lab processes stopped.

### Saturation and recovery

Each run held 64 responses and returned 503 at the edge for both excess
requests. All 64 producers suspended, then cancelled. All four identities
recovered. The separately counted read-only drain probes received 429
when identity slots were still in use. No producer-side or extra edge
refusal occurred during those polls. Per-producer occupancy never
exceeded 32,768 bytes. Waiting tasks, active windows and outstanding
producer bytes were all zero at shutdown.

| Saturation run | Simultaneous producer bytes, peak | Identity refusals during drain | All cancelled states observed |
| --- | ---: | ---: | ---: |
| 1 | 1,655,449 | 2 | 982 ms |
| 2 | 1,491,819 | 4 | 1,008 ms |
| 3 | 1,508,518 | 4 | 1,034 ms |

## Why data piled up

The original bounded copy loop limited the next individual transfer. It
could still hand off another chunk every time a downstream socket accepted
the last one. A successful write meant that the next layer took ownership.
It gave no evidence of application consumption. Kernel autotuning and the
asyncio SSL callbacks allowed megabytes of earlier data to stay in flight
after a slow reader stopped. A watermark also took effect too late to
prevent a large individual TLS callback.

A fresh reproduction on `7f9d019` held four H2 and four H3 readers. It
found 525,584 bytes in one private TLS staging observation, 20,660,340
bytes unsent from engine to edge, and 26,254,462 bytes unsent from app to
engine. Each hop independently exceeded the corresponding frozen ceiling.
These values reproduce the previous failure with a different schedule.
One logical payload can appear at multiple layers, so the report keeps
the hops separate.

## What owns the bytes

The trusted fixture and edge maintain a pair of sliding byte windows
across the two existing HTTP/1.1 hops. The Go edge admits work before
opening a private Unix socket in a disposable mode-0700 directory. It
replaces caller-supplied control headers with a per-exchange random name.
Only the authorized fixture uses the name. It strips the header before
calling the app. The edge strips control metadata on responses, including
interim headers and trailers. The socket carries only cumulative 64-bit
byte acknowledgements, each advancing one complete 16 KiB quantum. Payload
and authentication still use the original verified paths.

* **Upload.** Go reserves space before reading. The managed adapter returns
  credit for the previous slice when the consumer requests another slice
  or begins its response. A stalled consumer stops the Go reader after at
  most 32 KiB of unreturned private data. The client's source can read
  further into its own buffers and the separate ingress window.
* **Download.** The fixture waits for credit before materializing each
  fragment of a large SSE event. It charges before ASGI send. Go returns
  credit on transfer to its separately reserved synchronous response
  buffer. When the frontend write blocks, the proxy cannot issue another
  read. The fixture can have at most 32 KiB of unreturned data. Terminal
  partial quanta and cancelled tails retire on close, without issuing an
  acknowledgement. The live producer counter measures this ownership.
* **Cancellation.** A lost control connection, skipped or duplicate
  acknowledgement, or a ten-second credit timeout cannot grant space.
  Closing an upload wakes a pending accept or credit read without
  invalidating the response. The edge joins its one possible accept
  worker before returning the exchange slot. A second local guard caps
  producer windows at 64 while cancellation unwinds across processes.

| Reservation | Per stream | Aggregate charge |
| --- | ---: | ---: |
| Ingress | 64 KiB inside its connection | 32 connections × 128 KiB = 4 MiB |
| Synchronous copy allowances | 2 × 16 KiB | 64 exchanges × 32 KiB = 2 MiB |
| Private payload across both links | 2 × 32 KiB | 64 exchanges × 64 KiB = 4 MiB |
| Provider and egress headroom | 96 KiB | 64 exchanges × 96 KiB = 6 MiB |
| **Configured total** | **256 KiB** | **16 MiB** |

The [frozen limits](acceptance-gates.v1.json) apply to adapter-owned
queued payload. The separate provider and kernel measurements retain
the stricter counterexample checks from the previous report. Headroom
is a reservation. It cannot enforce a third-party provider's memory use.
The table excludes idle allocation capacity, scratch memory, protocol
headers and kernel bookkeeping. TCP and QUIC flow control have independent
accounting. The restriction to 16 in-flight requests per identity still
applies across leases and frontend protocols. The four-identity test
shares one authorized application launch.

The Linux profile requests 16 KiB send and receive buffers and an 8 KiB
TCP_NOTSENT_LOWAT at each end of both private hops. Linux reports 32 KiB
as the effective socket limit. The receipt counts empty samples before
HTTPX socket options take effect separately and rejects a nonempty
sample outside the requested configuration. The Uvicorn protocol sets
16 KiB high and 4 KiB low watermarks and limits the size of individual
read callbacks on the pinned asyncio transports. These settings are
local to the private connections. Every gauge uses the same
[provider accounting rules](http3-live-buffers.md#what-the-gauges-count)
as the original experiment. Phase comparisons use complete export
windows. The separate whole-run maximum includes phase boundaries.

## Evidence and scope

The original two-identity test uses five minutes of warm-up followed by
30 minutes of measured traffic. The owner uses H3 and the player uses
H2. Each offers eight replacement SSE streams, ten short requests per
second and a 1 MiB upload every five seconds. QUIC drops every 200th
datagram independently in each direction. The loss denominator includes
warm-up and drain. This tests deterministic injected loss without added
delay. The observed latencies include instrumentation overhead.

The eight-reader pressure phase is separate from the duplex cases. In
each of those, one lane per protocol stalls a download and an upload
together, then completes a third request during the stall. One case
cancels both and checks upstream state. The other resumes and validates
a 6 MiB upload by SHA-256 and exactly 200 SSE events with 64 KiB payloads,
including framing, final EOF and producer completion. Both require
successful subsequent work.

| Candidate duplex probe | HTTP/2 | HTTP/3 |
| --- | ---: | ---: |
| Independent request during stall before resume | 45.97 ms | 46.66 ms |
| Independent request during stall before cancellation | 45.18 ms | 46.05 ms |
| Upload cancellation observed | 110.37 ms | 63.98 ms |
| Download cancellation observed | 46.75 ms | 46.67 ms |

The client timed each cancellation through receipt of an upstream state
check. This includes polling and the return trip. Checking the download
began after the upload cancellation was confirmed. The eight paused
downloads in the separate aggregate probe reported cancellation in
44.18–56.77 ms. These samples cannot establish a cancellation percentile.

The initial saturation probe at `a499c24` saw three aggregate refusals.
It could attribute only two. Subsequent probes record each bounded
refusal during read-only cancellation polling and fail on unexpected
HTTP or transport errors. Four identities hold 32 H2 and 32 H3 responses
in aggregate. A 65th request must receive the edge's specific 503 over
each protocol. The probe checks all original cancellation records,
followed by a permitted request for each identity. The batch observation
includes serial status queries within each identity.

The dedicated MCP authentication and version checks precede the workload.
The experiment covers one cooperating synthetic application in legacy
process mode. Ordinary applications can materialize a large object before
calling ASGI. This lab cannot place a hard bound on that behavior, every
public egress queue, opaque provider allocations or concurrent outer MCP
TLS staging. The complete P04 gate remains open. Shared-host counters
provide scheduling context, without isolating other workloads or
proving causation.

## Failure attribution

The first long run, `a499c24`, completed client traffic and shut down
all owned processes. It remained incomplete. The server export ended at
185.54 s of warm-up. The old collector read Python and Go from one text
stream. A test reproduced how a record written in multiple pieces can
collide with another writer and stop parsing. The original temporary
log is gone, so the exact bad line is unknown. The updated collector
keeps Python's provider output separate, retains later valid rows on
parse failure, and rejects incomplete evidence. Each provider must cover
both ends of the workload within one second and leave no interior gap
longer than the five-second resource sampling interval. The replay
also compares the binary and application hashes across runs, including
the private helpers whenever the credit profile is enabled.

The interrupted run retains 76,736 client observations, including
warm-up and drain. Of these 76,592 succeeded. The client recorded 23
HTTP 502s, 119 full client queue slots and two missed schedule ticks.
The edge saw 13 HTTP 502 responses returned by the engine. The private
HTTPX transport counted eight read errors and five remote protocol
errors. Thirteen HTTP 502 starts occurred near five-second boundaries.
Ten more HTTP 502s formed a separate burst of three-second backhaul
timeouts. The counter agreement is aggregate evidence. The observer
stores no request identifiers or secrets. This run cannot establish a
full-window provider ceiling.

On `69dcfb7` a short saturation run succeeded at the client but had one
unclassified backhaul error alongside one cancellation. The pinned
comparison build `764bb09` counts a cancelled POST only if the original
request context confirms cancellation. It preserves how many surfaced
as another error type. The comparison requires exactly the two deliberate
upload cancellations. Any additional unexplained error fails the check.

### Why expire the private pool early

HTTPX and the managed Uvicorn server both used a five-second idle
duration. An eligible pooled connection can close in the interval
between selection and request write. The candidate retires idle managed
connections at four seconds. The server still uses five seconds. The
pool retains 100 active and 20 idle positions, with zero connect retries.
No change is made to the ordinary managed gateway.

A separate loopback experiment forced that interval. After a 4.8 s
idle period it delayed the first write by 400 ms after pool selection.
It ran eight trials per combination of expiry and timing on macOS and
again in the pinned Linux image. On each OS all eight equal-expiry
crossings failed. All eight earlier-expiry crossings used fresh
connections and succeeded. The 50 ms and unstalled 4.8 s controls
succeeded under both policies. Each POST was attempted once. The server
received 48 initial GETs and completed 40 POSTs per OS. This deliberately
forced race demonstrates a mechanism. It cannot assign every failure in
an ordinary run to that cause.

### Matched idle-expiry comparison

The timed pair used identical ARM64 binaries, application helpers,
certificates, Docker image and workload on the same Apple M4 Max and
four-vCPU Linux VM. The control restored only HTTPX's original five-second
setting. Both retained the new private windows. Neither encountered the
original overflow. The two trials ran sequentially, with the four-second
arm first.

| Endpoint or measurement | Five-second control | Four-second candidate |
| --- | ---: | ---: |
| Measured successes / offers | 66,183 / 66,336 | 66,590 / 66,590 |
| HTTP 502 during measurement | 12 | 0 |
| HTTP 502 during warm-up | 5 | 0 |
| HTTPX read / remote protocol errors, whole run | 9 / 8 | 0 / 0 |
| Client queue full during measurement | 141 | 0 |
| Backhaul timeouts | 0 | 0 |
| Summed median RSS growth | 3.11 MiB | 1.67 MiB |
| Injected QUIC loss, client / server | 0.49998% / 0.49997% | 0.49999% / 0.49998% |

Every control 502 began within 10 ms of a five-second boundary. This
matches the timing of the separately reproduced idle race. The 141
missed short offers clustered in four intervals starting 1,249.0,
1,435.8, 1,865.2 and 1,994.0 seconds after workload launch. The client
kept its six-pending cap and recorded each refusal. They were never sent
to the server. No link between these stalls and idle expiry is established.
The shared VM reported 68.7% idle time for the control and 72.9% for the
candidate. Neither run recorded a cgroup OOM kill or CPU throttling.
Different completion rates also affect the number of replacement SSE
offers. No claim about general throughput or production reliability follows
from this single pair.

The comparison verdict requires a complete instrumented candidate, a
matched control, saturation, rollback, and independent reproduction of
the idle race. A passing experiment leaves the control's failures visible
and the full P04 gate blocked. The interrupted and earlier diagnostic
attempts remain identifiable in the same archive.

## Reproduce or roll back

Start with a clean standalone App Engine checkout on the Apple Silicon
lab host, the locally built [Debian verification image](http3-deployment-tls.md#reproduce),
and read-only access to the two lab PEM files. Use the pinned Go module
cache and the [observer build](http3-live-buffers.md#reproduce). Set
`lab_host` to the name on that certificate, `certs` to its absolute
directory, and `scratch` to a new absolute Docker-shared directory
outside the checkout. The launcher maps the name to loopback inside its
own networkless container. It neither publishes ports nor pulls an image.

```sh
export scratch lab_host certs
mkdir -p "$scratch/tools"
overlay=$(python3 scripts/http3-buffer-lab/build_overlay.py "$scratch/overlay")
(
  cd scripts/http3-edge
  export GOOS=linux GOARCH=arm64 CGO_ENABLED=0 GOPROXY=off GOSUMDB=off
  go build -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/edge" .
  go build -trimpath -modfile "$scratch/overlay/lab.mod" -overlay "$overlay" \
    -o "$scratch/tools/resource-client" ./cmd/resource-client
)
for profile in saturation candidate equal-expiry rollback
do
  name="$profile" sh scripts/http3-buffer-lab/run_pressure.sh "$profile" || exit 1
  python3 scripts/summarize_http3_backpressure.py --single "$scratch/$profile" \
    > "$scratch/$profile.json" || exit 1
done
```

The saturation profile adds two disposable signed users after a short
two-lane workload. The full candidate retains only the original two
lanes. The equal-expiry control keeps the same runtime, fixture, pressure
probes and workload, restoring only the original five-second HTTPX
expiry. The rollback profile uses the same edge binary, skipping
`--backpressure` and `--saturate-credits`. This restores the old Go lab
behavior, including its buffer failures. Omitting the Go profile entirely
keeps the existing conventional server. No deployment or persistent
application migration is necessary.

To replay the independent expiry experiment, run
`/opt/hybrid-python/bin/python scripts/http3-buffer-lab/keepalive_trial.py`
in the same image with the checkout mounted read-only, no network
interfaces except loopback and a writable temporary directory.
It uses no application identities, certificates or credentials.

To verify the recorded comparison without any keys, network connections
or running services, use Python 3.10 or later. The summarizer accepts
raw JSONL or deterministic `gzip -n` archives. File digests cover the
archived bytes, so recompression can change those digests.

```sh
raw=benchmarks/results/2026-12-26-http3-backpressure
python3 scripts/summarize_http3_backpressure.py "$raw" > "$scratch/replayed.json"
cmp "$raw.json" "$scratch/replayed.json"
```
