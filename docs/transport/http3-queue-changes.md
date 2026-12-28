# Buffer changes in the private HTTP/3 lab

**The independent full-socket survey passed all six windows. P04 remains open.**
All measured offers succeeded, memory stayed within the growth allowance
and every observed queue drained. The original periodic check failed in
all three sustained runs. Every periodic scan with private backlog also
saw the application or provider state change. The
[matched report](../../benchmarks/results/2026-12-27-http3-queue-changes.json)
preserves that failure. The [independent diagnostic](#independent-full-socket-diagnostic)
recorded 1,136 simultaneous observations outside the exact socket query
windows. Go remains off by default. No deployment or change to Atrium
was made.

## Matched comparison

Both short guests passed the 36 existing checks, with 728 successful
measured offers each. The control and instrumented sustained guests
passed the same capacity, cancellation, fairness, delivery, integrity,
TLS and cleanup checks. The original `joint_measurement` was the only
failure in each. The controller preserved 43 files per control and 44
per instrumented run in the [raw archive](../../benchmarks/results/2026-12-27-http3-queue-changes/).
The same binaries, helper files, certificate chain and guest image ran
in all four trials. Each pair used an identical workload configuration.

| Metric | Tracking disabled | Tracking enabled |
| --- | ---: | ---: |
| Measured successes / offers | 65,904 / 65,904 | 65,800 / 65,800 |
| Unexpected failures including warm-up and drain | 0 | 0 |
| HTTP/2 short p50 / p95 / p99, ms | 5.893 / 12.400 / 21.035 | 7.613 / 18.867 / 31.195 |
| HTTP/3 short p50 / p95 / p99, ms | 6.087 / 13.580 / 29.257 | 7.903 / 20.362 / 34.940 |
| Injected loss toward server / client | 0.499969% / 0.499990% | 0.499968% / 0.499970% |
| Peak summed RSS, MiB | 192.281 | 193.777 |
| Change in first to last five-minute median RSS, KiB | −172 | −160 |
| Mean server CPU cores | 0.2997 | 0.4754 |
| Longer of two cancellation confirmations, ms | 13.360 | 22.563 |
| Final lease release and child cleanup, ms | 436.644 | 470.606 |

There were 18,000 short requests and 360 uploads on each lane in each
measured run. Stream replacement counts varied with completion time.
Each run retained 360 measured memory samples. All four server roles
and their sample-wise sum stayed within the larger of 10 MiB and 5% of
their initial medians. The table excludes the load generator and
sampler from server CPU and RSS.

Tracking was expensive in this pair. HTTP/2 and HTTP/3 p95 for short
requests rose by 52.2% and 49.9%. The server processes used 0.176 more
cores on average. One sequential pair on shared hardware cannot isolate
the cost of each hook or establish a production latency change. Use the
observer only in the dedicated lab.

## Evidence from the instrumented guest

The enabled guest recorded 61,685,446 ledger publications and 61,314,365
nonzero gauge changes across startup, pressure, warm-up, measurement and
shutdown. Its most conservative simultaneous adapter and payload
charges were **159,779 bytes per stream** and **805,399 bytes overall**.
Both are below the configured screens. No observed per-owner ingress,
copy, receiver or private credit limit was exceeded.

| Source | Publications |
| --- | ---: |
| Edge credit and slot changes | 2,120,854 |
| Fixture credit and slot changes | 1,580,025 |
| Go TLS and HTTP/2 | 22,957,996 |
| QUIC and HTTP/3 | 23,556,084 |
| Engine SSL and TLS selector | 9,737,576 |
| Managed input and selector output | 1,732,911 |

All 38 provider gauges agreed with their separate reports. The edge
closed 76,938 of 76,938 slots and the fixture closed 76,929 of 76,929.
Each side has its own lifetime. Opening an edge slot need not start a
fixture call. All 44 gauges ended at zero with equal added and removed
bytes. During pressure and the full workload, 1,706 of 4,402 whole
scans were stable. Every one agreed with the ledger. In 288 scans a
writer prevented the additional copy. Those scans retained their original verdicts.

The receiver checked 865,366 callbacks across 757 managed connections.
The 859,182 comparable before-read and 865,266 comparable after-read
observations all conserved bytes. The remaining 6,184 and 100
observations respectively were moving. The managed queue accepted
and removed 6,762,543,952 bytes. The maximum socket unread count was
24,708 bytes. There were no observer errors or output cap hits.

Of 19,155 exact socket samples, 18,919 agreed and 236 moved during
the kernel queries. Of 16,287 samples in the measured interval,
3,852 hit a contended lock, 7,845 spanned changing revisions, 51 had
moving kernel counters despite identical table reads, and 3,948 lacked
simultaneous activity. That left 591 eligible samples, including 232
fully paired samples. The longest sampling gap was 149 ms.

| Measured five-minute window | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Periodic whole scans with backlog, control | 89 | 75 | 77 | 81 | 68 | 85 |
| Periodic whole scans with backlog, instrumented | 143 | 156 | 146 | 135 | 141 | 130 |
| Stable whole scans with backlog, either run | 0 | 0 | 0 | 0 | 0 | 0 |
| Stable single-socket witnesses | 98 | 101 | 129 | 83 | 87 | 93 |
| Fully paired single-socket witnesses | 40 | 31 | 52 | 43 | 29 | 37 |

The instrumented guest's median whole-system bracket took 5.750 ms
and its median exact-socket bracket took 71.958 µs. The two readers
have different scopes. A private socket observation cannot recover
an unobserved state for the remaining sockets.

## Independent full-socket diagnostic

The [follow-up plan](../superpowers/specs/2026-12-27-http3-queue-survey.md)
keeps both original observers. A separate thread on CPU 0 uses a fresh
file description. It copies the live ledger, reads complete IPv4
established TCP and UDP dumps plus the namespace counters, and copies
the ledger again. It defers decoding and aggregation until after the
second copy. The application, provider and client continue running.
Linux enumerates sockets sequentially. No single atomic kernel snapshot
is assumed.

The reader schedules a regular scan about every 400 ms and checks for
additional active periods every 4.931 ms. It decides whether to take
an extra scan from the first ledger image, before examining any
socket. These active samples test whether a state occurs. They cannot
estimate the fraction of time spent in that state. A changed revision,
contended read, incomplete dump or changing socket state cannot earn a
witness. The replay independently checks the original gate and then
excludes observations missing a live hop or overlapping an exact
socket query. Additional 1 ms and 5 ms exclusions test timing sensitivity.

In the short run all 744 measured offers succeeded. The reader obtained
15 complete simultaneous observations during the 20 s measurement,
one fully paired. Fourteen, including the paired observation, remained
after the 5 ms exclusion. The original sampling failures stay in the
matched report.

The [sustained survey report](../../benchmarks/results/2026-12-27-http3-queue-survey.json)
and [raw files](../../benchmarks/results/2026-12-27-http3-queue-survey/)
cover a fresh build at
`bab949aed9c3c6b0b1e255b96e16fb3524aa0049`. The diagnostic passed its
independent checks in all six windows. The original periodic check
again found no qualifying observation and remained the only failure.
Replay exits 1 to keep both judgments visible.

The independent guest completed **65,879 of 65,879** measured offers.
Its peak summed RSS was 194.676 MiB. The last five-minute median was
36 KiB below the first. The high-water marks across 61,720,581
publications were 176,128 bytes per stream and 828,495 bytes aggregate.
All owners retired. Both cancellation confirmations took at most
23.168 ms. The guest released both leases and the child exited in
471.092 ms. Injected packet loss was 0.499986% toward the server and
0.499980% toward the client. All 38 provider gauges agreed and none
of the 866,229 managed reads had an unexplained byte discrepancy.

| Independent full scans during measurement | 1 | 2 | 3 | 4 | 5 | 6 | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stable with simultaneous backlog | 171 | 177 | 214 | 189 | 208 | 183 | 1,142 |
| Outside exact socket query | 170 | 176 | 213 | 188 | 206 | 183 | 1,136 |
| Fully paired outside exact query | 54 | 54 | 64 | 60 | 60 | 53 | 345 |
| Excluding ±5 ms around each query | 147 | 146 | 195 | 159 | 178 | 158 | 983 |
| Fully paired with ±5 ms exclusion | 51 | 49 | 62 | 53 | 51 | 48 | 314 |

The independent reader logged 423,136 attempts and 2,937 missed
clock ticks. Inactive readings skipped 298,295 optional dumps. A busy
first lock prevented 28,568 reads. Of 96,273 full dumps, 10,483 lost
the second lock and two encountered a socket changing state. All
85,788 complete observations retained both endpoints. The replay
screened even the available data from incomplete observations and
found no counterexample. The measured interval included 74,769
complete observations. The longest gap was 359 ms. The median bracket
was 562 µs.

Most qualifying readings came from activity-triggered scans. Of the
1,136 outside the exact query, only 21 came from regular scans, with
none in the second window. The table establishes simultaneous activity
in every window for the independent reader. It does not establish a
prevalence, prove the regular sampler sufficient, or change the
previous runs.

**One reproducible example.** In [complete scan 25,021](../../benchmarks/results/2026-12-27-http3-queue-survey/sustained/queue-survey.jsonl.gz)
at 685.113 s after workload start, 18 edge slots matched 18 fixture
slots. The adapter charged 466,877 bytes. Unread HTTP/2 and QUIC ingress were
32,768 and 32,756 bytes. QUIC held 65,848 stream send bytes. The
combined screen gave 598,249 bytes and a 74,537-byte stream upper
estimate. At the same time the managed application sockets had 43,552
unread bytes and the engine's managed selector held 4,304 bytes.
The bracket lasted 346,709 ns. The nearest exact probe was 31.17 ms
away. Socket and selector bytes can overlap the credit and remain
separate from the charge.

## What the measurement covers

The [prior TCP study](http3-private-tcp.md) captured private socket
backlog but missed it in every stable sustained observation with
TCP_NODELAY enabled. This experiment follows the
[measurement plan](../superpowers/specs/2026-12-27-http3-queue-changes.md).
It preserves the original whole-system check and the
[frozen acceptance gates](acceptance-gates.v1.json).

The two matched guests run identical clean standalone App Engine code
at `7d5a369b70bcf7a5d0e4a5119023c2b0be2587c4`. Both use four virtual CPUs and
6 GiB of guest memory with only loopback available. The client, nginx
and samplers share CPU 0. The edge, managed fixture and engine each have
a separate guest CPU. The Apple M4 Max host is shared. The guest uses
Linux 6.18.60 on ARM64, CPython 3.15.2, nginx 1.26.3 and the Go 1.27.2
lab build. Both guests use the private TCP_NODELAY policy, strict hybrid
TLS, the dedicated MCP gateway, the 16-request identity cap and the same
Go lab overlay.
Only the instrumented guest creates the private measurement table.

Each lane holds eight replacement streams, sends ten short calls per
second and uploads 1 MiB every five seconds. The 300 s warm-up precedes
1,800 s of measurement. A QUIC test shim drops every 200th packet in
each direction. The standard launcher, production bindings and Atrium
are outside this workload.

The [reproduction guide](../../scripts/http3-buffer-lab/isolated/README.md#queue-mutation-study)
includes the short tests, full runs, offline replay and rollback. Keep
the ordinary launcher on the conventional profile. Removing the
measurement flags disables the extra observers. All source changes here
are confined to the bench, tests and documentation.

## Measurement boundaries

| Boundary | Observations |
| --- | --- |
| Adapter and fixture | Upload credit, response copy, outstanding response credit, upload receiver |
| Go TLS and HTTP/2 | 12 TLS gauges on the server and client sides plus unread input, DATA handler and scheduled DATA |
| QUIC and HTTP/3 | Unread input, total stream send, small responses, datagrams, crypto and stream retention, retransmission and pending writes |
| Engine SSL | Input and output BIOs, pending plaintext, plaintext write backlog, combined TLS staging and selector output for each private listener |
| Managed HTTP | AnyIO read queue and the underlying selector's pending output |

The [ledger](../../scripts/http3-buffer-lab/queue_changes.py) uses a
fixed 12 KiB shared file in the disposable guest's private memory
filesystem. Every registered mutation updates a monotone revision.
A nonzero change to a gauge also updates its count, net additions and
removals, current occupancy, current largest owner and both peaks.
One credit update can change multiple gauges. Opening a slot or
retiring an empty slot also advances the ledger. Step counts and counts
of nonzero byte changes therefore answer different questions.

The [Go overlay](../../scripts/http3-buffer-lab/changes_overlay.py)
observes each existing meter update under that meter's lock. The engine
also observes individual SSL operations and selector buffer changes,
including drains that do not require another TLS callback. The managed
reader tracks the pinned AnyIO queue's append, split, consume and
retirement paths. Only anonymous sizes and counters leave the guest.
Slot associations stay inside the live collector.

Writers use a short exclusive [file lock](https://man7.org/linux/man-pages/man2/flock.2.html).
Readers copy the table under a nonblocking shared lock, release it, and
then call the kernel. A failed lock attempt gives no occupancy evidence.
An odd revision invalidates a partially published update. Every captured
slot must reconcile with the adapter gauges. The replay checks monotone
counters, conservation and terminal drain. It compares each provider's
change count, peaks and final levels with separately emitted quarter-second
records. Both views share the underlying provider hooks, so their
agreement cannot detect an allocation those hooks never expose.

## Budget interpretation

The adapter budget is 16 MiB and the per-exchange budget is 256 KiB.
At every publication the ledger charges outstanding upload credit,
response copy and response credit plus the three HTTP/2 and three
HTTP/3 payload gauges. The receiver overlaps upload credit. The stream
screen sums the largest current adapter owner in each gauge and the
larger of the two protocol sums of current largest owners. Different
owners can contribute. It is deliberately conservative. Both screens
preserve the high-water mark even if a queue drains before the next
periodic report. The replay also checks the 32 KiB windows, 16 KiB copy
and 64 KiB ingress limits.

The screen keeps TLS records, retransmission views, socket allocations
and application memory separate. Some are aliases. Connection-wide
bytes cannot be attributed to one stream by dividing by the stream
count. Summing unrelated peaks would not establish simultaneous use.
The table is a serial record of published observations. It cannot
expose changes inside an opaque provider call, guarantee a process
memory cap or account for arbitrary uncooperative application heaps.

## Kernel evidence

The original sampler still reads the complete socket set between
independent edge, engine and fixture snapshots. The extra ledger copy
must agree with every stable legacy snapshot where the copy succeeded.
A stable reading requires unchanged non-resetting revisions and values.

The [private reader](../../scripts/http3-buffer-lab/isolated/queue_kernel.py)
checks each managed read callback before and after delivery. While the
receive count and TCP state are stable, the cumulative bytes delivered to
AnyIO plus the socket's unread bytes must equal the
[Linux TCP receive counter](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/tcp.h#L252-L264).
A split and requeued tail does not count as newly delivered data.
State transitions and moving receive counters stay visible.

At most once per 100 ms a managed read also triggers two table copies
around three readings of that same socket. Direct socket queries bracket
a [Linux socket diagnostic](https://github.com/torvalds/linux/blob/v6.18/net/ipv4/tcp_diag.c#L20-L35).
The replay compares cumulative receive, unread, unsent and total send
counters. Only unread or unsent bytes count as backlog. The
[total send counter](https://github.com/torvalds/linux/blob/v6.18/net/ipv4/tcp.c#L633-L650)
can include sent data awaiting acknowledgement. Before load, the guest
compares both ends of a nonempty connection against a full kernel dump
and `ss`, with an additional nonempty UDP socket.

A private witness requires unchanged table bytes and revision, matching
kernel readings, live adapter credit or copy and simultaneous provider
occupancy under the original predicate. An observation with no missing
edge or producer slots is also fully paired. The read callback can
extend the backlog of the socket being measured. This series measures
that one socket. Its witness count never replaces a whole-system check.

## Verification and decision

The [matched replay](../../scripts/summarize_http3_queue_changes.py)
and [survey replay](../../scripts/summarize_http3_queue_survey.py)
regenerated both reports byte for byte. They exit 1 because
`joint_measurement` failed. The separate `independent_survey` verdict
is `PASS`. A second calculation directly from the archived records
agreed on measured offers, short-request percentiles, RSS medians,
turnover, terminal drain, socket witnesses and exclusion counts.
All 264 raw file digests matched. The archive excludes the private
table and raw socket diagnostic packets.

Go module verification, vet, race tests for the normal build and both
instrumented overlays passed. The pinned networkless Linux suite passed
274 tests, including full and exact kernel reads on the same live
socket. The focused Python 3.10 and 3.12 suites each passed 258 tests
with four platform skips. An empty environment and an explicit
conventional profile both resolved to no Go lab.

The final macOS suite passed 1,139 tests with 16 skips, one deselected
public-bind test and an existing Starlette test-client deprecation
warning. Six platform and topology skips passed in the networkless
Linux suite. The clean, jitter and bandwidth, NAT rebinding and path
migration profiles also passed separately. Six optional live tests
involving 1% random loss, burst loss, disconnects or UDP blocking
were outside this comparison.

Keep atrium-yzhv0r.15 and P04 open. The data support bounded observed
occupancy and resident memory for the cooperative managed workload.
The older periodic method did not capture a qualifying state. The new
reader's shorter brackets and activity triggers changed together,
so this experiment cannot isolate their effects. Neither reader
establishes a hard cap for opaque provider allocations, unconstrained
applications or simultaneous public MCP traffic. Retain the original
evidence when evaluating future changes to the primary measurement
method. No production adoption follows from this lab result.
