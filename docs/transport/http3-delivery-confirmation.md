# Delivery gains and release limits

**Keep Go off.** The two delivery changes and the file reader raised
warm large-response throughput over nginx on the Mac. Linux H3
showed no conclusive throughput gain over nginx H2 or Caddy H3 for
these responses. CPU and tail regressions remain. For new H3 metadata
connections even the engine alone exceeded the entire incumbent CPU
budget. Keep the experimental settings confined to the private lab.

Together these three runs verified **819,200 timed requests** and
**2,880 primes**. They separately verified 2,304 probe requests and 144
probe primes. No requests were dropped. Workload coverage is limited
to anonymous metadata and large static files. These results give no
performance verdict on managed sessions, mixed uploads and streams,
MCP, remote desktop, mobile networks, Atrium or sustained memory.

Later [repeated startup and TLS checks](http3-lab-port-selection.md)
identified two loopback port assignment problems. Their startup and
test corrections are separate from the measured build. A subsequent
[CPU profile](http3-delivery-cost.md) investigated the remaining cost
of flushing, private handshakes and Go scheduling.

The [original release decision](native-readiness.md) stands. The
[security and performance gates](acceptance-gates.md) and primary
managed profile are unchanged. The owner requires less than 1% loss
per direction. The original 1% profile remains outside that allowance.
The earlier [0.5% comparison](http3-mixed-reference.md) still favors
Caddy over Go for short managed p95. No new activation is authorized.

To roll back the file reader leave `APP_ENGINE_HTTP3_STATIC_WORKER`
unset. Omit the three experimental build tags and remove the static
lab opt-in to restore the ordinary edge. Keep conventional Uvicorn
as the normal service. No deployment is part of this comparison.

## What was measured

The [registered comparison](../superpowers/specs/2026-12-31-http3-delivery-confirmation.md)
uses clean source `0079c1d3362c285986a0f8975f7c60724615f6d8`, Go 1.27.5
and quic-go 0.67.0. The code now checks a monotonic deadline measured
from before the HTTP/3 first read and joins pending file workers before
event loop shutdown. A decision delayed by two milliseconds or more
must take the ordinary fresh path. That includes time waiting to run.
A late, clean, empty end of stream (FIN) counts only after a verified
fresh response. Such exchanges remain in every latency and CPU result.

The test compares these separate settings.

| Label | Configuration |
| --- | --- |
| nginx | Incumbent nginx and reference Uvicorn, H2 in the Linux comparisons |
| caddy | Caddy HTTP/3 and reference Uvicorn |
| stock | Corrected Go without experimental delivery features |
| both | Go with static batching and private static leases |
| identity | Both features plus reuse for verified empty HTTP/3 reads of engine identity |
| worker | Exact identity binary with a bounded, demand-driven file reader enabled in Python |

All measurements use IPv4 loopback with no added delay or loss. Clients
verify the protocol, TLS policy and complete response. The native path
also requires private mutual TLS. The reference edges connect locally
to Uvicorn without that second TLS hop. This compares the delivered
stacks, including their different protection costs. No app data,
credential or authorization decision is cached. A lease permits one
private attempt per request on its originating frontend connection.

Each series starts with instrumented warm and fresh checks with 32
requests per case. Timing binaries omit the transfer meters. Each of
20 balanced blocks has four arms, four independent clients and 1,024
timed requests per arm and case. Warm cases add four untimed primes.
The Linux guest dedicates two CPUs to the client and two to both
serving processes. The Mac uses its original Darwin process counters
and original client. No timed series overlaps another.

Ratios divide the candidate by the control in the same block. Brackets
show the pointwise 95% bootstrap interval for the median of paired
ratios with 10,000 block resamples and seed 20261222. A gain requires
the whole interval above one for throughput or below one for CPU and
latency. These intervals do not give a simultaneous guarantee over
all workloads. Absolute columns are independent block medians, so their
quotients can differ from paired effects. Serving CPU includes the
engine and edge and excludes the client. CPU per success, time to the
first body byte and completion latency are in milliseconds. No p99.9
is estimated at this sample count.

## Linux HTTP/3 metadata

The [probe](../../benchmarks/results/http3-static-delivery/identity-strict-probe/) verified 256 responses and
16 primes. In 36 warm exchanges the original combined arm opened 36
private connections. The identity arm opened four and reused them 32
times. In the fresh check neither arm reused a private connection.
All four server configurations delivered their expected responses.

