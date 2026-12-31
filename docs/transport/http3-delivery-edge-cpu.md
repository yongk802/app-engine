# Where the remaining HTTP/3 CPU cost goes

**Do not adopt the profile-guided build.** Across twelve fresh
pairs it saved **1.9% of file CPU on the Go edge** with a pointwise
95% interval from 0.3% to 4.2% saved. The combined edge and engine
saving was **1.2%**. Its interval runs from a 3.6% saving to a 0.2%
increase. File throughput fell 2.7% with an interval allowing an
8.7% loss, outside the 5% margin. File completion p95 was 0.3%
lower, though the median rose 1.7%. First data p95 increased 0.4%.

For metadata the estimated stack saving of 3.0% was also uncertain.
Rate fell 1.3% and both p95 values rose 2.3%. The planned test
required both stack CPU upper bounds below 1, both throughput
lower bounds at least 0.95 and every latency upper bound at most
1.10. The CPU and file throughput conditions failed. The latency
conditions held. Only the within-Go test completed.

The [prior complete control](http3-delivery-link-scheduling.md)
measured **2.692×** the nginx H2 stack CPU per 1 MiB file. Reaching
the 1.10× allowance from there requires reducing whole-stack CPU
by **59.1%**, or edge CPU by 76.5% with engine cost unchanged.
The Go edge's user CPU alone exceeded the entire allowance in
each of those 16 pairs. Neither more efficient Python nor
eliminating kernel cost alone would have met that budget.
Keep TLS, authorization, retry and buffering protections intact.
The [CPU placement study](http3-delivery-placement.md) tested
separate CPUs within the same server budget. A follow-up comparison
should measure kernel and user time with real NIC offload and an
independent shaper. A loopback result alone cannot establish
production performance.

## Results for twelve matched pairs

Each stack served 200 timed requests per workload per block.
Absolute figures are medians over the twelve blocks. Rate is verified
responses per second. CPU and latency are ms per verified response.
Stack CPU combines both processes before taking the median.

| Build | Body | Rate | Stack CPU | Edge CPU | Engine CPU | First p50 | First p95 | End p50 | End p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Go | File | 3.289 | 32.255 | 25.360 | 6.895 | 54.043 | 61.347 | 1109.228 | 1657.154 |
| Go | Metadata | 64.574 | 1.292 | 0.432 | 0.859 | 58.099 | 66.242 | 58.100 | 66.243 |
| Go PGO | File | 3.199 | 32.672 | 25.507 | 7.100 | 54.211 | 61.700 | 1138.320 | 1652.296 |
| Go PGO | Metadata | 63.788 | 1.286 | 0.419 | 0.867 | 59.128 | 67.916 | 59.128 | 67.916 |

Each interval below uses 10,000 whole-pair bootstrap draws, seed
20261222. Estimates are pointwise 95% intervals around the median
of paired ratios. Ratios of the separate absolute medians can give
a different sign because they discard pairing. Higher rate is better. Lower CPU and latencies are
better. The wins column counts
pairs with lower CPU for the candidate.

| Candidate / control | Body | Rate | Stack CPU | Edge CPU | Engine CPU | CPU wins |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Go PGO / Go | File | 0.973 [0.913, 1.041] | 0.988 [0.964, 1.002] | 0.981 [0.958, 0.997] | 1.006 [0.996, 1.026] | 8/12 |
| Go PGO / Go | Metadata | 0.987 [0.976, 1.004] | 0.970 [0.932, 1.020] | 0.953 [0.889, 1.006] | 0.978 [0.945, 1.039] | 7/12 |

| Candidate / control | Body | First p50 | First p95 | End p50 | End p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| Go PGO / Go | File | 1.000 [0.999, 1.002] | 1.004 [0.965, 1.071] | 1.017 [0.996, 1.037] | 0.997 [0.977, 1.015] |
| Go PGO / Go | Metadata | 1.019 [0.995, 1.031] | 1.023 [0.996, 1.045] | 1.019 [0.995, 1.031] | 1.023 [0.996, 1.045] |

The seed groups repeat workloads on one guest. These are descriptive
ratios. They do not describe a population of devices.

| Body | Rate 20261222 | Rate 20261224 | CPU 20261222 | CPU 20261224 |
| --- | ---: | ---: | ---: | ---: |
| File | 0.970 | 1.003 | 0.990 | 0.984 |
| Metadata | 0.983 | 1.002 | 0.938 | 1.006 |

## Resource and link checks

The two preflight pairs passed 256 requests and 32 additional
warm-ups. The longest preflight driver took 12.03 s against a 32 s cap.
All **9,600 timed requests and 192 primes** completed. The 24
timed arms took 1,651 s combined with 0 CPU throttles. Each restored
the link and removed the containers. No counted server errors or
retained worker, socket or lease counts remained.

