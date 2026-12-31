# Go edge scheduling on a 16-core Mac

**Keep automatic scheduling and the default service unchanged.** A
limit of two is worth confirming for warm H3 transfers on this host.
The same setting raised H2 large JSON completion p95. No limit met
all the prespecified conditions for a general change.

## What improved and what got worse

- Limiting Go execution to two simultaneous threads raised throughput
  **12.8% for H3 files and 11.9% for H3 JSON** relative to the
  automatic Go control. CPU for the edge and engine together fell
  41.4% and 40.5% respectively. Completion p95 fell 15.5% and 11.4%.
  Both first-byte intervals stayed within the 10% upper allowance.
  Median file CPU per success fell from 17.91 to 10.60 ms. The edge
  accounted for 14.75 and 7.66 ms of those respective medians when
  computed separately. H3 remained expensive on this host.
- The two-thread limit also reduced H2 large response CPU by 10–11%.
  H2 JSON completion p95 rose 6.3% (interval +0.1% to +19.7%). H2
  file and JSON throughput could also be more than 5% worse. The
  four-thread limit had inconclusive CPU results for both H2 large
  workloads.
- A single thread reduced CPU most but drove first-byte p95 from a
  median 4.53 to 9.77 ms on H3 files and 4.58 to 8.91 ms on H3 JSON.
  It also cut fresh H1 metadata throughput by 6.8%. Its gains on H2
  files and warm metadata do not warrant a process-wide change.

The one- and two-thread limits met the primary CPU condition on
all four large H2/H3 cases. First-byte and throughput regressions or
uncertainty elsewhere prevent general adoption. The two-thread H3
result needs a new matched comparison with larger cells, controls
and higher concurrency. Each setting affects the whole edge,
including its conventional clients. No live switching by request.

## Evidence

At revision `abab55b4cb7d450d8b07ded32ea19e393e29ef24` the
[registered screen](../superpowers/specs/2026-12-31-http3-delivery-scheduling.md)
followed the [CPU profiles](http3-delivery-cost.md). It used the same
M4 Max, 64 GiB, Python 3.15.2, Go 1.27.5 and quic-go 0.67.0. All
arms used the restricted delivery tags, file worker, TLS 1.3 hybrid
profile on both hops and private client certificates. A separate
`appengine_schedtrial` tag requires an explicit linker option and
the private delivery configuration. The owner launches the edge
without inherited scheduler environment. Shutdown records matched
the expected initial default of 16 and the chosen parallelism at
startup and shutdown for all 56 launches. This controls parallel
Go execution. It does not set CPU affinity or restrict thread creation.

The [saved run](../../benchmarks/results/http3-static-delivery/mac-scheduling/)
verified 2,304 probe responses plus 144 primes and **147,456 timed
responses plus 1,728 primes**. The four arms had no errors or dropped
requests and passed the release-of-resources checks. Fresh-only
probes reused no private leases. One late H3 metadata FIN on automatic
in block 6 took the fresh path and stayed in the comparison. No large
response took that fallback. File workers peaked at four of eight.
The Go package suites passed three times at each setting, with
additional race checks at every setting. The ordinary build, vet
and the rejection tests for missing or incompatible tags passed.

## Paired effects at four clients

Each ratio compares the named setting with automatic Go on the
same host and case. Higher throughput and lower CPU and latency
are better. Brackets show pointwise 95% bootstrap intervals for
the paired median over twelve blocks. Each timed cell has 256
responses, sufficient for p95. CPU includes the engine and edge.
JSON and file cases are 1 MiB. Metadata is the engine identity.
These comparisons use zero added loss and hidden H3 on loopback.

