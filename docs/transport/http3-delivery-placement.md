# Does separating the Go edge and Python engine save CPU?

**Separating the two server processes reduced CPU per verified file
in all 16 pairs.** The paired median saving was **8.6%**, with a
pointwise 95% interval of **6.1% to 9.1%**. The Go edge saved 7.0%
and the Python engine saved 13.3%. File throughput was 0.1% lower
and completion p95 was 0.5% faster. Completion p50 increased 1.8%.
The rate interval allows a loss of 4.4% or a gain of 1.9%.

The metadata result is less favorable. Its estimated CPU cost rose
3.4%, rate fell 0.4% and completion p95 rose 0.3%. The interval
for CPU includes savings and an increase of up to 5.7%. There is
no demonstrated CPU improvement on this workload.

This passes the [registered file test](../superpowers/specs/2026-12-31-http3-cpu-placement.md).
The file CPU upper bound was below 1, the metadata CPU upper bound
was below 1.10, both throughput lower bounds were above 0.95, and
all latency upper bounds were below 1.10. Both choices of CPU for
Go saved file CPU. The test supports keeping the split assignment
as a candidate for Linux file workloads. Do not apply its percentage
to the historical 2.69× ratio from a different series.

**Keep Go off.** In four new blocks the shared stack cost **2.74×**
nginx H2 CPU per file and the split stack cost **2.49×**. The
[earlier 2.69×](http3-delivery-link-scheduling.md) came from a separate run.
Against nginx, split Go delivered 43.3% more files per second and
completion p95 was 35.9% lower. Against Caddy H3 it used 7.1% less CPU,
with 2.7% lower throughput and 5.1% higher completion p95. These four
blocks do not qualify the measured stack for production.

## What actually changed

The [registered placement test](../superpowers/specs/2026-12-31-http3-cpu-placement.md)
used **the same executable** with Go limited to one logical
processor in both arms. The Linux ARM64 guest always had two CPUs for the
servers and two separate CPUs for the driver. Shared lets both
server processes run on either server CPU. Split restricts each
process to its own CPU, switching their assignments for half of
the pairs. Each arm checks all visible thread masks before the
change and at the start and end of measurement. Those snapshots
do not count migrations or prove which scheduler activity changed.

The experiment used four warm clients on the same delayed link as
the [compiler study](http3-delivery-edge-cpu.md). The configured
delay was 25 ms each way and loss was 0.5% each way. Both arms
kept TLS 1.3, X25519MLKEM768, AES-128-GCM, H3, hybrid-required
private mTLS, the one-attempt lease policy and the same bounded
file reader. The client checked length, digest and EOF on 1 MiB
files and 39-byte metadata. All sixteen combinations of network
seed, workload order, assignment and arm order occurred once.
The guest, two repeated seeds and warm workload limit transfer to
other hosts. No p99 is estimated from 200 successes per cell.

The [measurement plan](../../benchmarks/results/http3-static-delivery/linux-cpu-placement/plan.json.gz)
pins revision `85984acc4b745d65d8baaecf52aed27ce36e3209`, client, Go 1.27.5,
quic-go 0.67.0, engine archives, images, profile and shaper.
The [measurements](../../benchmarks/results/http3-static-delivery/linux-cpu-placement/) were collected
separately from the earlier compiler study. No PGO training,
profiling or UDP counter code ran in the timing comparison.

## Results for sixteen matched pairs

Each stack served 200 timed requests per workload per block.
Absolute figures are medians over the sixteen blocks. Rate is verified
responses per second. CPU and latency are ms per verified response.
Stack CPU combines both processes before taking the median.
The paired results below compare within each block first. Dividing
the medians in the absolute tables can yield different results.

| Placement | Body | Rate | Stack CPU | Edge CPU | Engine CPU | First p50 | First p95 | End p50 | End p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared | File | 3.261 | 29.703 | 23.037 | 6.591 | 53.680 | 59.861 | 1133.687 | 1664.655 |
| Shared | Metadata | 64.925 | 1.156 | 0.374 | 0.780 | 58.330 | 66.553 | 58.331 | 66.554 |
| Split | File | 3.230 | 27.661 | 21.853 | 5.734 | 53.476 | 59.231 | 1150.436 | 1657.830 |
| Split | Metadata | 64.371 | 1.182 | 0.379 | 0.793 | 58.964 | 66.768 | 58.965 | 66.769 |

Each interval below uses 10,000 whole-pair bootstrap draws, seed
20261222. Estimates are pointwise 95% intervals around the median
of paired ratios. Higher rate is better. Lower CPU and latencies are
better. The wins column counts pairs with lower stack CPU.

