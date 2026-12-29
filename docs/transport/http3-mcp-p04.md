# Authenticated MCP discovery during managed HTTP/2 and HTTP/3 load

**The concurrent guest completed all 2,100 authenticated discovery calls
and 65,714 measured managed requests. P04 remains open.** The fixed
reader passed all six windows in all three long guests. The original
reader failed in each. An extra preflight lacked an exact paired read
and the first control missed two scheduled offers. The
[complete comparison](../../benchmarks/results/2026-12-29-http3-mcp-p04.json)
retains these failures with the [six raw captures](../../benchmarks/results/2026-12-29-http3-mcp-p04/).
Go remains off by default. This standalone App Engine experiment made
no deployment or change to Atrium.

## Sustained results

Each guest ran for five minutes of warm-up and 30 minutes of measurement.
The H2 and H3 lanes each offered ten short requests per second, kept
eight event streams active and uploaded 1 MiB every five seconds.
Completed streams were replaced, so total offer counts vary. Measured
injected QUIC loss ranged from 0.49992% to 0.50000% by direction
across the three sustained workloads, rounded to five decimals.

| Guest in execution order | Managed successes / offers | H2 / H3 short p95, ms | Mean server / guest CPU cores | Peak server RSS, MiB | Median RSS growth, KiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Control | 65,583 / 65,585 | 13.494 / 14.516 | 0.353 / 0.466 | 192.930 | +132 |
| Control repeat | 65,618 / 65,618 | 13.488 / 14.470 | 0.356 / 0.471 | 194.059 | +26 |
| Concurrent discovery | 65,714 / 65,714 | 13.467 / 14.614 | 0.365 / 0.483 | 191.539 | +570 |

The first pair is the recorded comparison. With discovery, server CPU
rose 0.0119 cores (3.38%) and guest CPU rose 3.65%. Short p95 changed
by −0.027 ms on H2 and +0.098 ms on H3. Those percentiles use completed
offers. Relative to the clean control repeat, server CPU rose 2.34%,
guest CPU rose 2.59% and short p95 changed by −0.021 and +0.144 ms.
Guest CPU includes the load generator and observers. The sequential
runs on a shared host allow a descriptive comparison only.

The concurrent guest completed 10,943 managed warm-up requests and
four drain requests. Each measured lane delivered 18,000 short
requests, 14,497 streams and 360 uploads. The three supported MCP
versions each completed 600 measured calls. All 300 warm-up calls
succeeded too. No retry or missed launch was recorded.

| MCP timing for 1,800 measured calls | Median | p95 | p99 | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Launch to completion | 4.717 ms | 9.435 ms | 14.459 ms | 25.511 ms |
| Scheduled time to completion | 6.297 ms | 10.868 ms | 16.100 ms | 36.460 ms |

All 2,100 post-preflight gateway records showed HTTP/1.1 200, TLS 1.3,
`TLS_AES_256_GCM_SHA384` and group `0x11ec`. The largest measured JSON
body was 1,660 bytes. The engine counted 2,107 private MCP TCP accepts
with TCP_NODELAY, compared with seven in each control. The additional
2,100 accepts equal the number of calls. The gateway's TLS session
reuse setting does not establish that a TCP connection was reused.
We did not measure the number of full versus resumed private handshakes.

## Memory, cancellation and cleanup

Each arm contributed 360 measured resource samples. Each process
group and their sum stayed within the larger of 10 MiB and 5% growth
between the first and last five-minute RSS medians. In the concurrent
guest the engine grew 880 KiB and the edge fell 196 KiB. Application
and nginx growth were zero. Medians of the sum are computed directly
and need not equal the sum of group medians.

| Guest | Ledger steps | Managed peak per stream / aggregate, bytes | Exact kernel reads agreed / moving | Slower of two cancellation confirmations |
| --- | ---: | ---: | ---: | ---: |
| Control | 61,269,021 | 159,779 / 783,515 | 18,605 / 101 | 12.514 ms |
| Control repeat | 61,373,030 | 159,779 / 803,235 | 18,547 / 101 | 15.298 ms |
| Concurrent discovery | 61,595,950 | 159,954 / 752,745 | 18,537 / 109 | 16.051 ms |