| Cap / control | Case | Throughput | CPU per success | First byte p95 | Completion p95 |
|---|---|---:|---:|---:|---:|
| one/auto | H1 file warm | 1.003 [0.898, 1.052] | 0.932 [0.890, 0.999] | 1.020 [0.962, 1.231] | 1.000 [0.968, 1.396] |
| one/auto | H1 JSON warm | 1.058 [0.907, 1.162] | 0.914 [0.848, 0.967] | 0.990 [0.917, 1.065] | 0.934 [0.867, 1.214] |
| one/auto | H1 metadata fresh | 0.932 [0.900, 0.985] | 0.715 [0.685, 0.762] | 1.078 [0.997, 1.131] | 1.078 [0.997, 1.131] |
| one/auto | H1 metadata warm | 1.007 [0.976, 1.054] | 0.830 [0.794, 0.850] | 1.025 [0.965, 1.128] | 1.026 [0.965, 1.128] |
| one/auto | H2 file warm | 1.126 [1.071, 1.198] | 0.656 [0.634, 0.682] | 0.940 [0.864, 1.011] | 0.897 [0.758, 0.960] |
| one/auto | H2 JSON warm | 1.099 [0.992, 1.172] | 0.654 [0.630, 0.709] | 0.973 [0.890, 1.062] | 0.914 [0.839, 1.069] |
| one/auto | H2 metadata fresh | 0.967 [0.929, 1.030] | 0.577 [0.543, 0.600] | 1.081 [0.986, 1.123] | 1.085 [0.985, 1.126] |
| one/auto | H2 metadata warm | 1.032 [1.002, 1.072] | 0.753 [0.715, 0.781] | 0.957 [0.941, 1.030] | 0.956 [0.940, 1.033] |
| one/auto | H3 file warm | 1.039 [1.008, 1.075] | 0.433 [0.421, 0.439] | 2.200 [2.017, 2.317] | 0.991 [0.956, 1.022] |
| one/auto | H3 JSON warm | 1.042 [1.025, 1.053] | 0.433 [0.419, 0.438] | 2.017 [1.810, 2.083] | 0.986 [0.948, 1.048] |
| one/auto | H3 metadata fresh | 0.954 [0.929, 1.025] | 0.555 [0.545, 0.568] | 1.059 [1.000, 1.090] | 1.059 [1.000, 1.090] |
| one/auto | H3 metadata warm | 1.103 [1.012, 1.303] | 0.715 [0.690, 0.759] | 0.935 [0.895, 0.972] | 0.930 [0.895, 0.971] |
| two/auto | H1 file warm | 0.968 [0.909, 1.045] | 0.988 [0.929, 1.051] | 1.062 [0.991, 1.139] | 1.086 [0.956, 1.228] |
| two/auto | H1 JSON warm | 0.998 [0.928, 1.071] | 0.951 [0.921, 1.028] | 1.001 [0.933, 1.069] | 1.019 [0.903, 1.086] |
| two/auto | H1 metadata fresh | 1.000 [0.913, 1.056] | 0.847 [0.786, 0.889] | 0.965 [0.918, 1.080] | 0.965 [0.918, 1.080] |
| two/auto | H1 metadata warm | 1.010 [0.915, 1.075] | 0.959 [0.895, 1.039] | 1.016 [0.973, 1.090] | 1.016 [0.973, 1.090] |
| two/auto | H2 file warm | 0.975 [0.872, 1.054] | 0.899 [0.869, 0.934] | 1.033 [0.983, 1.139] | 1.079 [0.907, 1.257] |
| two/auto | H2 JSON warm | 0.974 [0.906, 1.006] | 0.893 [0.850, 0.933] | 1.023 [0.968, 1.092] | 1.063 [1.001, 1.197] |
| two/auto | H2 metadata fresh | 1.035 [0.927, 1.127] | 0.692 [0.642, 0.717] | 0.983 [0.839, 1.203] | 0.992 [0.842, 1.203] |
| two/auto | H2 metadata warm | 0.973 [0.931, 1.021] | 0.927 [0.861, 0.951] | 1.017 [0.954, 1.044] | 1.018 [0.958, 1.054] |
| two/auto | H3 file warm | 1.128 [1.092, 1.162] | 0.586 [0.579, 0.609] | 0.962 [0.903, 0.984] | 0.845 [0.806, 0.883] |
| two/auto | H3 JSON warm | 1.119 [1.091, 1.170] | 0.595 [0.587, 0.612] | 0.951 [0.873, 1.022] | 0.886 [0.813, 0.920] |
| two/auto | H3 metadata fresh | 1.053 [0.955, 1.085] | 0.672 [0.657, 0.718] | 0.971 [0.901, 1.184] | 0.971 [0.901, 1.184] |
| two/auto | H3 metadata warm | 1.021 [0.940, 1.252] | 0.934 [0.917, 0.980] | 0.996 [0.971, 1.057] | 0.994 [0.967, 1.062] |
| four/auto | H1 file warm | 0.953 [0.885, 1.063] | 1.030 [0.937, 1.094] | 1.034 [0.946, 1.090] | 1.087 [0.956, 1.216] |
| four/auto | H1 JSON warm | 1.027 [0.964, 1.166] | 0.933 [0.869, 1.007] | 0.976 [0.887, 1.010] | 0.979 [0.855, 1.022] |
| four/auto | H1 metadata fresh | 1.051 [0.939, 1.109] | 0.901 [0.847, 0.959] | 0.956 [0.906, 1.085] | 0.956 [0.906, 1.085] |
| four/auto | H1 metadata warm | 0.988 [0.952, 1.043] | 1.026 [0.946, 1.051] | 1.022 [0.965, 1.104] | 1.022 [0.965, 1.104] |
| four/auto | H2 file warm | 1.010 [0.936, 1.062] | 0.973 [0.941, 1.022] | 0.982 [0.930, 1.103] | 1.002 [0.878, 1.142] |
| four/auto | H2 JSON warm | 0.988 [0.928, 1.063] | 0.967 [0.935, 1.011] | 0.972 [0.960, 1.038] | 1.014 [0.931, 1.231] |
| four/auto | H2 metadata fresh | 1.042 [1.001, 1.087] | 0.780 [0.753, 0.805] | 0.976 [0.896, 1.023] | 0.977 [0.891, 1.024] |
| four/auto | H2 metadata warm | 0.985 [0.973, 1.014] | 0.958 [0.926, 0.968] | 0.989 [0.953, 1.030] | 0.992 [0.959, 1.040] |
| four/auto | H3 file warm | 0.993 [0.975, 1.019] | 0.901 [0.876, 0.941] | 0.991 [0.890, 1.025] | 1.023 [0.987, 1.054] |
| four/auto | H3 JSON warm | 1.005 [0.963, 1.046] | 0.926 [0.905, 0.953] | 0.995 [0.845, 1.082] | 0.997 [0.959, 1.058] |
| four/auto | H3 metadata fresh | 1.032 [0.985, 1.097] | 0.778 [0.764, 0.812] | 0.944 [0.874, 1.031] | 0.944 [0.874, 1.031] |
| four/auto | H3 metadata warm | 1.044 [0.981, 1.259] | 0.947 [0.893, 0.985] | 0.974 [0.911, 1.003] | 0.977 [0.909, 1.002] |