| Candidate / control | Body | Rate | Stack CPU | Edge CPU | Engine CPU | CPU wins |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Split / Shared | File | 0.999 [0.956, 1.019] | 0.914 [0.909, 0.939] | 0.930 [0.922, 0.959] | 0.867 [0.861, 0.875] | 16/16 |
| Split / Shared | Metadata | 0.996 [0.985, 1.026] | 1.034 [0.934, 1.057] | 0.998 [0.897, 1.121] | 1.030 [0.954, 1.066] | 6/16 |

| Candidate / control | Body | First p50 | First p95 | End p50 | End p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| Split / Shared | File | 0.996 [0.996, 0.997] | 0.991 [0.957, 1.014] | 1.018 [0.993, 1.036] | 0.995 [0.984, 1.026] |
| Split / Shared | Metadata | 1.008 [0.994, 1.022] | 1.003 [0.987, 1.015] | 1.008 [0.994, 1.022] | 1.003 [0.987, 1.015] |

The seed groups repeat workloads on one guest. These are descriptive
ratios. They do not describe a population of devices.

| Body | Rate 20261222 | Rate 20261224 | CPU 20261222 | CPU 20261224 | CPU edge first | CPU edge second |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| File | 1.003 | 0.993 | 0.922 | 0.913 | 0.913 | 0.924 |
| Metadata | 1.009 | 0.994 | 0.992 | 1.044 | 1.001 | 1.044 |

## Resource and link checks

The two preflight pairs passed 256 requests and 32 additional
warm-ups. The longest preflight driver took 12.47 s against a 32 s cap.
All **12,800 timed requests and 256 primes** completed. The 32
timed arms took 2,189 s combined with 0 CPU throttles. Each restored
the link and removed the containers. No counted server errors or
retained worker, socket or lease counts remained.

The configured 0.5% each way produced these ranges including
primes. Worker completions include primes. Per-arm peak was at
most 4 of eight workers. File edge times here come from separate
100 Hz process counters and can differ from the finer CPU clocks.

| Placement | Client to edge % | Edge to client % | File workers finished | File edge user ms | File edge system ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared | 0.5010–0.5391 | 0.1945–0.2292 | 3,264 | 13.125 | 9.975 |
| Split | 0.4992–0.5405 | 0.2089–0.2292 | 3,264 | 12.525 | 9.275 |

One metadata response in the split arm took the normal fresh
private connection path after a late end signal. It stayed in
the measurements. No extra request attempt was made.

## Independent checks with nginx and Caddy