These charges cover the existing managed stream and adapter screen
against 262,144 and 16,777,216 bytes respectively. MCP uses a separate
path. All 38 provider gauges reconciled independently and all 44 ledger
gauges drained in each guest. In the concurrent guest 6,737,023,108
managed receive bytes were both recorded and removed. Both leases
became unavailable, the child exited and no owned process remained.
The MCP task finished and its client closed. Two cancellation probes
per guest cannot establish the required cancellation percentile.

## What overlapped

| Five-minute window after warm-up | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Independent managed observations, control | 25 | 24 | 29 | 29 | 30 | 24 |
| Independent managed observations, control repeat | 28 | 26 | 26 | 24 | 22 | 28 |
| Independent managed observations, concurrent | 26 | 29 | 25 | 19 | 31 | 21 |
| Concurrent, excluding ±5 ms around exact reads | 22 | 23 | 22 | 12 | 29 | 20 |
| Engine MCP TLS changes | 5,323 | 5,333 | 5,355 | 5,347 | 5,345 | 5,364 |
| Engine MCP TLS peak, bytes | 3,340 | 3,340 | 3,342 | 3,342 | 3,342 | 3,342 |
| Complete scans inside distinct successful calls | 75 | 65 | 67 | 61 | 71 | 63 |
| Unchanged ledger during the scan | 11 | 10 | 12 | 16 | 13 | 12 |
| MCP socket backlog | 35 | 23 | 22 | 22 | 32 | 25 |
| Unchanged ledger and MCP socket backlog | 0 | 0 | 2 | 3 | 1 | 1 |
| Unchanged with managed payload, MCP TLS and MCP socket backlog | 0 | 0 | 0 | 0 | 0 | 0 |

Of 84,235 complete measured scans, 402 covered both managed lanes
and all gateway endpoints within a successful call. The median
bracket for those 402 scans was 0.436 ms. Of 159 scans with MCP
backlog, **49 saw engine TLS staging at one boundary**. In 27 it
went from positive to zero. In 22 it went from zero to positive.
All 49 engine revisions advanced. The remaining 110 had no pending
MCP TLS bytes at either boundary. Seven of those 110 retained an
unchanged ledger. A socket scan between different TLS states cannot
establish simultaneous occupancy across all three layers.

During those calls, 98 scans saw unread bytes at nginx on the
private hop, 59 at the engine and two at the client. No observed
MCP endpoint had unsent bytes. Across all scans the maximum unread
bytes per endpoint group were 2,590 at upstream nginx, 1,745 at the
engine, 451 at client-facing nginx and 1,896 at the client.