The [timed run](../../benchmarks/results/http3-static-delivery/identity-strict-timing/) verified 163,840 requests
and 320 primes. The identity path counted 81 new private leases, 20,478
reuses and one late fallback in the warm case. Fresh frontends had
20,467 new private leases, 13 late fallbacks and zero reuse. There
were no throttling events. The [evidence test](../../tests/test_http3_strict_identity_evidence.py)
checks the hashes and reconstructs the [results](../../benchmarks/results/http3-static-delivery/identity-strict-timing/summary.json.gz).

On warm engine identity reads the correction preserved the gain over
the preceding Go path. Throughput rose to 3.58 times its prior value
and CPU per request fell 74%. Compared with Caddy H3, CPU fell 6.0%
and completion p99 fell 26.7%. Its throughput interval still includes
parity. Compared with nginx H2, throughput fell 8.9%, CPU rose 40.8%
and p99 rose 42.2%. The fresh case showed no clear change from the
preceding Go build and lost on all four metrics to both controls.
This improvement depends on keeping connections open.

| Pair | Mode | Throughput | CPU per success | First body p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| identity/both | warm | 3.575 [3.495, 3.668] | 0.261 [0.257, 0.266] | 0.310 [0.250, 0.354] | 0.310 [0.250, 0.354] |
| identity/both | fresh | 1.011 [0.973, 1.053] | 0.989 [0.971, 1.014] | 0.994 [0.926, 1.072] | 0.994 [0.926, 1.072] |
| identity/caddy | warm | 1.027 [0.982, 1.052] | 0.940 [0.922, 0.951] | 0.733 [0.603, 0.937] | 0.733 [0.603, 0.937] |
| identity/caddy | fresh | 0.606 [0.598, 0.612] | 2.039 [2.022, 2.070] | 1.341 [1.242, 1.473] | 1.341 [1.242, 1.473] |
| identity/nginx | warm | 0.911 [0.869, 0.919] | 1.408 [1.379, 1.423] | 1.424 [1.229, 1.759] | 1.422 [1.224, 1.754] |
| identity/nginx | fresh | 0.259 [0.242, 0.266] | 3.567 [3.498, 3.703] | 4.219 [3.248, 4.616] | 4.197 [3.194, 4.549] |

| Arm | Mode | Requests/s | Engine CPU | Edge CPU | Total CPU | p50 | p95 | p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | warm | 4822 | 0.206 | 0.048 | 0.255 | 0.802 | 1.044 | 1.213 |
| nginx | fresh | 2556 | 0.269 | 0.287 | 0.557 | 1.413 | 2.202 | 3.164 |
| caddy | warm | 4244 | 0.214 | 0.168 | 0.382 | 0.840 | 1.421 | 2.455 |
| caddy | fresh | 1079 | 0.297 | 0.675 | 0.969 | 3.051 | 7.172 | 10.185 |
| both | warm | 1205 | 0.751 | 0.617 | 1.368 | 3.120 | 4.660 | 6.185 |
| both | fresh | 644 | 0.920 | 1.082 | 2.001 | 5.696 | 10.014 | 13.760 |
| identity | warm | 4281 | 0.219 | 0.137 | 0.357 | 0.853 | 1.277 | 1.873 |
| identity | fresh | 653 | 0.910 | 1.077 | 1.994 | 5.647 | 9.820 | 13.327 |

## Linux HTTP/3 large responses

The [probe](../../benchmarks/results/http3-static-delivery/worker-confirm-probe/) verified 512 responses and
32 primes. For each Go arm the 72 warm transfers needed eight private
handshakes. All 64 fresh transfers in each arm used new connections.
The worker handled all 136 eligible transfers in its arm. On 72 MiB
the proxy recorded 4,608 positive body reads, 2,376 writes and 2,448
flush calls. This is 33 writes and 34 flushes per MiB including the
header flush. These are proxy calls. Packet counts can differ.

All [163,840 timed requests and 640 primes](../../benchmarks/results/http3-static-delivery/worker-confirm-timing/)
verified. No CPU throttling was reported. Both Go arms saw 41,120
responses each. Without the worker there were 173 new private leases,
40,934 reuses and 13 late fallbacks. With the worker the counts were
175, 40,930 and 15. The 41,105 worker admissions all completed. Peak
usage was five of eight workers. There were no failed workers, retained
workers or capacity fallbacks. The late FIN path stayed on the ordinary
reader and is included in the timings. The
[replay test](../../tests/test_http3_worker_confirm_evidence.py) verifies
the [receipts and summary](../../benchmarks/results/http3-static-delivery/worker-confirm-timing/summary.json.gz).