The [separate proxy diagnostic](../superpowers/specs/2026-12-31-http3-placement-controls.md)
used revision `8bc677b55ce19bf37bd01b9eeedcd6eebd1fafbd` and fresh processes.
The two preflight blocks passed 512 requests and 64 warm-ups.
The [four complete blocks](../../benchmarks/results/http3-static-delivery/linux-placement-controls/)
passed 6,400 timed requests and 128 primes across 16 arms in
1,229 s. No CPU throttling was recorded. The cleanup and link checks
passed in every arm. The earlier run remains stopped at its
[nginx 502](http3-delivery-edge-cpu.md#why-the-original-comparison-stopped).

Each stack occupied each position once. Both proxies used
reference Uvicorn and a local plaintext upstream. Both Go arms
kept the private hybrid mTLS hop. This is a comparison of whole
stacks. Each seed placed the two Go arms in the same relative
order both times, so their order and seed effects cannot be
separated here. Four pairs support descriptive comparisons only. The
[summary](../../benchmarks/results/http3-static-delivery/linux-placement-controls/summary.json.gz)
retains all paired ratios and intervals. No results are pooled.

| Candidate / control | Body | Rate | CPU | First p50 | First p95 | End p50 | End p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared / nginx H2 | File | +48.0% | +173.7% | −8.2% | −44.3% | −32.2% | −35.3% |
| Shared / nginx H2 | Metadata | +13.2% | +35.7% | −2.7% | −0.6% | −2.7% | −0.9% |
| Split / nginx H2 | File | +43.3% | +148.7% | −8.5% | −44.5% | −32.5% | −35.9% |
| Split / nginx H2 | Metadata | +10.6% | +22.9% | 0.0% | +1.5% | 0.0% | +0.6% |
| Shared / Caddy H3 | File | −3.0% | +1.8% | −0.1% | +3.9% | +3.6% | +5.4% |
| Shared / Caddy H3 | Metadata | −1.7% | +8.0% | −1.9% | −0.9% | −1.9% | −0.9% |
| Split / Caddy H3 | File | −2.7% | −7.1% | −0.4% | +3.8% | +3.7% | +5.1% |
| Split / Caddy H3 | Metadata | −6.1% | −3.5% | +1.1% | +1.2% | +1.1% | +1.2% |
| Split / Shared | File | −0.9% | −8.5% | −0.2% | −0.7% | −1.4% | +0.4% |
| Split / Shared | Metadata | −2.5% | −10.7% | +2.4% | +1.5% | +2.4% | +1.5% |

The four split/shared comparisons saved 8.5% file CPU with a
0.9% lower rate and a 0.4% higher completion p95. The throughput
interval extends to a 6.6% loss. This small comparison confirms
the direction of the file CPU result, but cannot independently
rule out a speed regression. Metadata CPU fell 10.7% in this
series, unlike the 3.4% increase in the larger study. A general
metadata gain remains unproven.

Absolute file medians are in responses/s and ms per response. The loss ranges
include both workloads and primes. C is client and E is edge.

| Stack | Rate | Stack CPU | Edge CPU | Engine CPU | First p95 | End p95 | C to E % | E to C % |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared | 3.17 | 28.23 | 21.99 | 6.35 | 60.55 | 1669.45 | 0.5009–0.5398 | 0.2101–0.2292 |
| Split | 3.14 | 25.69 | 20.08 | 5.60 | 59.48 | 1676.25 | 0.5011–0.5385 | 0.2101–0.2292 |
| nginx H2 | 2.14 | 10.25 | 3.63 | 6.63 | 108.89 | 2596.20 | 0.4711–0.5287 | 0.2421–0.2858 |
| Caddy H3 | 3.32 | 27.57 | 21.72 | 5.92 | 58.83 | 1602.34 | 0.4993–0.5398 | 0.2024–0.2291 |

Run this additional comparison separately on its measurement
revision. The same cleanup and stop rules apply.

```sh
python -B scripts/run_http3_delivery_placement.py --controls \
  --output "$LAB/placement-controls" --stop-epoch "$STOP_EPOCH"
```

## How much CPU remains

With the Go edge and Python engine on separate CPUs, the median
paired gap to nginx plus Uvicorn was **15.33 ms of CPU per verified file**. The
Go edge cost 16.41 ms more than nginx, while the Python side used
1.08 ms less than the reference engine. These are separate medians
of within-block differences and need not add up exactly.

In all four file blocks the Go edge alone exceeded the
[1.10× CPU budget](acceptance-gates.md).
With the measured engine unchanged, reaching that budget
would take a further **71.2%** median reduction in
edge CPU. Across both processes the required reduction is 55.8%.
For each block, subtract 1.10 times reference stack CPU from
candidate stack CPU. Divide that gap by candidate edge CPU or
by candidate stack CPU and take the median of the four fractions.
These numbers estimate the remaining work.

Prioritize [UDP I/O and scheduling](http3-delivery-edge-cpu.md#what-the-profiles-say)
for follow-up measurement. The result rules out an engine-only
solution to the file cost gap. It does not isolate the cost of
QUIC from the different proxy and private-hop implementations.

## Production decision

The experiment changed CPU affinity only in the disposable Linux
guest. It added no deployment setting. The server checks [the ingress configuration](../../app_engine/http3_lab_settings.py)
before opening listeners. The [regression test](../../tests/test_http3_combined_lab.py)
exercises the exact lab flags used for these measurements.

* The file worker is available with standalone hybrid-required TLS
  and the static lab. The separate public MCP gateway configuration
  is accepted with the static lab off.
* Combining the worker with that gateway is rejected. Omitting
  the gateway while keeping public ingress is also rejected.
  A non-loopback bind is refused. A direct public swap would need
  a separately designed and tested configuration that preserves
  both identity boundaries.
* The [readiness record](native-readiness.md) covers a different
  package. These runs do not supply the missing managed, sustained,
  platform, security or rollback evidence for a new one. In particular,
  no build here demonstrates the required CPU efficiency against the
  incumbent with every production role enabled.

The Linux result does not establish a benefit on macOS. The
[earlier Mac trial](http3-mac-delivery-controls.md) limited Go
parallelism, a different change. At four clients its warm file H3
rate was 47.9% lower and CPU per success 176.3% higher than nginx
H2 on loopback. That study cannot predict performance on a delayed
WAN link. The current Linux guest also cannot stand in for a native
Windows host or an x86-64 Linux deployment.

Keep conventional service and the dedicated MCP gateway unchanged.
For a standalone Mac, compare its installed Uvicorn service and
an isolated candidate locally before testing the delayed link.
Keep conventional clients in the comparison. Exercise mixed
uploads, streams, authenticated tools, cancellation and rollback
on the same release candidate. An embedded engine would require a
separate integration decision. No host changes accompany this report.

## Verify and repeat

Reconstruct the results and verify the saved compressed-file pins
on the results branch. Use the individual measurement revisions for
fresh collection, with their pinned offline images, toolchain,
an absolute private output path and a future stop epoch. The runner
checks the budget before every arm.

```sh
python -B -m pytest -q tests/test_http3_delivery_placement*.py tests/test_http3_combined_lab.py
python -B scripts/run_http3_delivery_placement.py \
  --output "$LAB/placement" --stop-epoch "$STOP_EPOCH"
```

The guest processes exit after each arm. Omitting the measurement
command leaves scheduling unchanged. No deployment, host affinity or
production rollback is required for this experiment.