One sample in zero-based discovery slot 1,124 showed a private
engine [socket drop counter](https://github.com/torvalds/linux/blob/v6.18/net/core/sock.c#L3730-L3738)
of one. The call completed in 15.122 ms. Measured namespace deltas
for TCP backlog, receive-queue and zero-window drops and UDP errors
were zero. The namespace reported 2,327 TCP retransmitted segments.
Socket snapshots are accumulated counters on changing sets of sockets.
They do not establish a drop cause or an end-to-end loss percentage.
The injected loss denominator applies only to QUIC.

## Preflights

All three short guests delivered their complete managed workloads. Each
had 2 seconds of warm-up and 20 measured seconds. The exact instrument
reads one managed TCP socket. The independent instrument enumerates
the namespace on a fixed schedule.

| Attempt in order | Managed successes / offers | Eligible exact reads / fully paired | Independent managed observations | Engine MCP TLS changes in measured intervals |
| --- | ---: | ---: | ---: | ---: |
| Control | 730 / 730 | 6 / 6 | 0 | 0 |
| Control repeat | 728 / 728 | 3 / 0 | 1 | 0 |
| Concurrent discovery | 729 / 729 | 5 / 2 | 1 | 353 |

The first control passed its short checks but had no independent
simultaneous backlog observation. The identical repeat captured one.
All three eligible exact reads on that repeat had unmatched adapter
slots, so its `event_coverage` failed. The first control and the
concurrent preflight each passed on their own. The combined preflight
report retains the repeat failure. No evidence was borrowed between
guests. The short check requires a working periodic reader. Six complete
five-minute windows are tested only on the long runs.

The concurrent client received 22 correlated responses, including
warm-up. All 22 matched gateway log entries. Five distinct measured calls
contained complete kernel scans including all managed and MCP endpoints.
Four of those scans saw queued MCP bytes. The ledger changed during
all five. The separate [engine accept counter](../../scripts/http3-buffer-lab/private_tcp.py)
recorded seven private MCP accepts in each control and 29 with discovery.
This counts TCP accepts before the TLS handshake.

## Two missed offers in the first sustained control

The first long control delivered **65,583 of 65,585 measured offers**.
The two missed short requests shared a scheduled instant, 1,690.7 s
after workload start. H3 woke 109.518 ms late and H2 109.731 ms late.
The [scheduler](../../scripts/http3-edge/cmd/resource-client/main.go)
records a miss after a full 100 ms period. Each record contains
only the due and wake timestamps. Neither entered a worker or made
a network request. Both count against the all-offer delivery and TLS
checks. Every measured upload and event stream completed.

| Timer | Gap between callbacks | Lateness | Estimated wake relative to the missed target |
| --- | ---: | ---: | ---: |
| Mac host | 142.648 ms | 123.522 ms | +109.695 ms |
| Independent guest timer | 142.437 ms | 122.665 ms | +109.297 ms |
| Engine event loop | 138.813 ms | 120.306 ms | +109.616 ms |

All three recorded their largest delay at this slot. The [independent
check](../../tests/test_http3_mcp_load_receipt.py) also puts the host wake
between 108 and 111 ms late relative to the missed target when using
either end of the observed clock-offset range. Start and end calibration
half-widths were 0.902 and 0.842 ms. They cannot rule out a transient
clock shift between exchanges.

The engine thread accumulated only 0.099 ms of CPU during the 138.813 ms
gap. In the earlier [17-offer burst](http3-periodic-p04.md#where-the-first-reference-missed-17-offers)
it accumulated 331.860 ms during the longest 342.460 ms gap. The present
observations are consistent with a shared scheduling pause. They cannot
identify the underlying host event. The failure remains in the first
pair and the control repeat has its own denominator.

The single identical control repeat completed all 65,618 measured
offers, 10,956 warm-up offers and four drain requests. Its maximum
host, guest and event-loop lateness fell to 31.653, 37.466 and
48.205 ms respectively. Both controls passed all six independent
windows and neither had any engine MCP TLS changes during measurement.
The original periodic reader found zero qualifying observations in
either control.

## What this measures

The [study design](../superpowers/specs/2026-12-29-http3-mcp-p04.md)
adds one read-only request per second to the
[fixed periodic workload](http3-periodic-p04.md). Both arms run in
separate networkless Linux guests with four virtual CPUs, 6 GiB of
memory, the same isolated CPU assignments and controlled QUIC loss of
one packet in 200 per direction. The Mac hosting the guests is shared.

The Go edge handles managed H2 and H3 traffic. The dedicated nginx
gateway handles MCP over HTTP/1.1 with a client certificate and a bearer.
Both routes reach one engine. Only the Go edge sees injected packet
loss. The [preflight](../../scripts/verify_http3_deployment_tls.py)
covers initialization and listing, missing or wrong client roles and
a missing bearer. Both arms run it before load. The control sends no
MCP traffic during the sustained phase.

The [additional client](../../scripts/http3-buffer-lab/isolated/mcp_discovery.py)
uses the disposable owner's existing identity. It verifies the certificate
chain and hostname and requires TLS 1.3 with X25519MLKEM768. The
[IANA TLS Supported Groups registry](https://www.iana.org/assignments/tls-parameters/tls-parameters.xhtml#tls-parameters-8)
maps that group to 4588 (`0x11ec`). This identifies hybrid key
establishment. Authentication still depends on certificates and the bearer.
Each nginx record describes a request on the outer connection. Reuse
means several records may describe the same TLS handshake.

Each second's offset is 250 ms. A request has the remaining 750 ms
to finish. The client keeps at most one request in flight. There is no
retry or redirect. The first page of `tools/list` must return a bounded
JSON result for the requested ID with the expected nonempty catalog
shape. The version header cycles through `2025-11-25`, `2025-06-18`
and `2025-03-26`. This covers the server's stateless listing endpoint.
No tool invocation, streaming session, new MCP transport or migration is
part of this trial.

## Effective limits on this route

The [gateway template](../../scripts/setup-mtls.sh) and
[private hop](../../scripts/http3-edge/nginx-mcp-backhaul.conf.example)
inherit nginx 1.26.3 buffer defaults in the
[combined configuration](../../scripts/verify_http3_deployment_tls.py).
The measured kernel's [arm64 Image header](https://docs.kernel.org/arch/arm64/booting.html)
has page-size field 1, or 4 KiB. Read bits 1–2 of the little-endian
64-bit flags at byte 24 in `$scratch/boot/Image`. The process RSS
samples in each preflight independently have a 4,096-byte common divisor.

| Boundary | Effective setting used to interpret the observations |
| --- | --- |
| nginx incoming request | The [core defaults](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/ngx_http_core_module.c#L3541-L3545) are a 1 MiB body ceiling and an 8 KiB read buffer. Larger bodies can use a [temporary file](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_body_buffer_size). |
| nginx upstream | [Request and response buffering](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/modules/ngx_http_proxy_module.c#L3234-L3238) are on. The [first response read and proxy buffers](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/modules/ngx_http_proxy_module.c#L3264-L3271) use one 4 KiB page and eight 4 KiB pages respectively. |
| nginx client-facing TLS | The [TLS write buffer](https://nginx.org/en/docs/http/ngx_http_ssl_module.html#ssl_buffer_size) defaults to 16 KiB. This setting does not bound all OpenSSL memory. |
| Engine ingress | [RequestLimits](../../app_engine/request_limits.py) applies a 256 KiB general request budget. The [MCP parser](../../app_engine/assistant.py) separately accepts up to 160 KiB. It checks after appending a chunk, so peak allocation can exceed that size. The four dispatch slots are acquired after parsing. |
| Lab client | One connection, one in-flight operation, at most 256 KiB of JSON response data. The body limit on the client is independent of the request limits at the engine. |

The [in-process boundary test](../../tests/test_assistant.py) sends a
valid list request padded with JSON whitespace. Direct and adapted ASGI
both accept exactly 163,840 bytes. One more byte reaches the parser's
413 response. At 262,145 bytes the general middleware returns its own
413. A subsequent ordinary listing succeeds on each path. These tests
exercise the engine directly. The networked workload uses small requests.

## Reading the evidence

The [replay](../../scripts/summarize_http3_mcp_load.py) checks the
original managed tests unchanged. It keeps the conventional periodic
reader separate from the independent fixed reader. A failed run remains
in the archive, even when a repeat passes.

* The guest's monotonic clock places each accepted HTTP response in its
  own scheduled slot. The gateway record count excludes preflight traffic.
  Measured percentiles use successful calls and report duration from
  actual launch and from the scheduled target separately.
* The engine exports changes and peaks for its private MCP TLS connection.
  Its wall-clock intervals must lie wholly inside each five-minute bin.
  The gauge covers pending input and output BIO bytes, pending plaintext
  and the plaintext write backlog. Raw selector writes have a separate
  gauge. [OpenSSL pending plaintext](https://docs.openssl.org/3.5/man3/SSL_pending/)
  counts processed data available to read. The replay reconciles
  terminal counters and provider exports.
* A socket observation must fit entirely between launch and completion
  of a successful call. Both managed lanes must have active slots at
  each fence. All seven managed endpoints and both ends of the two
  MCP TCP connections must be present. A socket state race or missing
  closing read excludes that scan. An unchanged ledger, actual unread or
  unsent MCP bytes and simultaneous managed payload plus MCP TLS bytes
  are counted separately. Enumeration of kernel sockets is sequential.
* Peak charges for managed application bytes, provider queues and kernel
  counters describe overlapping data. Summing separate maxima would
  overstate observed simultaneous occupancy. These measurements cannot
  establish internal nginx or OpenSSL allocation limits or a bound on an
  arbitrary application's heap.

## Verification and decision

The [receipt tests](../../tests/test_http3_mcp_load_receipt.py) independently
index scans by their scheduled second and check the clock alignment,
delivery, gateway counts and queue readings. All 270 archived input hashes
matched. The individual replays matched the aggregate report. Two complete
replays produced byte-identical output with SHA-256
`ab60fd984a6fce1b0e756cee6391eaa1ab5b08afe40e84300a5b1920d1bc776e`.
The macOS suite passed 1,252 tests with 17 skips, the live public-bind
test excluded and an existing Starlette deprecation warning. The
networkless Linux HTTP/3 and assistant suites passed 441 tests as
an unprivileged user. The implicit and explicit conventional profiles
both resolved to no Go edge.

The discovery and fixed-reader checks pass for the declared profile.
The original periodic and overall experiment verdicts remain `FAIL`.
The extra simultaneous MCP observation is diagnostic. The experiment
provides no stable measurement of all three layers together on the MCP
path. It leaves user-space staging inside nginx and OpenSSL, additional
MCP operations, untrusted application memory and other environments
unqualified. Keep P04 and atrium-yzhv0r.15 open. Retain the existing
default and the independent release decision.

## Reproduction and rollback

From the results checkout, replay the archived pair with the exact
measured revision. A failing check gives exit status 1 and still produces
the full comparison.

```sh
revision=a6dccd0ffe125b98d955fb5dcb643a4584b2adea
archive=benchmarks/results/2026-12-29-http3-mcp-p04
.venv/bin/python scripts/summarize_http3_mcp_load.py "$archive" --revision "$revision"
```

For a new collection, use the [dedicated guest preparation](../../scripts/http3-buffer-lab/isolated/README.md#recollect)
on that clean detached revision and the [queue mutation overlay](../../scripts/http3-buffer-lab/isolated/README.md#queue-mutation-study).
Use a new private scratch directory. Set `group="$scratch/control"`
before building the two binaries. Reuse the exact files with the same
local runner and approved still-valid certificate. Run one guest at a time.

```sh
mkdir -p "$scratch/concurrent/tools"
for name in edge resource-client; do
    ln "$scratch/control/tools/$name" "$scratch/concurrent/tools/$name"
done
run_discovery_trial() {
    arm=$1
    shift
    caffeinate -i "$python" "$lab/isolated/run.py" "$scratch/$arm" "$@" \
        --queue-changes --queue-fast --queue-periodic
}
run_discovery_trial control fixed-smoke private --smoke
run_discovery_trial concurrent fixed-smoke private --smoke --mcp-discovery
```

Prepare a fresh archive alongside the pinned private TCP report. Preserve
`control/fixed-smoke` and `concurrent/fixed-smoke` and follow the
[periodic export instructions](../../scripts/http3-buffer-lab/isolated/README.md#fixed-periodic-p04-measurement)
for every guest. Keep only reviewed measurements and redacted metadata.
Run the comparison on this new archive with `--smoke-only` before
proceeding. The 20-second preflight has no six-window requirement.

```sh
run_discovery_trial control fixed private
run_discovery_trial concurrent fixed private --mcp-discovery
```

Keep the same archive layout for the two longer runs. For a pre-dispatch
miss or a missed independent socket sample retain the attempt and repeat
that arm once with the suffix `-2` before advancing. Never combine bins.
Remove `--mcp-discovery` for the prior control behavior. The switch
exists only on the private guest workload. The conventional server needs
no configuration change.