Using the worker raised warm throughput 9.5% on JSON and 8.9% on
files compared with identical Go and the normal reader. CPU fell
10.7% and 10.0%. First body p99 improved on both. Completion p99
was inconclusive on both. Against Caddy H3, throughput and CPU were
inconclusive. JSON first body p99 improved 9.1% and file completion
p99 worsened 4.3%. Against nginx H2, throughput was inconclusive,
CPU increased 12.2% and 10.7% and completion p99 increased 11.7%
and 14.4%. File first body p99 improved 9.5%. These results support
continued testing of the reader. They leave a release gap.

| Pair | Workload | Throughput | CPU per success | First body p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| worker/identity | JSON | 1.095 [1.076, 1.129] | 0.893 [0.879, 0.908] | 0.846 [0.785, 0.994] | 0.958 [0.889, 1.020] |
| worker/identity | File | 1.089 [1.077, 1.120] | 0.900 [0.875, 0.915] | 0.899 [0.844, 0.985] | 0.970 [0.937, 1.010] |
| worker/caddy | JSON | 0.985 [0.964, 1.003] | 1.012 [0.995, 1.030] | 0.909 [0.796, 0.953] | 1.005 [0.940, 1.063] |
| worker/caddy | File | 0.986 [0.961, 1.017] | 1.009 [0.987, 1.028] | 0.842 [0.785, 1.004] | 1.043 [1.010, 1.092] |
| worker/nginx | JSON | 0.997 [0.986, 1.022] | 1.122 [1.099, 1.137] | 0.978 [0.846, 1.040] | 1.117 [1.065, 1.155] |
| worker/nginx | File | 1.022 [0.998, 1.034] | 1.107 [1.068, 1.134] | 0.905 [0.804, 0.977] | 1.144 [1.070, 1.214] |
| identity/caddy | JSON | 0.894 [0.876, 0.923] | 1.135 [1.103, 1.146] | 1.051 [0.962, 1.083] | 1.088 [0.997, 1.111] |
| identity/caddy | File | 0.896 [0.870, 0.908] | 1.133 [1.117, 1.161] | 0.962 [0.900, 1.046] | 1.106 [1.055, 1.139] |
| identity/nginx | JSON | 0.909 [0.896, 0.939] | 1.242 [1.210, 1.266] | 1.100 [0.982, 1.145] | 1.172 [1.130, 1.238] |
| identity/nginx | File | 0.927 [0.885, 0.949] | 1.238 [1.216, 1.260] | 1.008 [0.868, 1.125] | 1.197 [1.121, 1.246] |

| Arm | Workload | Requests/s | Engine CPU | Edge CPU | Total CPU | First body p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | JSON | 393 | 2.308 | 1.425 | 3.729 | 8.456 | 20.265 |
| nginx | File | 387 | 2.370 | 1.446 | 3.814 | 9.411 | 20.421 |
| caddy | JSON | 399 | 2.155 | 1.973 | 4.128 | 9.029 | 22.329 |
| caddy | File | 402 | 2.161 | 1.956 | 4.101 | 8.964 | 22.172 |
| identity | JSON | 358 | 2.649 | 2.028 | 4.680 | 8.832 | 24.072 |
| identity | File | 356 | 2.643 | 2.022 | 4.670 | 8.769 | 24.347 |
| worker | JSON | 394 | 2.170 | 2.000 | 4.160 | 7.979 | 22.532 |
| worker | File | 395 | 2.167 | 1.979 | 4.139 | 7.945 | 23.528 |

## Mac HTTP/1.1 and HTTP/2

The [conventional study](../../benchmarks/results/http3-static-delivery/worker-mac-confirm/) used no UDP
service or HTTP/3 advertisement. The probes verified 1,536 responses
and 96 primes. The warm worker arm served 144 large exchanges with 16
private connections and 128 reuses. The fresh check used 128 connections
for 128 such exchanges. Across all six warm cases, including engine
metadata, the stock Go proxy used 148 private handshakes, 9,288 body
writes and 9,504 flush calls. The worker arm used 20 handshakes, 4,824
writes and 5,039 flush calls. Each handled 216 requests with 216
verified hybrid private responses and 216 private request writes.

