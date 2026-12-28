# Periodic P04 checks for the private HTTP/3 lab

**The fixed periodic measurement passed all six windows in both runs.
P04 remains open.** With optimized tracking and the new reader,
65,787 of 65,787 measured requests succeeded. The original check
continued to miss simultaneous activity. The reference run with
original tracking and the new reader missed 17 offers before dispatch.
Go is off by default. No public listener, deployment or change to
Atrium is part of this experiment.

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

Without the extra reader, optimization reduced server CPU by 15.6%,
whole-guest CPU by 14.1% and short p95 by 17.5% on H2 and 19.3% on H3.
Against the clean repeat control, the added server cost fell from
0.199 to 0.120 cores, a **39.7% reduction in incremental CPU**.
Enabling the fixed reader on the optimized profile added 0.068 cores
to the guest and 0.007 to the server. The resulting server CPU was
still 41.2% above that control.

With the fixed reader, the reversed-order pair showed 16.5% less
server CPU and 13.1% less guest CPU with optimized tracking. The
original-tracking reference missed offers. Its latency distribution
excludes those misses. These sequential trials measure the cost of
the lab observers on a shared host. They cannot establish a production
speedup or attribute every latency change to the optimization.

### Memory and queue limits

All six trials retained 360 measured resource samples. The change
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

The four tracked guests reconciled every registered provider gauge
against independent reports and all 44 gauges drained. The optimized
fixed reader guest closed all 76,879 edge and 76,870 fixture slots.
The managed receiver checked 862,576 callbacks. The socket interfaces
agreed on 18,823 exact observations and moved during 109. The two
cancellation confirmations took at most 17.711 ms. Two checks alone
cannot establish a cancellation percentile.

## What the paired observations establish

All six original periodic series earned zero witnesses. They saw
550, 590, 919, 837, 777 and 955 private backlog scans, respectively.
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

In the optimized run 83,374 complete scans fell within measurement.
The longest gap was 102 ms rounded up. One of 251 simultaneous
observations overlapped an exact query. Of the 250 outside that
query, 30 lacked an outer read and 216 changed. The four remaining
stable cases were all unpaired. The median duration of comparable
witnesses grew from 0.510 to 7.304 ms.

With original tracking there were 77,295 complete measured scans,
a maximum gap of 162 ms rounded up and three overlapping exact
queries. Among 346 independent observations, 74 lacked an outer
read, 265 moved and seven stayed stable, including two fully paired.
The matching median durations were 0.551 and 8.180 ms. Neither
reader reported a counterexample or a namespace queue drop. No
missing or contended read received credit.

**Width and cadence both mattered.** A wider interval eliminated
more than 97% of comparable witnesses in each trial. With narrow
intervals and one tick in 24, only 7 of 24 optimized phases and
13 of 24 original phases had a witness in every window. No wider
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

## Verification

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

## Reference failure and decision

The last guest ran **original tracking with the fixed reader**.
It missed 17 short requests from 1,768.9 to 1,771.4 seconds after
workload start. There were six H2 and nine H3 client queue refusals.
One additional request on each lane missed its schedule by about
118 ms. None reached the send step. The seven H2 and ten H3 misses
fail the full-offer TLS and clean measurement checks. All measured
uploads and streams completed. Retaining the missed offers in the
denominator gives 65,565 successes out of 65,582.

All 17 misses fell in seconds when both the guest timer and the
engine loop were late by at least 20 ms. One also coincided with a
late host timer. Over the four affected one-second bins, the mean
estimated engine main-thread CPU was 869.3 ms per second, with
4.5 ms of runnable wait. Engine loop lateness reached 340.9 ms.
The heartbeat showed 65.6% idle time across the guest around this
burst. Separate CPU masks allow one busy thread to delay work while
other guest CPUs are idle. The timing evidence cannot uniquely
attribute the burst to a particular provider or the shared host.

The fixed periodic measurement provides reproducible evidence of
simultaneous bounded occupancy for this cooperative workload. The
original check still failed in every sustained guest. The reference
delivery failure is separate from the periodic coverage result.
At the maintenance checkpoint the additional repeat of the failed
reference was outstanding. The replay accepts `original-fixed-2`
as a separate confirmation while preserving every earlier verdict.

Keep atrium-yzhv0r.15 and P04 open. A sampled maximum cannot prove
a hard allocation limit for opaque provider queues. These trials
also leave non-cooperating applications, sustained public MCP and
other deployment environments unqualified. Retain the conventional
default and require a separate rollout decision.
