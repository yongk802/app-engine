# Simultaneous MCP buffers and the P04 periodic check

**P04 remains open.** All four guests delivered every measured managed
request and authenticated MCP call. Memory stayed within the frozen
limits. All 450 large calls in the instrumented mix showed nginx,
OpenSSL and TCP holding bytes at the same time. Peak visible ingress
was 147,632 bytes. The original periodic reader failed in every guest.

The [saved comparison](../../benchmarks/results/2026-12-29-http3-mcp-queues.json)
keeps the [raw evidence](../../benchmarks/results/2026-12-29-http3-mcp-queues/)
for every attempt. The fixed reader and sustained gateway checks pass.
The original reader, failed pilot and first short control remain in
the decision. Go is off by default. This study changed only standalone
lab tooling and evidence. It did not touch Atrium or deploy a service.

## What ran

Each profile ran separately in a fresh four-vCPU, 6 GiB Linux arm64
guest with only loopback available. The Mac host was shared. The
[previous study](http3-mcp-p04.md) describes CPU placement and
client credentials. The Go edge handled managed H2 and H3 with one
in 200 QUIC packets dropped in each direction. MCP used the dedicated
mTLS nginx gateway over HTTP/1.1. Both paths ended at the same engine.
The seven private preflight accepts are separate from load. The
[preflight](../../scripts/verify_http3_deployment_tls.py) also
checks refusals before load, including the wrong client role and
absence of a client certificate. A rejected request can appear in
the nginx trace without an engine accept.

The [schedule](../../scripts/http3-buffer-lab/isolated/mcp_discovery.py)
adds one authenticated `tools/list` each second with a 750 ms deadline,
no retries and rotating MCP protocol versions. The first 300 seconds
warm up the system. The next 1,800 seconds supply six five-minute
windows. In the two padded profiles, one request in four is 144 KiB.
The tool and its authorization are the same for both body sizes.
Compare the same body mix with and without the new observers. The
padded control runs last to reverse the order for that comparison.
The cost figures describe sequential runs on this host. They cannot
separate instrumentation effects from changes in host load.

## What occupied the three queues

The instrumented large-request mix produced **6,480 same-callback
observations on all 450 measured large requests**. Every five-minute
window contained 75 different large calls with a positive reading.
Of those calls, 90 contained eight qualifying callbacks and 360
contained sixteen. All were on the incoming client connection. None came
from a response, a small request, or the private gateway leg. The
small bodies were 60 or 61 bytes after warm-up. They did not leave
measurable plaintext in OpenSSL at these hooks.

### Following one request

For the first measured large request, slot 300, the largest observed
three-queue total was **147,632 bytes**. The JSON body was 147,456
bytes. The kernel held wire bytes that can include TLS overhead.
This calculation excludes physical allocations, the file offset and
acknowledgements. The three columns describe different ranges of
data at one callback. No separate high-water marks enter the sum.

| Gateway sample | Time after launch, µs | nginx input, B | OpenSSL ready, B | TCP unread, B | Visible total, B |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4,264 | 739.333 | 674 | 15,710 | 131,248 | 147,632 |
| 4,265 | 753.000 | 8,192 | 7,518 | 131,248 | 146,958 |

Sample 4,264 took 4.834 µs. All four TCP readings agreed. The second
callback received 8,192 fresh bytes from the ready queue. The earlier
674 bytes had left the current input chain. They could still be
retained elsewhere inside nginx.

Across the measured mix, all 4,410 comparable transfers agreed
exactly on 35,884,080 bytes. The input filters accounted for all
66,437,026 request bytes, including the small requests. Each large
body reached a logical spool length of 147,456 bytes by the upstream
header callback. The private spool was empty on shutdown.

The [engine trace](../../benchmarks/results/2026-12-29-http3-mcp-queues/padded-observed/fixed/mcp-engine.jsonl.gz)
later shows 32,812 bytes in the private TLS input BIO and 115,348
unread TCP bytes at sample 6,333. The ledger held 300,280 bytes in
aggregate with eight H2 and eight H3 slots, all paired. This engine
reading began 2.810041 ms **after** gateway sample 4,264 ended.
The two readings are from different sockets
at different times. Adding them would count data twice. The full
call took 7.341 ms.