The timed series verified 491,520 requests and 1,920 primes without
misses, refusals or retained private sockets. Each Go arm with leases
used 320 new ones and 81,920 reuses for large transfers. There were
zero H3 identity enrollments. All 82,240 worker admissions completed
with peak occupancy five of eight. See the
[summary](../../benchmarks/results/http3-static-delivery/worker-mac-confirm/summary.json.gz)
and [independent replay](../../tests/test_http3_worker_mac_evidence.py).
Mac process counters cover the server and edge. This host did not
have the Linux guest's CPU partitioning.

- Against stock Go, throughput rose 54–58% on large responses and CPU
  fell 32–33%. Both p99 measures improved. The worker on its own raised
  throughput 27–33% and reduced CPU 11–17% relative to the identical
  binary using the normal reader.
- Against nginx, throughput rose 8–20% for large responses. H2 file
  completion p99 improved 10.7%. The other three intervals for large
  completion p99 include parity. CPU increased 5.6–9.4% on large H1
  responses and 43–44% on large H2 responses. For H2 files alone the Go
  edge used 2.929 ms per success versus 1.080 ms at nginx. The engine
  used 2.769 ms versus 2.957 ms.
- H1 metadata throughput was uncertain against nginx. H2 metadata
  throughput fell 3.6% versus both stock Go and nginx. Metadata cost
  45–66% more CPU than nginx. These calls never entered the file worker
  or H3-specific identity reuse. Differences in this control cannot
  establish a worker benefit.

Applying the original numerical margins as a diagnostic, **only H1 file**
cleared all three bounds against nginx. Both metadata cases missed the
throughput lower bound of 0.95. Every case except H1 file missed the
CPU upper bound of 1.10. H2 large JSON also missed the 1.10 completion
p99 upper bound. An interval that crosses a margin leaves that margin
unproven. These six warm cases cover only four clients and one flag
setting. They cannot change P01 or P03.

| Pair | Workload | Throughput | CPU per success | First body p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| worker/stock | H1 file | 1.571 [1.513, 1.661] | 0.674 [0.629, 0.682] | 0.405 [0.336, 0.741] | 0.769 [0.690, 0.829] |
| worker/stock | H1 JSON | 1.583 [1.489, 1.637] | 0.668 [0.642, 0.703] | 0.426 [0.336, 0.617] | 0.762 [0.680, 0.857] |
| worker/stock | H1 metadata | 1.019 [0.969, 1.038] | 0.995 [0.975, 1.051] | 0.939 [0.886, 1.010] | 0.939 [0.886, 1.010] |
| worker/stock | H2 file | 1.563 [1.474, 1.605] | 0.678 [0.661, 0.702] | 0.542 [0.389, 0.641] | 0.764 [0.662, 0.826] |
| worker/stock | H2 JSON | 1.541 [1.418, 1.641] | 0.673 [0.651, 0.705] | 0.352 [0.305, 0.547] | 0.809 [0.740, 0.840] |
| worker/stock | H2 metadata | 0.964 [0.948, 0.989] | 1.032 [0.976, 1.089] | 1.033 [0.980, 1.152] | 1.030 [0.975, 1.154] |
| worker/identity | H1 file | 1.329 [1.250, 1.430] | 0.841 [0.793, 0.871] | 0.835 [0.759, 0.934] | 0.849 [0.765, 1.020] |
| worker/identity | H1 JSON | 1.334 [1.278, 1.401] | 0.830 [0.802, 0.867] | 0.852 [0.812, 1.246] | 0.854 [0.712, 0.925] |
| worker/identity | H1 metadata | 1.026 [1.001, 1.061] | 0.996 [0.960, 1.028] | 0.945 [0.890, 1.042] | 0.945 [0.890, 1.042] |
| worker/identity | H2 file | 1.301 [1.196, 1.342] | 0.879 [0.853, 0.921] | 0.912 [0.828, 1.073] | 0.821 [0.788, 0.896] |
| worker/identity | H2 JSON | 1.273 [1.204, 1.330] | 0.893 [0.874, 0.929] | 0.937 [0.773, 1.041] | 0.878 [0.779, 0.947] |
| worker/identity | H2 metadata | 1.007 [0.965, 1.052] | 1.031 [0.958, 1.072] | 0.996 [0.894, 1.102] | 0.992 [0.887, 1.099] |
| worker/nginx | H1 file | 1.202 [1.130, 1.234] | 1.056 [1.029, 1.099] | 0.795 [0.655, 1.040] | 0.971 [0.827, 1.045] |
| worker/nginx | H1 JSON | 1.142 [1.097, 1.220] | 1.094 [1.042, 1.143] | 0.993 [0.800, 1.104] | 0.873 [0.778, 1.003] |
| worker/nginx | H1 metadata | 0.977 [0.932, 1.003] | 1.451 [1.437, 1.464] | 1.011 [0.881, 1.038] | 1.011 [0.881, 1.038] |
| worker/nginx | H2 file | 1.109 [1.060, 1.163] | 1.431 [1.372, 1.475] | 0.771 [0.620, 1.014] | 0.893 [0.859, 0.924] |
| worker/nginx | H2 JSON | 1.080 [1.009, 1.119] | 1.435 [1.404, 1.490] | 0.863 [0.759, 0.903] | 1.034 [0.917, 1.109] |
| worker/nginx | H2 metadata | 0.964 [0.927, 0.982] | 1.656 [1.586, 1.748] | 0.988 [0.721, 1.090] | 0.986 [0.721, 1.082] |

