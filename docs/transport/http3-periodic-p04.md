# Periodic P04 checks for the private HTTP/3 lab

**The fixed reader passed all six measured windows in each of four
sustained trials. P04 remains open.** On December 29 the repeated
reference delivered all 65,459 measured offers and the optimized return
delivered all 65,565. The earlier 17 pre-dispatch misses did not recur.
The original periodic check still failed on both repeats. The archive
retains every failed attempt. Go is off by default. No public listener,
deployment or change to Atrium is part of this experiment.

The [study design](../superpowers/specs/2026-12-28-http3-periodic-p04.md)
sets out the comparison. The [reproduction guide](../../scripts/http3-buffer-lab/isolated/README.md#fixed-periodic-p04-measurement)
covers collection, replay and rollback. The
[guest files](../../benchmarks/results/2026-12-28-http3-periodic-p04/) preserve the input to the replayer.
The [comparison](../../benchmarks/results/2026-12-28-http3-periodic-p04.json) records each verdict separately.
The archive omits the literal certificate name. The replay checks
the original metadata bytes against their digests using the pinned
reference identity. The command exits 1 to preserve failed checks.

## Why the original periodic check missed activity

A useful observation needs unchanged application and provider state,
live adapter and provider bytes and private TCP bytes still unread or
unsent during the same scan. Acknowledgements pending on bytes that
have already left the sender are insufficient.

The replay covers the [original matched trials](http3-queue-changes.md)
and the subsequent survey. Here, a backlog scan means only that a private
socket had unread or unsent data. A changed version in any domain
prevents a stable observation.

| Earlier run | Scans | Backlog scans | Stable backlog | Median duration with backlog | Median kernel and namespace read with backlog |
| --- | ---: | ---: | ---: | ---: | ---: |
| Tracking disabled | 3,638 | 475 | 0 | 6.546 ms | 5.064 ms |
| Original tracking | 3,636 | 851 | 0 | 7.123 ms | 5.195 ms |
| Original tracking with activity survey | 3,626 | 910 | 0 | 9.014 ms | 6.258 ms |

In the survey guest, 909 of those 910 backlog scans saw a TLS version
change, 909 an engine version change, 903 an edge change, 859 a fixture
change and 854 a QUIC change. Several could change together. Of 804
scans with an available extra copy of the ledger, 596 differed from the
first set of replies **before the kernel read began**. In 803 the
closing replies differed from that extra copy. Each responder replies
independently. These comparisons locate opportunities for motion and
cannot assign all of it to a single call.

The earlier survey read every socket in a median 0.562 ms bracket.
It also changed the sample schedule. Of its 1,136 qualifying
observations outside the exact socket queries, just 21 came from its
regular schedule. That subset missed the second five-minute window.

## What changed in the observer

The [measured revision](https://github.com/yongk802/app-engine/commit/cec97f74080861470d6b31b02e16371392a8306a)
supports two additional switches on the private guest launcher.
The normal server and the unmodified periodic reader keep their old
behavior.

* `--queue-fast` avoids recalculating the payload budget when the
  changed gauge cannot affect it. The engine publishes the changed
  fields of one synchronous TLS snapshot under one file lock. Each
  field retains its own revision increment, turnover and high-water
  mark. No lock spans two TLS operations. Unchanged values and owners
  below a known maximum need less work. Decreasing the largest owner
  still requires checking the remaining owners.
* `--queue-periodic` takes the independent full-namespace measurement
  on an absolute 20,291,667 ns clock regardless of activity. It also
  reads revisions at least 3 ms before and 3 ms after the short
  measurement. A change rules out stability for that wider span.
  Missing outer reads are inconclusive. Both widths use one kernel
  dump. The observer holds no measurement lock while waiting, reading
  sockets, decoding or writing. The kernel enumerates sockets in
  sequence. The readings cannot prove a single atomic kernel snapshot.

The replay separately checks all 24 starting phases when retaining one
tick in 24. Each phase is approximately 487 ms apart. The older
reader slept 487 ms *after* each scan. The decimated schedules isolate
cadence sensitivity without reproducing the older reader's exact
timing, work or socket order. All phases derive from the same series.

## Local cost of publishing changes

The [raw microbenchmarks](../../benchmarks/results/2026-12-28-http3-periodic-p04-profile.json) ran on
Linux ARM64 in the pinned image without networking. Across six
alternating Python pairs the final ledger digest matched on all 12
trials. Each trial published 160,032 steps with 160,000 changes. The
median CPU time summed over the three tasks fell from 1,117.7 to
500.5 ms, a reduction of **55.2%**. The engine, managed queue and
fixture tasks individually used 62.7%, 54.9% and 36.1% less median CPU.

The Go provider benchmark performed two updates per operation.
Median time fell from 1,384.5 to 1,230 ns across four samples per
configuration, with zero heap allocations per operation. All original
samples ran first. Neither microbenchmark includes contended guest
locks, remote requests or transport performance.

## Preflights and the first control

The first short guest with original tracking obtained seven eligible
single-socket measurements and no fully paired example. The identical
repeat obtained eight and seven respectively. Both attempts are
retained. The fixed reader produced three independent simultaneous
observations including one fully paired observation in each short
profile. Two of three moved with wider reads and one lacked a complete pair
of outer reads in each profile.

The first sustained control completed all 65,673 measured offers.
One HTTP/3 short offer hit the client's six-slot limit 278 seconds
into warm-up. It never reached the network. The full-offer TLS and
clean warm-up checks failed. The missed offer provides no evidence
about certificate or key negotiation.

At the wake timestamp six HTTP/3 and four HTTP/2 short requests that
subsequently succeeded were still in flight. Three HTTP/3 calls awaited
managed response headers, two were in ASGI processing and one was in
private TLS setup. The slowest took 803.4 ms, including 618.9 ms in
the managed headers interval. Within a 1.180 s scheduler sample span
the engine main thread accumulated 991.6 ms of CPU and 0.6 ms of
runnable wait. Maximum engine loop, guest timer and host timer
lateness were 81.5, 11.9 and 21.5 ms. These measurements show
simultaneous delays across both lanes. They cannot identify the
share caused by physical host scheduling.

One of 550 private backlog scans in that control had stable replies.
Scan 3,826 saw 279,140 adapter bytes and 526 unread bytes at the
managed application, with all eligible provider levels at zero.
Rejecting it preserved the simultaneous requirement.

## Sustained comparison

Each guest had four virtual CPUs, 6 GiB of RAM and loopback networking
only. The edge, fixture and engine each had a separate guest CPU.
The load generator and observers shared CPU 0. The physical host
remained shared. Each profile used the same executables, gateway,
certificate chain, limits and controlled traffic at one injected QUIC
drop per 200 packets in each direction. Sustained loss ranged from
0.49989% to 0.50000% when rounded to five decimals. The 16-request
identity limit and private TCP_NODELAY policy were unchanged.

Each run had a five-minute warm-up followed by 30 measured minutes,
with eight streams, ten short requests per second and a 1 MiB upload
every five seconds per protocol. Replacements for completed streams
account for different total offer counts. CPU figures are mean cores
over each counter's measured span. Guest CPU includes the client,
observer and other guest work. The server figure includes the edge,
gateway, engine and fixture. Latencies use completed short requests.

| Run in execution order | Measured successes / offers | Short p95 H2 / H3, ms | CPU server / guest | Peak server RSS, MiB | Median RSS change, KiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Control | 65,673 / 65,673 | 16.883 / 18.192 | 0.324 / 0.397 | 192.148 | +466 |
| Control repeat | 65,501 / 65,501 | 17.025 / 18.296 | 0.308 / 0.378 | 191.227 | +1,016 |
| Original tracking | 65,570 / 65,570 | 22.614 / 24.561 | 0.507 / 0.590 | 194.113 | +378 |
| Optimized tracking | 65,605 / 65,605 | 18.665 / 19.818 | 0.428 / 0.506 | 194.750 | +912 |
| Optimized with fixed reader | 65,787 / 65,787 | 17.252 / 18.824 | 0.435 / 0.575 | 191.488 | +718 |
| Original with fixed reader | 65,565 / 65,582 | 23.289 / 24.583 | 0.521 / 0.661 | 194.289 | +1,928 |
| Original with fixed reader, repeat | 65,459 / 65,459 | 21.884 / 23.325 | 0.503 / 0.640 | 191.109 | +366 |
| Optimized with fixed reader, return | 65,565 / 65,565 | 15.091 / 16.422 | 0.377 / 0.498 | 191.938 | +292 |

Without the extra reader, optimization reduced server CPU by 15.6%,
whole-guest CPU by 14.1% and short p95 by 17.5% on H2 and 19.3% on H3.
Against the clean repeat control, the added server cost fell from
0.199 to 0.120 cores, a **39.7% reduction in incremental CPU**.
Enabling the fixed reader on the optimized profile added 0.068 cores
to the guest and 0.007 to the server. The resulting server CPU was
still 41.2% above that control.

With the fixed reader the first pair ran optimized tracking first.
Optimization coincided with 16.5% lower server CPU, 13.1% lower guest
CPU and 25.9% and 23.4% lower H2 and H3 short p95 respectively.
The original-tracking reference missed offers. Its latency distribution
excludes those misses.

The [confirmation](../superpowers/specs/2026-12-28-http3-periodic-p04.md#confirmation-after-maintenance-on-december-29)
reversed the order after maintenance. With no misses in either arm,
optimized tracking used **25.1% less server CPU and 22.3% less guest
CPU** than its adjacent reference. Short p95 fell by 31.0% for H2 and
29.6% for H3. The optimized return still used 22.3% more server CPU
than the earlier clean control without tracking. Comparing optimized
tracking with itself across the break shows 13.4% lower server CPU in
the return. The shared physical host and sequential design limit causal
attribution. These are measurements of lab overhead, with a single
pair in each order. They cannot establish a production speedup.

### Memory and queue limits

All eight sustained trials retained 360 measured resource samples each. The change
from first to last five-minute median RSS stayed within the larger of
10 MiB or 5% of starting RSS for each server role and their sum.
The credit and payload screen is bounded at 262,144 bytes per stream
and 16,777,216 bytes overall. Provider and socket measurements remain
separate because the same bytes can cross several boundaries.

| Tracking profile | Ledger steps | Peak per stream, bytes | Peak total, bytes | Eligible exact socket reads | Fully paired |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 61,187,055 | 159,779 | 802,895 | 739 | 306 |
| Optimized | 61,165,832 | 176,128 | 786,485 | 697 | 261 |
| Optimized with fixed reader | 61,530,886 | 159,779 | 773,991 | 666 | 255 |
| Original with fixed reader | 61,290,287 | 159,779 | 770,406 | 721 | 289 |
| Original with fixed reader, repeat | 61,186,675 | 159,779 | 779,582 | 606 | 229 |
| Optimized with fixed reader, return | 61,177,216 | 159,779 | 787,358 | 520 | 136 |

The six tracked guests reconciled every registered provider gauge
against independent reports and all 44 gauges drained. The first
optimized fixed reader guest closed all 76,879 edge and 76,870 fixture slots.
The managed receiver checked 862,576 callbacks. The socket interfaces
agreed on 18,823 exact observations and moved during 109. The two
cancellation confirmations took at most 17.711 ms. Two checks alone
cannot establish a cancellation percentile.

The repeats reconciled all 38 provider gauges. The reference returned
6,700,423,448 managed bytes and the optimized guest 6,698,445,260.
Every byte was removed. The three kernel reads agreed in 18,796 and
18,572 samples respectively. There were 364 and 145 moving samples,
with zero disagreements. Both guests released all leases, slots and
owned processes. Maximum cancellation confirmation times across two
probes in each guest were 15.777 ms and 20.452 ms.

## What the paired observations establish

The original reader earned zero witnesses in the first seven sustained
series. They saw 550, 590, 919, 837, 777, 955 and 839 private backlog
scans in order. In the optimized return, one of 637 such scans
qualified. Scan 4,369 in the final window saw 276,535 adapter bytes,
65,845 QUIC stream send bytes and 204 unread bytes at the edge's private
TCP socket. Four edge entries lacked a fixture match. Five windows had
no qualifying scan and none had a fully paired example.

Each new reader also ran alongside the original and exact socket
observers. It used every eligible clock tick, including idle periods.

| Five-minute interval | 1 | 2 | 3 | 4 | 5 | 6 | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Optimized, outside exact query | 40 | 38 | 61 | 25 | 55 | 31 | 250 |
| Fully paired | 7 | 11 | 21 | 4 | 17 | 4 | 64 |
| Excluding ±5 ms around exact query | 31 | 31 | 52 | 22 | 48 | 29 | 213 |
| Stable at the wider span | 0 | 1 | 3 | 0 | 0 | 0 | 4 |
| Original, outside exact query | 28 | 46 | 53 | 69 | 93 | 57 | 346 |
| Fully paired | 8 | 15 | 20 | 24 | 16 | 18 | 101 |
| Excluding ±5 ms around exact query | 24 | 38 | 39 | 56 | 80 | 49 | 286 |
| Stable at the wider span | 0 | 0 | 2 | 1 | 2 | 2 | 7 |
| Original repeat, outside exact query | 19 | 23 | 30 | 52 | 69 | 80 | 273 |
| Fully paired | 1 | 7 | 6 | 25 | 19 | 26 | 84 |
| Excluding ±5 ms around exact query | 14 | 20 | 27 | 47 | 60 | 69 | 237 |
| Stable at the wider span | 0 | 1 | 0 | 0 | 0 | 1 | 2 |
| Optimized return, outside exact query | 31 | 29 | 21 | 25 | 27 | 33 | 166 |
| Fully paired | 10 | 8 | 3 | 6 | 3 | 6 | 36 |
| Excluding ±5 ms around exact query | 29 | 26 | 15 | 20 | 21 | 28 | 139 |
| Stable at the wider span | 0 | 0 | 1 | 0 | 1 | 2 | 4 |

In the first optimized run 83,374 complete scans fell within measurement.
The longest gap was 102 ms rounded up. One of 251 simultaneous
observations overlapped an exact query. Of the 250 outside that
query, 30 lacked an outer read and 216 changed. The four remaining
stable cases were all unpaired. The median duration of comparable
witnesses grew from 0.510 to 7.304 ms.

With original tracking in the first pair there were 77,295 complete measured scans,
a maximum gap of 162 ms rounded up and three overlapping exact
queries. Among 346 independent observations, 74 lacked an outer
read, 265 moved and seven stayed stable, including two fully paired.
The matching median durations were 0.551 and 8.180 ms. Neither
reader reported a counterexample or a namespace queue drop. No
missing or contended read received credit.

The original repeat and optimized return had 77,868 and 83,918 complete
measured scans. Each had a maximum inter-scan gap under 123 ms.
The original repeat had 50 unavailable outer reads and 221 changes
among 273 independent observations. The optimized return had 25
unavailable and 137 changes among 166. Median comparable intervals
grew from 0.556 to 7.897 ms and 0.442 to 7.085 ms respectively. Only
one wide case was fully paired, in the optimized return. Each repeat
recorded zero counterexamples and zero namespace queue drops.

**Width and cadence both mattered.** A wider interval eliminated
more than 97% of comparable witnesses in each trial. With narrow
intervals and one tick in 24, only 7, 13, 5 and 4 of the 24 starting
phases respectively had a witness in every window. No wider
phase covered all windows. Retaining the fixed schedule and narrow
brackets covered every window even with a 5 ms exclusion. The
previous moving scans could neither demonstrate a simultaneous
state nor disprove it.

For example, complete scan 71,346 in the
[optimized capture](../../benchmarks/results/2026-12-28-http3-periodic-p04/fixed/queue-survey.jsonl.gz)
at 1,538.489 s paired 16 edge and fixture slots across 435,667 ns.
The adapter charged 359,693 bytes and the current combined screen was
483,125 bytes. The H2 handler held 49,368 bytes, QUIC had 32,924
stream send bytes and the managed engine socket had 16,472 unread
bytes. Adding that socket value to the adapter charge would risk
double-counting.

## Verification of the initial series

The archive contains six short attempts and six sustained guests.
All 529 guest file hashes matched. Each archived record matched the
guest bytes after decompression or, for the twelve metadata files,
restoring the previously pinned name in memory. A separate calculation
checked completion counts, short-request percentiles, memory growth,
turnover, exact reads, paired observations and exclusion windows.
Repeating the full replay reproduced the comparison byte for byte.

The Python 3.10 and 3.12 focused suites each passed 302 tests with
four platform skips. The networkless Linux suite passed 318 tests.
Module verification, vet and race tests passed for the ordinary Go
build and the measurement overlay. The final macOS suite passed
1,183 tests with 16 skips, one excluded public-bind test and an
existing Starlette warning. The Linux checks covered six macOS
platform skips. The clean, jitter and bandwidth, NAT rebinding and
path migration checks passed separately. Six optional network cases
with 1% or burst loss, disconnection or UDP blocking remained outside
this workload. Both the empty and explicit conventional configurations
resolved to no Go lab.

## Where the first reference missed 17 offers

The last guest before maintenance ran **original tracking with the fixed reader**.
It missed 17 short requests from 1,768.9 to 1,771.4 seconds after
workload start. There were six H2 and nine H3 client queue refusals.
One additional request on each lane missed its schedule by about
118 ms. None reached the send step. The seven H2 and ten H3 misses
fail the full-offer TLS and clean measurement checks. All measured
uploads and streams completed. Retaining the missed offers in the
denominator gives 65,565 successes out of 65,582.

At every queue refusal all six slots on the affected lane were busy.
Across those 15 wakes, 32 distinct short calls held the slots. Counting
each call once gives 24.724 seconds of summed worker time. Calls overlap,
so this is longer than the burst. Waiting for managed response headers
accounted for 12.943 seconds (52.35%) and private TLS handshakes for
6.757 seconds (27.33%). These are elapsed intervals that include waiting
for execution. They do not measure time spent doing cryptography.

All 17 misses fell in seconds when both the guest timer and the
engine loop were late by at least 20 ms. One also coincided with a
late host timer. Over the four affected one-second bins, the mean
estimated engine main-thread CPU was 869.3 ms per second, with
4.5 ms of runnable wait. Engine loop lateness reached 340.9 ms.
The heartbeat showed 65.6% idle time across the guest around this
burst. Separate CPU masks allow one busy thread to delay work while
other guest CPUs are idle. The timing evidence cannot uniquely
attribute the burst to a particular provider or the shared host.

The longest interval between engine timer callbacks spanned the
1,769-second mark. The loop callback ran 340.898 ms late. Over the
342.460 ms between callbacks, the guest charged 331.860 ms to the
engine thread. This is consistent with a busy event loop. Guest thread
time cannot distinguish the cost of the work from changes in physical
CPU availability.

Between the host samples near 1,765.9 and 1,776.0 seconds, pages occupied
by the macOS compressor grew by 3,336 MiB without any recorded swap-outs.
The comparison uses coarse host wall-clock samples relative to the
guest's sustained phase start. Shifting the boundaries by one second
in either direction still places all misses inside. Two other runs
recorded larger increases over a single sampling interval and delivered
every offer. Host compression alone cannot explain the failures.
The [independent checks](../../tests/test_http3_periodic_confirmation.py)
recount the occupied slots, thread time and host memory changes.

The fixed periodic measurement provides reproducible evidence of
simultaneous bounded occupancy for this cooperative workload. The
original check still failed in every sustained guest. The reference
delivery failure is separate from the periodic coverage result.

## Confirmation after maintenance

The matched repeat retained the original measured revision, binaries,
network settings and traffic limits. The reference and optimized return
delivered all 11,013 and 10,897 warm-up offers respectively and four
drain requests each. Neither had any pre-dispatch misses. Maximum
measured engine loop lateness was 35.932 ms and 30.135 ms respectively,
well below the earlier 340.898 ms. Both guests recorded zero CPU
throttling and zero out-of-memory kills. The observations support a
transient burst of contention in the earlier guest. They do not identify
a unique cause or establish that such a burst cannot recur.

The complete archive covers six short and eight sustained guests.
All 619 input file digests matched. The original twelve trial summaries,
their failed checks and the initial comparison remain unchanged.
The confirmation retains the last attempt per profile separately.
The original reader still fails in this view. Every other sustained
check in the confirmation passes. Across all attempts the original
preflight, warm-up and delivery failures still count. The full study
therefore returns `FAIL` with exit status 1.

Two full replays reproduced the same JSON byte for byte, SHA-256
`84126db9f62b4f8509d19ec15cffe7ac201f9ed265bda28a16e7fd579f79fc1f`.
An independent pass over the four sets of raw observations confirmed
delivery, latency, provider counters, socket agreement, six-window
counts and sensitivity to excluding nearby socket reads. The macOS
suite passed 1,196 tests with 17 skips, one excluded live public-bind
test and the existing Starlette warning. Both conventional configurations
again resolved to no Go lab.

The first networkless Linux HTTP/3 suite passed 359 tests and failed
both eager-writer cases. Running as root with all capabilities dropped
prevented `os.setgroups([])` before the first write. Reproducing the
worker launch directly confirmed the permission error. Starting the
container as UID and GID 65534 with the same read-only mounts, no
network and no capabilities passed all 361 tests, including both
16 KiB pipe assertions. No worker, permission or threshold was relaxed.

Keep atrium-yzhv0r.15 and P04 open. A sampled maximum cannot prove
a hard allocation limit for opaque provider queues. These trials
also leave non-cooperating applications, sustained public MCP and
other deployment environments unqualified. Retain the conventional
default and require a separate rollout decision.
