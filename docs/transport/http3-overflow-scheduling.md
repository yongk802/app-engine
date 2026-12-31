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

## Seventh comparison with one worker during progress

The [conditional worker study](../superpowers/specs/2026-12-31-http3-overflow-burst.md)
at `487901f4ce74db4f0130cbc3f4596862c52cf0d4` retained
the admission change. It used a single AnyIO task for ready pulls
with a second available if independent work queued during a stall.
The same cap on queued work and each burst remained in place.
The [records](../../benchmarks/results/http3-static-delivery/mac-overflow-burst/)
and [replay](../../tests/test_http3_checked_overflow_burst_evidence.py)
verify 55,296 timed responses, 3,456 primes, and the separate 576
preflight responses and 288 primes. There were 2,725 ordinary, 6,536
parallel and 6,642 conditional overflow transfers including timing
primes. Peak shared occupancy was 16. No late FIN, failed read,
refused slot or retained work was recorded.

**Advance the conditional worker to confirmation.** Against parallel
dispatch, large H2 rates rose 12.7% and 6.4% for file and JSON and
CPU per success fell 10.6% and 10.2%. All four intervals favored the
change. Against ordinary, CPU fell 4.9% and 5.7%, and first data p95
improved 33.8% and 36.7%. File completion p95 improved 14.9%. JSON
completion p95 was within the margin. The JSON throughput lower
bound of 0.928 did not establish non-regression. H2 metadata p95,
H3 file first data p95, and H3 metadata rate and p95 also had
uncertain margins. Keep the controls and check the tails again
with more samples. Use the same commands and this clean revision.

### Conditional divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.030 [0.981, 1.073] | 0.951 [0.918, 0.980] | 0.662 [0.638, 0.731] | 0.851 [0.717, 0.924] |
| H2 JSON | 1.007 [0.928, 1.091] | 0.943 [0.892, 0.975] | 0.633 [0.488, 0.689] | 0.909 [0.641, 1.031] |
| H2 metadata | 1.003 [0.962, 1.053] | 0.968 [0.920, 1.046] | 1.010 [0.950, 1.537] | 1.005 [0.949, 1.536] |
| H3 file | 0.994 [0.961, 1.013] | 1.012 [0.996, 1.028] | 1.035 [0.965, 1.118] | 0.984 [0.954, 1.083] |
| H3 JSON | 0.989 [0.956, 1.010] | 1.008 [0.972, 1.034] | 0.996 [0.945, 1.086] | 1.010 [0.999, 1.094] |
| H3 metadata | 1.004 [0.938, 1.052] | 0.980 [0.940, 1.038] | 1.054 [0.964, 1.112] | 1.054 [0.964, 1.112] |

### Conditional divided by parallel

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.127 [1.029, 1.249] | 0.894 [0.857, 0.938] | 0.977 [0.923, 1.198] | 0.909 [0.674, 1.064] |
| H2 JSON | 1.064 [1.029, 1.250] | 0.898 [0.829, 0.929] | 0.970 [0.879, 1.189] | 0.992 [0.752, 1.134] |
| H2 metadata | 1.011 [0.973, 1.092] | 0.973 [0.937, 1.018] | 0.972 [0.876, 1.031] | 0.972 [0.875, 1.031] |
| H3 file | 1.001 [0.937, 1.019] | 1.015 [0.974, 1.057] | 1.038 [0.978, 1.078] | 0.981 [0.957, 1.095] |
| H3 JSON | 1.004 [0.959, 1.015] | 0.994 [0.971, 1.031] | 1.010 [0.879, 1.091] | 0.994 [0.958, 1.068] |
| H3 metadata | 1.013 [0.930, 1.059] | 0.984 [0.940, 1.036] | 1.047 [0.965, 1.140] | 1.047 [0.965, 1.140] |

### Parallel divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.916 [0.857, 0.943] | 1.052 [1.034, 1.075] | 0.661 [0.605, 0.722] | 0.964 [0.861, 1.025] |
| H2 JSON | 0.889 [0.850, 0.942] | 1.082 [1.041, 1.116] | 0.591 [0.525, 0.678] | 0.896 [0.827, 1.024] |
| H2 metadata | 0.992 [0.953, 1.035] | 1.000 [0.956, 1.014] | 1.023 [0.947, 1.068] | 1.024 [0.946, 1.064] |
| H3 file | 0.997 [0.962, 1.059] | 0.993 [0.973, 1.027] | 1.055 [0.908, 1.111] | 0.992 [0.923, 1.024] |
| H3 JSON | 0.998 [0.975, 1.010] | 1.007 [0.979, 1.044] | 1.024 [0.891, 1.135] | 1.002 [0.983, 1.039] |
| H3 metadata | 1.004 [0.980, 1.039] | 1.012 [0.952, 1.024] | 0.990 [0.948, 1.031] | 0.991 [0.948, 1.031] |

## Confirmation on 20 new blocks

**Retain the checked reader in the private lab.** The H2 1 MiB
file met the registered joint gain rule. Versus the earlier Go
reader its paired median rate rose 4.5%, CPU per response fell
8.3%, first data p99 fell 46.4% and completion p99 fell 26.5%.
For large JSON CPU fell 6.4% and completion p99 fell 21.3%.
The JSON rate interval included parity. All three H2 cases met
the non-regression margins.