| Arm | Workload | Requests/s | Engine CPU | Edge CPU | Total CPU | First body p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | H1 file | 403 | 2.807 | 0.806 | 3.612 | 6.503 | 22.766 |
| nginx | H1 JSON | 418 | 2.684 | 0.787 | 3.474 | 5.839 | 22.853 |
| nginx | H1 metadata | 5081 | 0.193 | 0.051 | 0.244 | 1.187 | 1.187 |
| nginx | H2 file | 372 | 2.957 | 1.080 | 4.043 | 7.370 | 23.658 |
| nginx | H2 JSON | 409 | 2.797 | 1.049 | 3.840 | 6.713 | 22.790 |
| nginx | H2 metadata | 5080 | 0.187 | 0.046 | 0.235 | 1.332 | 1.349 |
| stock | H1 file | 299 | 3.668 | 2.181 | 5.858 | 13.997 | 26.505 |
| stock | H1 JSON | 304 | 3.596 | 2.153 | 5.738 | 14.730 | 25.860 |
| stock | H1 metadata | 4963 | 0.197 | 0.149 | 0.346 | 1.225 | 1.225 |
| stock | H2 file | 278 | 3.907 | 4.440 | 8.326 | 12.544 | 27.732 |
| stock | H2 JSON | 285 | 3.879 | 4.477 | 8.355 | 16.229 | 27.548 |
| stock | H2 metadata | 4973 | 0.199 | 0.185 | 0.385 | 1.202 | 1.210 |
| identity | H1 file | 349 | 3.148 | 1.457 | 4.605 | 6.544 | 24.008 |
| identity | H1 JSON | 360 | 3.102 | 1.454 | 4.550 | 5.987 | 24.367 |
| identity | H1 metadata | 4833 | 0.203 | 0.151 | 0.354 | 1.223 | 1.223 |
| identity | H2 file | 337 | 3.288 | 3.045 | 6.346 | 6.087 | 24.979 |
| identity | H2 JSON | 337 | 3.309 | 3.019 | 6.328 | 6.014 | 25.136 |
| identity | H2 metadata | 4832 | 0.200 | 0.181 | 0.381 | 1.200 | 1.205 |
| worker | H1 file | 479 | 2.445 | 1.337 | 3.778 | 5.470 | 21.063 |
| worker | H1 JSON | 476 | 2.471 | 1.349 | 3.828 | 5.253 | 20.852 |
| worker | H1 metadata | 4921 | 0.201 | 0.152 | 0.354 | 1.178 | 1.178 |
| worker | H2 file | 428 | 2.769 | 2.929 | 5.693 | 5.433 | 20.894 |
| worker | H2 JSON | 428 | 2.761 | 2.952 | 5.724 | 5.203 | 22.460 |
| worker | H2 metadata | 4807 | 0.199 | 0.188 | 0.390 | 1.260 | 1.261 |

## Which process needs work

For each paired block hold the measured Python CPU fixed. Divide
the gap between total candidate CPU and the target by the candidate
edge CPU. This gives the fraction of Go CPU that would have to
disappear to meet that target on that block. A value above 100%
means the measured engine alone exceeded the target. Negative
values indicate headroom. Use these medians to choose experiments.
Changes at one layer can affect CPU at the other. Actual P03 uses
the upper confidence bound.

