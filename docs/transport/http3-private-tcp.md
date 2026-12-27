# Private TCP delivery and cancellation under isolated CPU load

**Go remains off by default and P04 stays open.** Enabling TCP_NODELAY
on the private connections reduced HTTP/3 short-request p95 latency
by 52% and 73% across the two matched pairs. Both controls and both
enabled runs delivered every measured request and passed the memory
growth checks. Neither enabled run captured the stable private queue
measurements needed for P04. The study used one cooperative application
in an offline lab.

## Changes and rollback

The opt-in Go lab sets `TCP_NODELAY` on the two private engine listeners
and on each accepted connection before TLS. The Go bridge applies it
before the readiness handshake and before TLS in both request pools.
The cooperative fixture applies it on its listener and accepted sockets.
The observed HTTPX transport supplies the option at connect time.
The health client, Go dialer and HTTPX client already had it enabled
in the control. We checked the result of each connection with
`getsockopt`. No front-end TCP socket, UDP socket or Unix credit channel
is targeted by this policy.

For the dedicated MCP gateway we set `tcp_nodelay on` and
`proxy_ssl_session_reuse on` in the nginx location for the TLS
upstream. In
[nginx 1.26.3](https://github.com/nginx/nginx/blob/release-1.26.3/src/http/ngx_http_upstream.c#L1605-L1630)
that branch calls the [TCP option setter](https://github.com/nginx/nginx/blob/release-1.26.3/src/core/ngx_connection.c#L1393-L1436)
before the handshake and fails the request on error. Successful strict
mTLS gateway calls and direct engine-side readbacks support that path.
We did not read the option on the nginx worker's own descriptor.

Use the measured `private-control` profile to restore the old private
listener policy. It keeps client defaults, strict TLS, the dedicated
MCP gateway and the same socket ceilings. To bypass the lab entirely,
leave the standalone launcher on its existing conventional profile.
Neither trial requires a public bind, service update or Atrium restart.

## Measurement contract

The [frozen plan](../superpowers/specs/2026-12-27-http3-private-tcp-design.md)
retains the [dispatch workload](http3-dispatch.md), including the
16-request identity limit and six short request slots per lane. The owner
used HTTP/3 and the player HTTP/2. Each lane offered ten short requests
per second, maintained eight replacement event streams and sent one
1 MiB upload every five seconds. TLS used the public chain and the strict
X25519MLKEM768 policy. The test shim dropped every 200th QUIC datagram
in each direction. This controls injected loss only.

Each run started a new loopback-only Linux VM with 6 GiB of memory
and four virtual CPUs. CPU 0 ran clients, nginx and sampling, CPU 1
the Go edge, CPU 2 the fixture and CPU 3 the engine. The host's
physical cores were shared. Every second we sampled the allowed CPU
mask of the visible threads for each role. Scheduling counters identify
runnable wait in the guest. They cannot reconstruct the host scheduler.

Use the [replay and collection guide](../../scripts/http3-buffer-lab/isolated/README.md)
to rebuild the evidence. The initial guest checks are preserved,
including the early nonempty output directory, omitted knowledge pack,
missing Linux diagnostic modules and missing app shutdown receipt.
None contributes to performance or release acceptance.

## Sustained comparison

The [matched report](../../benchmarks/results/2026-12-27-http3-private-tcp.json)
and [raw records](../../benchmarks/results/2026-12-27-http3-private-tcp/)
include the settings, executable hashes, timing distributions and every
failed check. Four fresh guests ran in the order shown. All used the clean
`64def966cc8713f5c184800d708fe3ef4a3ade53` build on one Apple M4 Max.
Each had five minutes of warm-up and 30 minutes of measurement.
**All 262,976 measured offers succeeded**, including 131,423 with
the private option enabled. Across warm-up, measurement and drain,
all 306,904 offers succeeded. Short and upload schedules were fixed.
The number of replacement streams varied with their completion times.

| Run | Measured successes | H2 short p50 / p95 / p99, ms | H3 short p50 / p95 / p99, ms | H3 private body p50, ms | Peak RSS sum / growth, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Control 1 | 65,823 | 47.785 / 61.734 / 124.154 | 47.978 / 64.800 / 126.507 | 40.379 | 195.746 / +1.203 |
| Enabled 1 | 65,587 | 9.575 / 28.639 / 59.448 | 9.892 / 31.130 / 62.512 | 0.193 | 191.203 / +1.023 |
| Enabled 2 | 65,836 | 6.701 / 15.385 / 26.060 | 6.952 / 16.312 / 32.842 | 0.114 | 192.945 / +0.021 |
| Control 2 | 65,730 | 47.063 / 58.239 / 92.308 | 47.255 / 60.434 / 92.635 | 40.409 | 193.855 / −0.273 |

Each lane contributed 18,000 short calls per run. Times cover worker
start to completion. The private body interval covers the engine's
first ASGI body send through the edge's first body read, including
scheduling and delivery. The roughly 40 ms median interval disappeared
with the option enabled and returned on rollback. The repeatable
short-request gain supports keeping the change in the opt-in lab.

The result varies by operation. Median SSE completion remained
986–995 ms. Upload medians improved in both pairs, but H2 and H3 upload
p95 rose from 138.156 / 141.104 to 149.993 / 157.190 ms in the first
pair. They fell from 116.718 / 130.176 to 65.298 / 75.436 ms in the
second pair. These four local runs do not establish an upload tail,
mobile or remote desktop improvement.

Both controls also delivered every offer. No measured guest second in
any run reached 50 ms of engine main-thread runnable wait. Previously,
198 of 199 missed offers in the [dispatch study](http3-dispatch.md)
shared a second with that much wait. This scheduling symptom was
absent in both configurations on the dedicated guests. The data cannot
attribute zero misses to TCP_NODELAY or prove a single cause for the
earlier 973 misses on the shared VM.

### Socket, loss and cleanup checks

The enabled trials verified the option at both ends of 76,786 and
76,913 private browser connections including the readiness probe.
They also verified both ends of 743 and 749 managed connections
including health, and all seven engine-side MCP accepts per trial.
Controls confirmed the prior listener and accept settings. Actual
injected loss across all four sustained phases was 0.499901–0.499953%
toward the server and 0.499968–0.499994% toward the client, strictly
below 1% in both directions.

All 1,800 per-second placement checks per run matched. No guest
throttling or OOM kills were recorded. Each run provided 359 or 360
measured RSS samples. Growth compares the first and last five-minute
medians. Every component and their sum stayed within the larger of
10 MiB and 5% of its starting median. Both leases closed, subsequent
access returned 404, the managed child exited and the active launch
count returned to zero in at most 556 ms.

### Why the matched experiment fails

The only failed check was `joint_measurement` on both enabled runs.
The rule requires unchanged adapter and provider counters bracketing
a kernel read with actual private unread or unsent bytes in each of six
five-minute intervals. It also requires at least one such sample with
all live adapter and producer slots matched. A transmit queue containing
bytes awaiting acknowledgements alone cannot supply this evidence.

| Run | Kernel scans | Stable with active slots | Eligible in consecutive five-minute intervals | Fully matched |
| --- | ---: | ---: | --- | ---: |
| Control 1 | 3,615 | 1,309 | 74 / 69 / 38 / 53 / 59 / 62 | 77 |
| Enabled 1 | 3,603 | 1,121 | 0 / 0 / 0 / 0 / 0 / 0 | 0 |
| Enabled 2 | 3,630 | 1,715 | 0 / 0 / 0 / 0 / 0 / 0 | 0 |
| Control 2 | 3,626 | 1,448 | 79 / 62 / 41 / 75 / 65 / 55 | 67 |

The enabled runs caught unread or unsent private bytes 897 and 624
times. In every one of those intervals the counters moved. The
largest gap between scans was under 0.70 seconds in all four runs.
There were no sampled budget violations. Separate pressure probes
captured 102 and 95 fully matched observations on the enabled path.
Those probes cannot replace evidence under the sustained workload.

## Investigating the failed HTTP/2 cancellation

The old [partial trace](../../benchmarks/results/2026-12-27-http3-dispatch/wire-incomplete/)
ended after a valid paused stream. All 63 subsequent resource samples
showed 286 unread bytes on the app side and no change in the sampled
application CPU ticks for at least 1,975.94 ms. There was no final
producer timestamp and the observer timeout hid the first client error.
Neither the pending data nor an idle process proves whether the
application had already cancelled.

The updated client timestamps cancellation and confirmation using the
same guest monotonic clock as the edge's credit release and application
terminal record. It preserves the client failure stage and any missing
observer replies separately. Two **intentional failures** stalled the
same disposable H2 fixture for 2.35 s. Both had one outstanding poll,
286 unread bytes in every remaining scan and zero app CPU tick change.
Both missed the unchanged two-second deadline and lacked the app's
observer reply.

| Intentional pause | Edge released, ms | Producer cancelled, ms | Client gave up, ms | Remaining socket scans |
| --- | ---: | ---: | ---: | ---: |
| Before recording cancellation | 0.190 | 2,350.684 | 2,000.376 | 65 |
| After recording cancellation | 0.356 | 0.471 | 2,001.077 | 66 |

A client timeout can therefore hide either a slow producer or a
completed cancellation with a stalled acknowledgement. The original
cause remains undetermined. Retain the separate event records and
the two-second deadline. Do not retry a state-changing operation
based only on this timeout.

### Serial pressure and timing

The client confirmed **all 816 serial cancellations** on the first
poll. Each probe held a managed stream under pressure, allowed at most
one more event over a 300 ms observation interval, cancelled the stream
and checked the length and digest of a 6 MiB upload.
The [cancellation report](../../benchmarks/results/2026-12-27-http3-private-tcp-cancellation.json)
uses four fresh guests per setting in paired order. For each protocol
the first guest supplied 33 observations and the next three supplied
57 each. Only durations are pooled across boots.
The original pressure probes and additional repeats on the eight short
guests form this set. The deliberate stalls, separate reader study and
sustained preflights are excluded.

| Policy and protocol | n | Edge release p95, ms | Producer stopped p95, ms | Producer to poll p95, ms | Confirmation p50 / p95 / max, ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Control H2 | 204 | 3.105 | 5.490 | 63.167 | 49.009 / 68.278 / 91.069 |
| Enabled H2 | 204 | 2.064 | 3.731 | 18.606 | 8.237 / 20.983 / 38.544 |
| Control H3 | 204 | 3.077 | 5.191 | 64.265 | 50.036 / 71.937 / 124.322 |
| Enabled H3 | 204 | 2.442 | 5.014 | 16.145 | 7.925 / 22.069 / 40.110 |

Edge release, producer stop and confirmation are measured from the
client's cancel signal. The producer-to-poll column is the remaining
time between producer stop and confirmation. Edge release can race
producer stop. Each percentile is calculated independently, so the
columns need not add up. Most of the improvement occurred after
producer termination. The original two-second timeout did not recur.

Both policies met the [100 ms loopback p95 criterion](acceptance-gates.v1.json)
for each lane. The slowest control H3 confirmation took 124.322 ms.
We omit p99 because each group has fewer than 1,000 samples. This is a serial
loopback study with no added RTT, clean H2 and deterministic H3 loss.
These results do not cover the primary impaired network profile,
concurrent cancellation, external side effects or a live deployment.

## Shorter queue observation

The [separate diagnostic](../../benchmarks/results/2026-12-27-http3-private-tcp-diagnostics.json)
follows the [reader plan](../superpowers/specs/2026-12-27-http3-queue-observer.md).
It used the Linux socket diagnostics interface between two reads
of the same provider counters. The independent periodic `ss` measurements
continued throughout. The first smoke trial succeeded. The first long
trial failed during warm-up after 295.739 s. A second await during
cleanup replaced the failing reader's traceback. The archived error is
a `ValueError` with no proven source. We fixed the traceback handling
and kept the full failed attempt.

The retry passed the short check and matched `ss` on nonempty queues
including 4,096 unread TCP bytes, 12,288 unsent TCP bytes and 896 bytes
of allocated UDP receive memory. In the fresh 5 + 30 minute run the
median time from the start of the first counter read to the end of
the second fell to 1.408 ms from 8.028 and 6.473 ms on the two
matched enabled runs. This comparison only assesses the reading
interval. Host load and measurement overhead differed.

All 65,494 measured requests succeeded. Peak summed RSS was 191.023 MiB
and growth was 0.604 MiB. Of 3,668 scans, 2,500 were stable with active
slots. All 598 readings with private unread or unsent data fell inside
changing intervals. None of the six five-minute intervals qualified.
The diagnostic again failed only `joint_measurement`. Its results do
not enter the matched totals.

## Verification

All three JSON reports reproduced byte for byte from the archived data.
The matched and shorter-reader commands returned status 1 for the
missing queue observations. The serial timing command returned 0.
An independent calculation from the original guest files confirmed the
offer counts, short latency percentiles, RSS growth, private queue
counts, injected loss and 816 cancellation timelines.

The macOS suite recorded 1,078 passes and 16 skips. We excluded the
one public-bind test. Five of the skips passed in the networkless
OpenSSL container, including the combined gateway test. Four isolated
network tests and a knowledge-pack check also passed separately.
Six optional loss, interruption and UDP-blocking tests were outside
this comparison. Go module verification, vet and race tests passed
for the edge and client. The conventional launcher still resolves to
no Go lab when its environment is empty.

## Decision

Keep TCP_NODELAY on for this explicitly selected lab and retain the
conventional default. Faster delivery may shorten the window for
observing queued data. These samples cannot establish its duration
or a combined bound. Preserve the original check. The next useful experiment
is to record queue occupancy at the producer and transport transitions
that change the charged bytes. Check the events against the independent
kernel measurements and prove coverage before using them for a bound.

P04 remains open. The measured RSS and serial cancellation results do
not certify every provider buffer, arbitrary untrusted application
memory, sustained public MCP traffic or every target environment.
No production route, Atrium instance or public listener changed.