On H3 all throughput and CPU bounds were inside the margins.
H3 file first-data p95 and p99 and completion p99, and JSON
first-data p99 still allowed increases above 10%. None of those
intervals establishes a regression or excludes one. The H3
metadata case met the margins. Do not promote this to a general
release result. This measures the file reader within the candidate,
with no comparison to nginx or Caddy in these new blocks.

The [registered confirmation](../superpowers/specs/2026-12-31-http3-overflow-confirmation.md)
at `b3be1f81d45e2dcd4ccdf24dc742e6c5f96cea01` checked both
complete engine archives against the previous screen. One Go
binary, private mTLS, mandatory hybrid policy, loopback, 16 clients,
20 balanced blocks of 1,024 requests per cell. Every one of
245,760 timed responses, 3,840 additional primes, 384 preflight
responses and 192 preflight primes succeeded. In the timed blocks
including primes the original reader overflowed 14,765 times,
while the new reader checked and completed 42,062 shared transfers
and 41,138 dedicated transfers. Peak shared occupancy was 16.
No delayed FIN, refusal, failure or retained worker was observed.

The [evidence](../../benchmarks/results/http3-static-delivery/mac-overflow-confirmation/)
includes aggregate host load and all blocks. The shared Mac's
one-minute load ranged from 13.34 to 18.07 with median 15.72
over 45 observations at 15-second intervals. No load correction
or exclusions. The [verifier](../../tests/test_http3_checked_overflow_confirmation_evidence.py)
checks the pins and computes all per-block ratios and intervals.
Use the same commands above on this revision for the measurement,
or run the evidence test on the results branch.

### Checked admission divided by ordinary

| Case | Rate | CPU / success | First data p95 | First data p99 | Completion p95 | Completion p99 |
|---|---:|---:|---:|---:|---:|---:|
| H2 file | 1.045 [1.003, 1.126] | 0.917 [0.879, 0.960] | 0.463 [0.421, 0.496] | 0.536 [0.497, 0.604] | 0.783 [0.746, 0.814] | 0.735 [0.690, 0.853] |
| H2 JSON | 1.041 [0.995, 1.101] | 0.936 [0.902, 0.979] | 0.488 [0.433, 0.494] | 0.641 [0.552, 0.686] | 0.827 [0.774, 0.863] | 0.787 [0.648, 0.829] |
| H2 metadata | 1.002 [0.961, 1.025] | 1.021 [0.957, 1.045] | 1.008 [0.960, 1.053] | 0.979 [0.765, 1.035] | 1.009 [0.963, 1.054] | 0.978 [0.773, 1.049] |
| H3 file | 1.024 [0.966, 1.050] | 0.978 [0.969, 1.024] | 1.031 [0.809, 1.109] | 0.915 [0.754, 1.215] | 0.976 [0.927, 1.032] | 0.989 [0.847, 1.123] |
| H3 JSON | 1.015 [0.988, 1.034] | 0.992 [0.973, 0.999] | 1.027 [0.864, 1.094] | 0.934 [0.835, 1.105] | 0.980 [0.949, 1.022] | 1.014 [0.926, 1.084] |
| H3 metadata | 1.022 [0.993, 1.035] | 0.995 [0.955, 1.020] | 0.983 [0.948, 1.013] | 0.992 [0.950, 1.034] | 0.983 [0.948, 1.013] | 0.992 [0.951, 1.034] |

### Absolute medians

CPU is combined server process time in ms per success. Latencies
are ms. Individual medians do not reconstruct the paired ratios.

| Case | Reader | Responses/s | CPU | First p95 | First p99 | Completion p95 | Completion p99 |
|---|---|---:|---:|---:|---:|---:|---:|
| H2 file | ordinary | 448.699 | 4.907 | 18.636 | 25.957 | 53.848 | 62.314 |
| H2 file | checked | 471.803 | 4.539 | 8.509 | 13.847 | 43.632 | 49.371 |
| H2 JSON | ordinary | 460.895 | 4.780 | 18.127 | 24.924 | 53.496 | 62.943 |
| H2 JSON | checked | 469.663 | 4.524 | 8.878 | 14.848 | 43.538 | 49.883 |
| H2 metadata | ordinary | 5114.972 | 0.347 | 3.538 | 3.793 | 3.544 | 3.797 |
| H2 metadata | checked | 5127.428 | 0.341 | 3.522 | 3.702 | 3.527 | 3.708 |
| H3 file | ordinary | 218.167 | 10.921 | 7.634 | 16.017 | 89.636 | 99.820 |
| H3 file | checked | 221.678 | 10.803 | 7.361 | 14.228 | 87.813 | 98.601 |
| H3 JSON | ordinary | 220.742 | 10.915 | 7.494 | 16.523 | 88.034 | 97.099 |
| H3 JSON | checked | 222.478 | 10.746 | 7.383 | 14.844 | 87.926 | 97.113 |
| H3 metadata | ordinary | 5044.523 | 0.387 | 3.628 | 3.848 | 3.628 | 3.848 |
| H3 metadata | checked | 5134.061 | 0.386 | 3.553 | 3.750 | 3.554 | 3.751 |

The new approach confines the changes to the opt-in private file
worker. It preserves the protected fast path, uses no read-ahead,
checks a retained file per response under pressure and bounds
queued operations. This is not a snapshot of a mutable file.
A later change can invalidate a transfer after earlier verified
chunks have been sent. Keep Go off and omit the experimental
worker setting to disable this path.
