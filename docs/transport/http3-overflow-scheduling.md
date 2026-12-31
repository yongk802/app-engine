# Sustained file pressure and admission order

The [previous experiments](http3-checked-overflow.md) found that
opening and scheduling each read accounted for some CPU cost.
H2 completion p95 under pressure remained high. Test the order
in which *new* work gets admitted, keeping each live request on
its own reader with its own checked file descriptor.
All data here describe the isolated Mac lab. Keep Go off.

## Sixth comparison with shared admission

The [design](../superpowers/specs/2026-12-31-http3-overflow-fair.md)
at `f79c0f1de8f13d52d922a2658b324b748de47667` placed new
arrivals on the existing checked queue while at least eight file
transfers were outstanding. This prevents a stream of fresh arrivals
taking just-released dedicated slots ahead of queued transfers. The
original eight slots remain available for lower demand, when all 56
shared slots are occupied or when both shared workers are stalled.
The slot ceiling, separate ownership of cancelled operations,
verified 64 KiB reads and protected private connections are unchanged.

**This improved p95 but cost throughput.** Against the prior
immediate scheduler, large H2 completion p95 fell 28% and 31%.
Against ordinary it fell 8.7% and 10.0%. All four intervals favored
the change. Large H2 rate ratios against ordinary were 0.916 and
0.973 with intervals crossing the 0.95 limit. File rate was
measurably lower than parity. CPU stayed within the 10% margin.
H3 JSON first-data p95 and both metadata p95 intervals still
permitted more than a 10% regression against ordinary. Do not
treat better response tails as a throughput pass.

The [records](../../benchmarks/results/http3-static-delivery/mac-overflow-fair/)
and [offline replay](../../tests/test_http3_checked_overflow_fair_evidence.py)
verify all 55,296 timed responses plus 3,456 primes and the separate
576 preflight responses plus 288 primes. Ordinary, immediate and
shared admission reported 2,732, 2,152 and 6,490 overflow transfers
in the timed blocks including primes. Peak shared occupancy was 16.
The immediate arm had one delayed FIN on the ordinary fresh path.
No reader failure, refusal, missing request or unreleased slot
was observed.

Use the same [pinned setup and reproduction commands](http3-checked-overflow.md#scope-and-reproduction)
with this revision and a new output folder. All 12 paired blocks
use 16 clients, six warm cells per arm and 256 observations per
cell. Ratios are medians across blocks with pointwise 95% bootstrap
intervals. Higher rate and lower CPU and p95 costs are better.
The data do not support p99 or real-client qualification.

### Shared admission divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.916 [0.896, 0.961] | 1.046 [1.021, 1.083] | 0.640 [0.553, 0.667] | 0.913 [0.854, 0.984] |
| H2 JSON | 0.973 [0.905, 1.005] | 1.006 [0.994, 1.046] | 0.635 [0.520, 0.654] | 0.900 [0.824, 0.964] |
| H2 metadata | 0.998 [0.966, 1.067] | 1.001 [0.919, 1.015] | 1.047 [0.980, 1.069] | 1.047 [0.980, 1.069] |
| H3 file | 0.998 [0.992, 1.043] | 0.994 [0.985, 1.021] | 0.856 [0.783, 0.922] | 0.993 [0.930, 1.019] |
| H3 JSON | 1.001 [0.994, 1.019] | 0.992 [0.979, 1.006] | 0.954 [0.890, 1.139] | 0.994 [0.964, 1.002] |
| H3 metadata | 1.021 [0.992, 1.073] | 0.959 [0.934, 0.993] | 0.967 [0.896, 1.107] | 0.967 [0.896, 1.107] |

### Shared admission divided by immediate

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.922 [0.867, 0.959] | 1.054 [1.000, 1.072] | 0.935 [0.870, 0.992] | 0.720 [0.692, 0.751] |
| H2 JSON | 0.941 [0.923, 0.995] | 1.003 [0.983, 1.029] | 0.829 [0.714, 0.904] | 0.692 [0.639, 0.761] |
| H2 metadata | 1.022 [0.983, 1.029] | 0.973 [0.958, 1.012] | 1.025 [0.934, 1.070] | 1.027 [0.934, 1.073] |
| H3 file | 0.989 [0.978, 1.021] | 1.004 [0.986, 1.012] | 0.962 [0.896, 1.076] | 1.018 [0.956, 1.031] |
| H3 JSON | 1.008 [0.993, 1.037] | 0.994 [0.973, 1.019] | 1.009 [0.863, 1.192] | 0.987 [0.937, 1.038] |
| H3 metadata | 1.033 [0.970, 1.073] | 0.965 [0.925, 0.991] | 1.016 [0.910, 1.133] | 1.016 [0.910, 1.133] |

### Immediate divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.009 [0.949, 1.055] | 1.008 [0.987, 1.043] | 0.701 [0.595, 0.744] | 1.272 [1.204, 1.368] |
| H2 JSON | 0.992 [0.944, 1.066] | 1.026 [0.965, 1.050] | 0.729 [0.604, 0.917] | 1.309 [1.190, 1.349] |
| H2 metadata | 1.014 [0.943, 1.047] | 0.973 [0.955, 1.023] | 0.996 [0.974, 1.033] | 0.996 [0.974, 1.032] |
| H3 file | 1.008 [0.990, 1.032] | 1.003 [0.981, 1.015] | 0.879 [0.833, 0.965] | 0.996 [0.943, 1.045] |
| H3 JSON | 0.999 [0.982, 1.022] | 0.998 [0.975, 1.014] | 0.994 [0.873, 1.050] | 0.993 [0.966, 1.035] |
| H3 metadata | 1.012 [0.958, 1.025] | 0.993 [0.956, 1.045] | 0.979 [0.953, 1.020] | 0.979 [0.953, 1.020] |