## Reproduction and limits

Use the pinned [Mac prerequisites](http3-reference-cells.md) and
clean revision, private scratch outside the checkout, and verified
client. Run the evidence tests on the branch containing the results.

```sh
"$py" -B scripts/run_http3_delivery_scheduling.py --client "$client" --output "$LAB/mac-scheduling"
"$py" -B -m pytest -q tests/test_http3_delivery_scheduling*.py
```

This compares variants of Go. The [incumbent and Caddy comparison](http3-delivery-confirmation.md)
has its own revision and conditions. Do not chain ratios across those
studies. No release gate, default or advertisement changed. Rollback
is omission of the study build tag and its linker argument. Leave the
Go lab disabled.

## Managed cancellation and shutdown

The [separate active-stream checks](../../benchmarks/results/http3-static-delivery/mac-scheduling-safety/)
on `b4f2c8a60612dc33366c33c4b6f86927310fcf28` exercised the same
scheduler choices with a diagnostic-only linker setting. They used the
synthetic managed fixture in legacy mode, the pinned Go cancel client
and curl 8.23.0 on macOS 26.5.1. No unrelated identity or file path
could consume a static worker or a private lease. The diagnostics
confirmed the hybrid frontend and private TLS paths. The scheduling
receipts and cleanup counters passed on all 72 launches.

All **2,400 cancellations** reached the producer with independent
sibling activity. Each row contains five blocks of 40 observations.
The time from cancellation through the verified upstream receipt
bounds propagation from above. Every p95 was below the 100 ms limit,
and every reconnect after an intentional refusal met its two-second
bound. For the two-thread setting, H3 p95 was 3.585 ms versus 3.334 ms
for automatic. These observations do not establish identical latency.

Each setting and protocol also completed all 24 ordered SSE events
during active shutdown. The slowest drain took 1.541 s, below the
five-second limit. No launch retained a process, listener, worker,
loan, lease or managed ledger entry. These checks used loopback
without added loss and the synthetic app. They cannot establish
impaired recovery, the general isolation policy or release readiness.

Times below are in milliseconds. The maximum work column includes
reconnection and cleanup for a 40-observation cancellation block.
Drain and final cleanup measure the separate active shutdown.

| Setting | Protocol | Median | p95 | Maximum | Max reconnect | Max work | Drain | Final cleanup |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| auto | H1 | 2.898 | 4.094 | 9.600 | 4.641 | 6070.548 | 1487.911 | 1502.326 |
| auto | H2 | 2.967 | 3.612 | 16.565 | 5.157 | 6154.359 | 1487.400 | 1490.363 |
| auto | H3 | 2.904 | 3.334 | 5.013 | 4.288 | 5911.637 | 1382.281 | 1385.550 |
| one | H1 | 2.903 | 3.979 | 8.960 | 3.630 | 5901.325 | 1463.751 | 1467.202 |
| one | H2 | 2.927 | 3.432 | 15.778 | 4.190 | 5926.037 | 1527.038 | 1530.687 |
| one | H3 | 3.023 | 4.232 | 11.248 | 4.747 | 6069.025 | 1281.584 | 1285.199 |
| two | H1 | 3.006 | 4.428 | 5.691 | 4.087 | 6054.330 | 1423.421 | 1427.320 |
| two | H2 | 2.849 | 3.764 | 18.157 | 4.864 | 6050.185 | 1486.705 | 1490.280 |
| two | H3 | 2.923 | 3.585 | 4.677 | 5.792 | 5961.053 | 1298.000 | 1300.963 |
| four | H1 | 2.919 | 3.950 | 18.630 | 4.329 | 6019.034 | 1525.072 | 1528.463 |
| four | H2 | 3.016 | 4.613 | 24.060 | 3.997 | 6070.019 | 1541.289 | 1544.273 |
| four | H3 | 2.960 | 4.366 | 13.181 | 6.049 | 6081.642 | 1334.438 | 1342.753 |

```sh
"$py" -B scripts/run_http3_scheduling_safety.py --curl "$(command -v curl)" --output "$LAB/mac-scheduling-safety"
"$py" -B -m pytest -q tests/test_http3_scheduling_safety*.py
```

## Matched controls

The [four- and sixteen-client comparison](http3-mac-delivery-controls.md)
confirmed the large-transfer rate and CPU gains on this Mac. Caddy
gained comparably with the same setting. The native H3 candidate
still trails nginx H2 on large-response rate and CPU. Keep Go off.