| Candidate and control | Workload | Engine share of control total | Edge cut to reach 1.10 | Edge cut to reach 1.00 |
| --- | --- | ---: | ---: | ---: |
| Linux H3 vs nginx | Fresh metadata | 162.7% | 127.3% | 132.4% |
| Linux H3 vs nginx | Warm metadata | 86.0% | 56.2% | 74.5% |
| Linux H3 vs nginx | Warm file | 58.0% | 1.3% | 20.3% |
| Linux H3 vs nginx | Warm JSON | 58.6% | 4.1% | 22.8% |
| Linux H3 vs Caddy | Warm file | 52.8% | −18.8% | 2.0% |
| Linux H3 vs Caddy | Warm JSON | 52.7% | −18.1% | 2.5% |
| Mac H1 vs nginx | Warm file | 68.6% | −12.0% | 15.1% |
| Mac H1 vs nginx | Warm JSON | 70.6% | −1.5% | 24.3% |
| Mac H1 vs nginx | Warm metadata | 83.2% | 56.2% | 71.8% |
| Mac H2 vs nginx | Warm file | 69.9% | 45.4% | 59.1% |
| Mac H2 vs nginx | Warm JSON | 70.2% | 45.1% | 58.8% |
| Mac H2 vs nginx | Warm metadata | 83.9% | 68.4% | 80.4% |

The fresh identity engine exceeded the entire nginx stack by more than
10% on every Linux block. Further edge-only CPU reductions cannot close
this gap with constant engine cost. Mac H2 needs a large reduction even
for an equal median. Check actual edge work before spending effort on
additional batching. Keep private authentication and frontend binding
intact.

The following calculation reads the saved time series from the
repository root. It prints the median ratio of candidate engine CPU
to total control CPU, blocks above 1.10 for that ratio and the median
edge cost reductions for 1.10 and 1.00 times total control CPU.

```sh
base=benchmarks/results/http3-static-delivery
python - "$base/identity-strict-timing" "$base/worker-confirm-timing" "$base/worker-mac-confirm" <<'PY'
import gzip
import json
import sys
from statistics import median
from pathlib import Path

for folder, candidate in zip(sys.argv[1:], ("identity", "worker", "worker"), strict=True):
    with gzip.open(Path(folder) / "summary.json.gz") as f:
        summary = json.load(f)
    assert summary["complete"] and summary["successes"] == summary["expected"]
    blocks = summary["blocks"]
    assert len(blocks) == 20
    for control in ("nginx", "caddy"):
        pair = candidate + "/" + control
        for key in sorted(summary["comparisons"].get(pair, {})):
            rows = [(b["arms"][candidate][key], b["arms"][control][key]["cpu"]) for b in blocks]
            engine = [a["engine_cpu"] / c for a, c in rows]
            def needed(ratio):
                return 100 * median((a["cpu"] - ratio * c) / a["edge_cpu"] for a, c in rows)
            print(Path(folder).name, pair, key, round(median(engine), 3),
                  sum(x > 1.10 for x in engine), round(needed(1.10), 1), round(needed(1), 1))
PY
```

## Reproduction

Use the clean measurement revision with the original
[Mac environment and control client](http3-reference-cells.md)
and [local Linux images](http3-delivery-linux.md). `py` is the pinned
Python executable, `client` is the pinned d59a574 client and `LAB` is
an absolute private scratch directory outside the source. All run
directories must be new. Run sequentially. The Linux timing runner
requires the canonical digest of the successful probe block.

```sh
set -eu
for design in identity confirm
do
    p="$LAB/$design-probe"
    d="$LAB/$design-timing"
    "$py" -B scripts/run_http3_delivery_guest.py --design "$design" --output "$p"
    pin=$("$py" -B - "$p" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "scripts")
import http3_delivery_replay as check
p = Path(sys.argv[1])
plan = check.ref.load(p / "plan.json.gz")
probe = check.ref.load(p / "block-01.json.gz")
check.check_plan(plan)
result = check.observation(probe, plan["schedule"][0], plan)
assert not result["errors"]
print(check.ref.digest(probe))
PY
)
    "$py" -B scripts/run_http3_delivery_guest.py --design "$design" \
        --probe "$p" --probe-sha256 "$pin" --output "$d"
    "$py" -B scripts/http3_delivery_replay.py "$d" "$p"
done
"$py" -B scripts/run_http3_worker_confirmation.py --client "$client" --output "$LAB/mac"
```

For offline verification use the branch containing the result files.
The tests recompute the response statistics and the paired summaries.

```sh
"$py" -B -m pytest -q tests/test_http3_strict_identity_evidence.py \
    tests/test_http3_worker_confirm_evidence.py \
    tests/test_http3_worker_mac_evidence.py
```