The configured 0.5% each way produced these ranges including
primes. Worker completions include primes. Per-arm peak was at
most 4 of eight workers. File edge times here come from separate
100 Hz process counters and can differ from the finer CPU clocks.

| Build | Client to edge % | Edge to client % | File workers finished | File edge user ms | File edge system ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Go | 0.5014–0.5415 | 0.1990–0.2273 | 2,447 | 14.375 | 11.100 |
| Go PGO | 0.4996–0.5402 | 0.2025–0.2259 | 2,448 | 14.225 | 10.875 |

One ordinary Go file and one metadata response took the normal
fresh private path because the end signal arrived late. Neither
used a second attempt. Those responses remain in the measurements.
No PGO response encountered that condition.

## Why the original comparison stopped

A first test executable failed its [linker startup check](../superpowers/specs/2026-12-31-http3-edge-cpu.md#observer-startup-correction)
before traffic. With corrected symbols, four complete four-way
blocks on `233029ce4180c552d555bb55ee52105774f41a72` verified 6,400
timed responses. In the next block nginx H2 returned an
[HTTP 502](../../benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-2/block-11.json.gz)
at file index 121. It completed 199 of 200. The fixed diagnostic
counters recorded one premature close while reading upstream
response headers, no timeout and no engine error. Both containers
were removed and the shaper was restored. The [trial](../../benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-2/)
stopped without a verdict. No failed request was retried.

The following are descriptive ratios from the four complete blocks
only. They do not replace the earlier 16-pair control. For the same
number of delivered bodies, the reverse direction saw more than
twice as many packets with both HTTP/3 implementations. Counts
include both bodies, primes and shaper drops. No frame classification
is possible from them.

| Relative to nginx H2 | File CPU | File rate | File end p95 | Client to edge packets | Edge to client packets |
|---|---:|---:|---:|---:|---:|
| Go | 2.897 | 1.466 | 0.685 | 2.187 | 1.047 |
| Go PGO | 2.936 | 1.416 | 0.683 | 2.210 | 1.047 |
| Caddy H3 | 2.882 | 1.491 | 0.657 | 2.210 | 1.045 |

There is an upstream timeout mismatch worth isolating. The
[fixture](../../scripts/transport_benchmark_tls.py) sets the [upstream idle limit](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#keepalive_timeout)
to 30 s and disables proxy retries. The reference launcher leaves
Uvicorn 0.54.0 at its [5 s default](https://uvicorn.dev/settings/#timeouts). The receipts do not identify whether this request reused
an idle connection, so the cause is unproven. Keep retries disabled.
A shorter proxy idle limit would be a separate diagnostic, never
a replacement for the frozen control.

The [native-only study](../superpowers/specs/2026-12-31-http3-udp-fill.md)
uses new data throughout. The first native socket meter counted
a Linux deadline wake-up as a negative batch. It stopped after
64 verified responses with no usable observation. The private
regression test reproduced the −1 deadline return and passed
three times after the correction. Only a terminal wake-up after
an explicit immediate deadline is recognized separately.

## What the profiles say

In the stopped four-way study, the ordinary Go edge recorded 457 and 489 CPU
samples. Of 946 samples, 945 had a recognized symbol. These counts
are inclusive stack matches across both workloads. They overlap,
and they neither measure exclusive function time nor predict
recoverable CPU. The Python engine and kernel work outside the
process are outside the sampled stacks.

| Stack category | Samples | Share |
|---|---:|---:|
| quic-go including HTTP/3 | 777 | 82.1% |
| System call frames | 412 | 43.6% |
| UDP writes | 195 | 20.6% |
| UDP reads | 146 | 15.4% |
| UDP read or write with a system call | 273 | 28.9% |
| Scheduling, including polling and waits | 203 | 21.5% |
| UDP read, write or scheduling | 482 | 51.0% |
| QUIC packet packing | 146 | 15.4% |
| Proxy copy | 118 | 12.5% |
| Private response reads | 105 | 11.1% |
| Crypto library outside TLS package | 67 | 7.1% |
| GC and allocation | 44 | 4.7% |
| Handshake or certificate verification | 10 | 1.1% |
| Proxy flush | 8 | 0.8% |

Both profiles independently place UDP reads and writes near 36%.
The scheduling count includes 132 samples also tagged as system
calls. The wide gap between the stack CPU target and even the
combined UDP and scheduler share makes a single socket change a
poor plan for closing the whole gap.

In the separate socket test, **20,362 successful writes carried
58,814 logical datagrams**, or 2.89 per call. Of 20,233 writes
requesting segmentation, 11,543 carried multiple datagrams.
Those calls carried 85.0% of the logical datagrams. There were no
write errors. [UDP segmentation](https://quic-go.net/docs/quic/optimizations/)
is already in use at the send API on this guest.

The independent native study used fresh profiles with **899**
samples, all recognized. Its UDP share was 299 of 899 (33.3%),
scheduling 166 (18.5%) and their union 403 (44.8%). Of the
sampled stacks, 382 (42.5%) contained system calls. Only ten
included handshake or certificate work. These are warm-request
profiles from both bodies collected before the timed comparisons.

## Are larger UDP buffers likely to help?

The [two new socket probes](../../benchmarks/results/http3-static-delivery/linux-edge-cpu-native/)
used the actual send metadata and delegated receives to the
[same Linux batch reader](https://github.com/quic-go/quic-go/blob/v0.67.0/internal/udp/conn_oob.go#L103-L118).
Across 128 checked requests, 16 primes and startup and shutdown,
21,826 writes carried 58,593 logical datagrams. All 21,704 writes
requesting segmentation had the provider's 20 KiB backing buffer.

* Only **140 of 21,704 (0.65%)** ended with a full segment and
  insufficient space for one more. That is a necessary condition
  for capacity alone to bind. A larger buffer still might not
  help those calls because the [provider checks pacing, congestion,
  available data and ECN](https://github.com/quic-go/quic-go/blob/v0.67.0/connection.go#L2763-L2818).
  Another 4,548 writes ended in a short segment.
* Only **25 of 8,956 (0.28%)** nonempty read returns filled all
  [eight slots](https://github.com/quic-go/quic-go/blob/v0.67.0/internal/udp/conn_linux.go#L27).
  The reader returned 14,254 messages, averaging 1.59 per call.
  A full batch does not establish that another message was available.
  Each probe reported one terminal deadline interrupt and zero send
  errors. Receive counts are successful API returns, not syscalls.
* One write overlapped another at the observed socket. This cannot
  reveal work still in the provider's queues. There is little evidence
  for adding waits to collect sends. Preserve [QUIC pacing](https://www.rfc-editor.org/rfc/rfc9002.html#section-7.7)
  and all existing queue bounds.

Keep the acknowledgment policy unchanged. The [pinned provider](https://github.com/quic-go/quic-go/blob/v0.67.0/connection.go#L527-L536)
disables ACK frequency negotiation. Changing the client's
[acknowledgment policy](https://www.rfc-editor.org/rfc/rfc9000.html#section-13.2.1)
could change loss recovery. This experiment uses no client change.

## Reproduce the compiler study

The [new plan](../../benchmarks/results/http3-static-delivery/linux-edge-cpu-native/plan.json.gz)
and [training receipt](../../benchmarks/results/http3-static-delivery/linux-edge-cpu-native/build.json.gz)
pin standalone revision `71dfdf3b0efa6d68ed5eb9ff933d7993db0aed3c`, Go 1.27.5,
quic-go 0.67.0 and the Linux ARM64 guest on an M4 Max host.
Two private CPU profiles on the ordinary UDP socket trained a
[profile-guided Go build](https://go.dev/doc/pgo). The raw and
merged profiles were discarded after checking their digests.
A fresh run produces new training data. Neither timed executable
contains the socket or CPU observer.

Each arm used [the original link](http3-delivery-path.md#what-ran),
two server CPUs and two driver CPUs. Native builds used one logical
Go processor, bounded file workers, one attempt, the existing
identity checks and a hybrid-required private mTLS hop. Clients
verified H3, TLS 1.3, X25519MLKEM768, AES-128-GCM, length, digest
and EOF. Four warm connections carried a 1 MiB file and a 39-byte
metadata response. No timed request needed a new client handshake.
The tests cover steady delivery on this guest. They do not measure
cold-handshake capacity or qualify a deployment, MCP, mobile
clients or desktop sessions.

Replay the pinned inputs using the tests on the results branch.
For a fresh lab run, use the clean measurement revision with its
pinned offline toolchain and images, an absolute private scratch
directory outside the checkout and a future Unix deadline. The
deadline is checked before each arm. Allow time for build and cleanup.

```sh
python -B -m pytest -q tests/test_http3_delivery_edge_cpu*.py
python -B scripts/run_http3_delivery_edge_cpu.py --native-only \
  --output "$LAB/compiler" --stop-epoch "$STOP_EPOCH"
```

Omit the profile and test-only flags for ordinary builds. There is
no retained default profile, installed service, public listener,
credential or production change from either run.