The [gateway trace](../../benchmarks/results/2026-12-29-http3-mcp-queues/padded-observed/fixed/mcp-nginx.jsonl.gz)
also illustrates the cost of adding isolated peaks. Its largest
measured input buffer was 8,192 bytes. Combining that value with
the largest ready and unread counts would give 155,150 bytes. No
qualifying input callback showed that total.

### Coverage in the two instrumented guests

| Measurement | Ordinary bodies | Large-request mix |
| --- | ---: | ---: |
| All nginx callbacks including preflight and warm-up | 11,405 | 29,687 |
| Inside measured calls | 9,595 | 25,223 |
| Median callback bracket, µs | 4 | 2 |
| All private engine TLS changes | 37,935 | 43,597 |
| Inside measured calls | 31,941 | 36,804 |
| Stable exact TCP comparisons inside calls | 24,300 | 28,878 |
| Fewest stable comparisons per call | 13 | 13 |
| Median private bracket, µs | 23 | 23 |
| Peak measured engine TLS total, B | 3,342 | 116,025 |
| Private simultaneous samples | 141 | 3,198 |
| With every managed slot paired | 139 | 2,925 |
| Distinct calls with a private overlap | 141 | 591 |

| Positive samples in each five-minute window | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Gateway, ordinary bodies | 0 | 0 | 0 | 0 | 0 | 0 |
| Gateway, large mix | 1,072 | 1,048 | 1,088 | 1,064 | 1,104 | 1,104 |
| Private engine, ordinary bodies | 28 | 20 | 22 | 18 | 24 | 29 |
| Private engine, large mix | 514 | 513 | 535 | 535 | 551 | 550 |

The independent TCP comparison requires two identical direct readings
and a matching kernel diagnostic. Every measured call had a comparable
reading with positive TLS occupancy. A private simultaneous sample
requires additional evidence of managed work on both protocols,
unchanged ledger state and private backlog. Of the 3,198 samples in the
large mix, 3,057 came from the large calls and 141 from the small calls.
The full namespace survey, which requires both ends of **both** MCP
connections and all managed endpoints, still recorded no simultaneous
managed payload, MCP TLS and MCP backlog in either instrumented guest.

Each nginx trace reconciled all 2,100 successful exchanges. The
private probe observed every total change. Both added and
removed bytes were 17,172,851 for ordinary bodies and 94,657,460
for the mix. These turnover counts include transitions
between internal queues. Each guest recorded two lookups racing teardown.
None earned a stable comparison. No trace overflow, unreconciled
callback, stable counter disagreement or individual queue reading
above the diagnostic 256 KiB screen was found.

## Sustained load

| Profile in execution order | Managed successes / offered | H2 / H3 short p95, ms | MCP p50 / p95 / p99, ms | Mean server / guest cores |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 65,727 / 65,727 | 12.995 / 14.103 | 4.699 / 7.855 / 10.551 | 0.362 / 0.478 |
| Observed | 65,641 / 65,641 | 13.860 / 14.898 | 6.036 / 10.308 / 14.703 | 0.363 / 0.480 |
| Padded observed | 65,691 / 65,691 | 13.463 / 14.534 | 6.482 / 11.356 / 15.427 | 0.365 / 0.482 |
| Padded | 65,652 / 65,652 | 13.581 / 14.546 | 4.932 / 9.161 / 12.232 | 0.361 / 0.479 |

All 306,463 managed offers across warm-up, measurement and drain
succeeded, including the 262,711 measured requests above. All four
guests passed admission, identity, overload, TLS and payload checks.
For the [capacity checks](../../scripts/summarize_http3_resource_policy.py),
the 17th request for an identity returned 429 on H2, H3 and the
mixed path. Another identity continued to work with all 16 holds
active. The original identity recovered after release. Deliberate
QUIC packet loss was 0.4999–0.5000% per direction when rounded to
four decimal places.

Each guest delivered all 300 warm-up and 1,800 measured MCP calls,
including 600 measured calls per protocol version. All 2,100 gateway
records per guest reported HTTP/1.1 200, TLS 1.3,
`TLS_AES_256_GCM_SHA384` and group `0x11ec`. The group identifies
[hybrid key exchange](https://www.iana.org/assignments/tls-parameters/tls-parameters.xhtml#tls-parameters-8).
Client certificates and the bearer were still required. No request
was retried. Each guest reported 2,107 private accepts with TCP_NODELAY,
including the seven preflight accepts.

The reported MCP percentiles start at actual launch. With observers,
p95 rose **2.453 ms** on ordinary requests and **2.195 ms** on the large
mix overall. Within the mix, small-call p95 went from 9.085 to 10.347 ms
and large-call p95 from 9.407 to 12.813 ms. Scheduled-to-completion
p95 was 9.999, 12.137, 13.261 and 10.652 ms respectively in run order.
Server CPU increased 0.41% in the ordinary pair and 1.00% in the padded
pair. Guest CPU, including observers and load generation, increased
0.40% and 0.66%. Keep the callbacks optional. They have a measurable
cost on these runs.

### Memory and release

| Profile | Peak server RSS, MiB | Growth in summed RSS, KiB | Peak managed stream / aggregate, B | Exact socket checks agreed / moving | Slower cancellation, ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 194.176 | +744 | 159,779 / 803,681 | 18,414 / 148 | 14.839 |
| Observed | 194.023 | −296 | 159,779 / 820,513 | 18,468 / 118 | 14.607 |
| Padded observed | 193.512 | +1,842 | 159,779 / 790,006 | 18,502 / 111 | 14.002 |
| Padded | 194.207 | +1,978 | 159,779 / 793,536 | 18,511 / 111 | 15.543 |

The [frozen P04 limits](acceptance-gates.v1.json) allow 262,144
managed bytes per stream and 16,777,216 globally. Each guest produced
60 RSS samples in every five-minute window. The first and last
window medians for each component and the sum stayed within the
larger of 10 MiB and 5% growth. The largest component rise was
2,176 KiB for the engine in the padded observed guest. The gateway
and application medians were unchanged in all four. The sum is
computed at each timestamp before taking medians.

All 44 queue gauges drained. Provider histories reconciled with the
ledger. Each pair of cancellations was confirmed, both leases were
released, the application child exited, and no owned process remained.
Two cancellation observations per guest cannot qualify tail latency
or prove reversal of external side effects.

### Socket counters and packet loss

The Linux [socket drop field](https://github.com/torvalds/linux/blob/v6.18/net/core/sock.c#L3730-L3738)
is cumulative. In the observed ordinary run, 130 positive direct
engine readings came from five successful discovery slots, with
26 readings of one in each slot. In the observed large mix, 307 came
from eleven successful slots including three during warm-up. Each
slot started with zero and later showed one. Only one of the eleven
had a padded request. These counts include teardown in the same
scheduled second. They cannot serve as individual packet counts.

The padded control illustrates the same problem on the gateway.
The fixed survey returned a client-facing nginx counter of one
**46,314 times**. It first changed from zero to one in slot 1,031
at tick 50,822. The socket had zero unread and zero unsent bytes at
that reading. The call completed in 17.514 ms. The next observed
change was a return to zero at tick 98,575 near slot 2,000. Endpoint
groups can change membership. Both instrumented guests showed
cumulative received bytes falling at slots 1,000 and 2,000, consistent
with the nginx [keep-alive request limit](https://nginx.org/en/docs/http/ngx_http_core_module.html#keepalive_requests).
No socket identity is exported, so those other guests cannot prove
the control connection's lifetime.

Every guest had zero measured namespace deltas for TCP backlog,
receive-queue and zero-window drops and for UDP input and buffer
errors. TCP retransmitted segments were 2,069, 2,781, 2,005 and
2,424 in run order across the entire guest. These data cannot
attribute the per-socket increments to a cause or estimate a packet
loss rate. They remain distinct from the controlled QUIC impairment.

## Why the original periodic check still fails

Of 14,555 original scans, 2,497 found real managed private backlog.
**All 2,497 changed state during the read.** TLS revisions changed
in 2,493 and engine revisions in 2,496. There was no stable observation
in any of the 24 windows. Coverage in time and record validity both
passed. The failures were insufficient window coverage and a lack of fully
paired examples.

The [original reader](../../scripts/http3-buffer-lab/joint_probe.py)
obtains independent replies from the application and providers, takes
an extra ledger copy when available, runs the [socket survey](../../scripts/http3_socket_memory.py)
with `ss`, reads network counters and collects replies again. It waits
487 ms after finishing a scan. To count, queued bytes must be unread
or unsent on a managed private connection while the managed adapter
and providers are active. The same revisions must span the read.
Every five-minute window needs an observation. At least one must
also have all adapter slots paired. A positive transmit queue waiting
only for acknowledgements does not count.

The [fixed reader](../../scripts/http3-buffer-lab/isolated/queue_survey.py)
takes a direct kernel dump every 20.292 ms on an absolute schedule.
It compares two surrounding sets of revisions, then compares wider
readings at least 3 ms earlier and later around the same dump. The
independent result excludes interference with exact managed socket
queries during the inner read. Missing or changing outer revisions
cannot earn a wide observation.

The [cadence replay](../../scripts/http3_periodic_cadence.py) tests every
starting offset when keeping one out of each group of fixed ticks.
Skipped ticks retain their phase. The 487 ms subsets share a trace.
They isolate sensitivity to starting phase, without recreating the
original scan duration or its sleep schedule. The separate overlap
test excludes any original backlogged scan that touches an MCP call,
an exact managed kernel probe or even the outer span of a fixed
observation. This rules out direct timing overlap for that subset.
It cannot rule out residual CPU use or other scheduling effects.

| Profile | Original scans with backlog | Median bracket / kernel phase, ms | Outside all three timed intervals | TLS and engine both changed outside |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 630 | 6.491 / 5.088 | 140 | 140 |
| Observed | 601 | 6.627 / 5.124 | 102 | 102 |
| Padded observed | 651 | 6.632 / 5.136 | 125 | 125 |
| Padded | 615 | 6.741 / 5.155 | 109 | 109 |

Only 10, 6, 9 and 5 original backlogged scans respectively touched a
discovery call. All 476 outside all three timed intervals still
changed both TLS and engine state. Median duration there remained
5.877–6.002 ms. In 2,330 of the 2,497 scans the additional ledger
copy was available. Every closing set of replies differed from its
copy. In 1,869 cases the first replies already differed from that
copy before the kernel phase. Speeding up only the kernel read would
still leave a gap between independent replies.

### Same kernel data, different observation intervals

| Profile | Median inner / wider bracket, ms | Independent / fully paired | Wider retained / paired | Changed / missing outer reads | Eligible after excluding ±5 ms around exact reads |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 0.443 / 6.932 | 161 / 28 | 0 / 0 | 139 / 22 | 134 |
| Observed | 0.439 / 7.015 | 157 / 35 | 3 / 0 | 133 / 21 | 125 |
| Padded observed | 0.440 / 6.933 | 137 / 17 | 6 / 2 | 117 / 14 | 105 |
| Padded | 0.440 / 6.955 | 169 / 37 | 1 / 0 | 149 / 19 | 139 |

The fixed reader found at least 14 independent observations in
each window. Even excluding ±5 ms around exact probes left at
least 12 in each window. The last padded observed window had 23
eligible readings and no fully paired one. The fixed rule requires
a pair somewhere in the run. This run had 17 in earlier windows.
Widening the interval around the same dumps retained only ten of
624 independent observations. Of the other 614, 538 changed state
and 76 lacked a complete pair of outer readings. No wider series covered
every window.

| Starting offsets covering every window and at least one pair | 20.292 ms | 60.875 ms | 81.167 ms | 487 ms |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 1/1 | 3/3 | 4/4 | 1/24 |
| Observed | 1/1 | 3/3 | 4/4 | 1/24 |
| Padded observed | 1/1 | 3/3 | 3/4 | 1/24 |
| Padded | 1/1 | 3/3 | 4/4 | 3/24 |

The original scan is too long to reliably retain a stable busy
interval in this profile. Even short scans miss coverage at sparse
cadences. A scheduled read every 81.167 ms looked adequate in the
earlier captures but offset one missed the fifth window here. Keep the
20.292 ms independent reader and every offset in the diagnostic.
Do not choose a favorable offset or promote a decimated replay
to a live result. The fixed reader cannot replace the original gate
without an explicit decision about the measurement method.

## What the callback measurements prove

[Reproduction and rollback](../../scripts/http3-buffer-lab/isolated/README.md#mcp-gateway-buffer-measurements)
cover the [design](../superpowers/specs/2026-12-29-http3-mcp-queues.md),
[inputs](../../benchmarks/results/2026-12-29-http3-mcp-queues-inputs.json)
and the pinned worktrees. The same nginx 1.26.3 Debian executable and
OpenSSL 3.5.10 library ran on all four profiles. Two offline arm64 builds
of the [loadable filter](../../scripts/http3-buffer-lab/isolated/nginx/ngx_http_p04_module.c)
produced the same stripped module. The guest loads it only when the
private observer flag is present.

### Gateway

The single nginx worker reports lengths inside its synchronous
[request and response filter callbacks](https://nginx.org/en/docs/dev/development_guide.html).
A request observation counts the current unconsumed input chain. The
header hook counts the body already present in the upstream response
buffer. An output callback counts the chain about to be forwarded to
the client. A log callback marks HTTP completion and may follow the
client's final read. It is not a socket-close measurement. The replay
keeps all three data phases within one successful, correlated call.
The separate file range and temporary-file offset cannot earn a
memory observation. The stored offset is a logical length. The guest
uses tmpfs, whose page usage is outside the process RSS figures.

The worker reads the TCP socket, reads its own TLS counters, then
reads the socket again before returning control to nginx. The public
connection owns request and output observations. Only the private
connection can contribute the TLS and TCP readings for an upstream
header observation. Those two sockets are queried sequentially.
The worker owns the filter buffer and SSL object throughout the hook.
A qualifying observation requires all three conditions on one leg.

* The active filter or upstream buffer contains memory bytes.
* OpenSSL has immediately readable application plaintext or the nginx
  TLS write buffer has pending bytes. [SSL_pending](https://docs.openssl.org/3.5/man3/SSL_pending/)
  excludes unprocessed records. The pending-data bit is not a byte
  count. A zero [BIO query](https://docs.openssl.org/3.5/man3/BIO_ctrl/)
  can also mean that the operation is unsupported.
* The repeated established TCP readings agree on cumulative receive,
  unread, unsent, outgoing, memory and drop counters. The
  [not-sent field](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/tcp.h)
  must match [SIOCOUTQNSD](https://github.com/torvalds/linux/blob/v6.18/net/ipv4/tcp.c).
  Some bytes must be unread or unsent. ACK-only bytes are ineligible.

The ingress total uses the current nginx input memory, distinct pending
plaintext in OpenSSL and unread wire bytes in the kernel at a single
callback. Ciphertext may include record overhead. Never add the BIO
queries, socket allocator charges, file offsets, separate peaks or
duplicate header and output observations. The maximum describes these
visible queues at sampled times. It cannot establish all high-water
marks or an upper bound on internal OpenSSL allocations.

As a cross-check, when four TCP readings stay unchanged across two
consecutive input callbacks and the previous plaintext queue covers
the next chunk, the decrease in ready plaintext must equal the input
chain increase. Within one sequential JSON call, cumulative filtered
bytes plus remaining ready plaintext may neither go backwards nor
exceed the content length. The final input and response totals must
also agree with the exact client byte counts.

### Private engine

A separate [engine observer](../../scripts/http3-buffer-lab/isolated/mcp_engine.py)
runs on each change of the private MCP TLS total. It brackets a direct
socket read, a connection-specific kernel diagnostic and a second
direct read with two nonblocking snapshots of the queue ledger. It
records input and output BIO bytes, pending plaintext and plaintext
write backlog. A selector backlog is tracked separately. A stable
comparison requires matching direct reads and agreement with the
middle diagnostic. Each successful measured call needs a comparable
reading with positive TLS occupancy. Connection teardown, contention
and changing state remain in the raw capture. They do not qualify.

A stronger private overlap requires the same ledger revision, live
MCP TLS bytes, unread or unsent private TCP data, positive managed
charges and entries on both managed protocols. A fully paired example
also requires every managed slot to match. Charges can cover the same
data at different boundaries. An engine overlap and a gateway overlap
are separate observations, even when they belong to one call. The
worker has no access to the engine's ledger or its identities.

The [counter replay](../../scripts/http3_mcp_queue_analysis.py)
separates TCP payload from [socket memory and cumulative drops](https://github.com/torvalds/linux/blob/v6.18/include/uapi/linux/sock_diag.h).
A repeatedly observed positive counter does not represent a new loss
on each read. Loss injection applies only to the managed QUIC lane.
The MCP traffic here uses authenticated HTTP/1.1 on its dedicated
gateway, without tool execution or an MCP transport change.

## Preflights and corrective controls

The first three guests used `3bf327c`. All 22 ordinary calls succeeded
with and without the observer. All six larger calls in the instrumented
pilot returned 500 after the first 8,192 bytes. The callback traces had
no upstream for those responses. Their queue activity receives no credit.

A separate loopback HTTP control with the identical nginx executable
reproduced a permission error on a 147,456-byte body. The mode 0700
parent excluded the worker even though it owned the child directory.
The same request and four smaller controls all succeeded after relocating
only the [client body temporary directory](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_body_temp_path)
to the guest's existing nginx tmpfs. The engine root stayed private.
The isolated control checked the worker UID. The guest receipts check
the spool directory's nonzero owner, mode 0700 and terminal emptiness.

The failed pilot retained 411 of 412 engine transitions. Output at
24 bytes followed by input at 24 bytes left a 24-byte gap in serial
turnover, between established and closed socket readings. In a separate
loopback TCP control a close with unread data produced ENOTCONN and a
lookup that no longer matched the connection. This reproduces a
plausible race. The lost event's exact cause remains unknown. On the
corrected build a disconnected peer or a returned local listener can
be classified as a race only if the second direct read proves the
socket left ESTABLISHED. No raced sample may pass.

All corrected preflights used `c083d3a` and delivered 22 discovery
calls each. The larger profile pads every fourth read-only JSON-RPC
request with [permitted JSON whitespace](https://www.rfc-editor.org/rfc/rfc8259#section-2).
The parser ceiling stays at 160 KiB. Each arm uses the same versions,
authorization, 750 ms deadline and one call per second.

| Corrected run | Managed successes / offers | Eligible exact observations | Fully paired |
| --- | ---: | ---: | ---: |
| Ordinary | 729 / 729 | 4 | 0 |
| Ordinary repeat | 728 / 728 | 7 | 6 |
| Observed | 728 / 728 | 7 | 3 |
| Padded observed | 733 / 733 | 6 | 1 |
| Padded | 731 / 731 | 6 | 2 |

The first ordinary attempt failed exact-sample coverage. Its one
permitted repeat passed. Neither attempt changes the other's result.
The corrected instrumented short runs recorded 165 and 379 gateway
callbacks and 517 and 578 engine TLS transitions respectively. Each
had at least 13 stable private TCP comparisons per measured successful
call. All 48 comparable plaintext transfers agreed on 391,194 bytes
in the padded arm. There were 64 positive gateway callbacks and 29
fully paired private overlaps across its five measured large uploads.

## Verification and decision

The [independent receipt checks](../../tests/test_http3_mcp_queue_receipt.py)
use scheduled seconds to attribute observations, recalculate RSS from
process samples and verify the example and the original reader counts.
The [replayer](../../scripts/summarize_http3_mcp_queues.py) checks the
pinned build, measurement revision, workload, trust inputs and order.
All 552 archived files across twelve guests were checked against the
source files, including the redacted run receipts. The four individual
sustained replays matched the aggregate. Two full replays produced
identical JSON with SHA-256
`48052bf136a0b3dad0d35f656440b2cf7db0b4a7afba9b4581873f109ac2cde2`.
Both exited 1 as expected. The report preserves every failure.

At `822d4ac`, the macOS suite passed 1,314 tests with 17 skips and
one public-listener test deliberately excluded. The unprivileged,
networkless Linux run from a clean checkout passed all 503 HTTP/3
and assistant tests. Both environments reported the existing
Starlette test client deprecation warning. With either no profile
or the explicit conventional profile the Go edge resolved to off.
The default runtime, Go edge and frozen gate files are unchanged
from `de8f92f`.

The simultaneous ingress measurement is specific to these gateway
callbacks and bodies. It does not bound every OpenSSL allocation, the
entire nginx heap, the temporary filesystem, unrelated applications,
untrusted code or other MCP operations. The private and public
measurements cannot establish a single cross-process snapshot.

Retain the fixed and event-based evidence alongside the original
failure. The next measurement decision is whether a separately reviewed
direct reader can satisfy the original stability, coverage and pairing
requirements at lower cost. Preserve a slow control and test that
decision in fresh runs. Keep P04 and atrium-yzhv0r.15 open. The Go
lab stays disabled by default. There is no release authorization.
