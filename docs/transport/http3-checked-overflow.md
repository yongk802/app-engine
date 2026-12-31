# File delivery at capacity

**Keep the file worker experimental.** The first checked overflow
implementation protected the file reads but incurred an unacceptable
HTTP/2 completion penalty. In 12 paired blocks of 16 clients, H2
p95 completion time rose by 43.6% on files and 47.9% on JSON. Both
intervals lie entirely above the 10% review threshold. File CPU rose
8.7% and JSON CPU 9.8%. The intervals crossed the CPU limit. H3
completion remained close to the earlier reader.

## First comparison

All 36,864 requests and 2,304 primes passed, as did 384 preflight
requests and 192 preflight primes. Of the 13,056 measured-phase
large transfers per arm including primes, the old build sent 2,716
through the ordinary reader. The checked build verified all 1,992
overflow transfers and completed 11,064 in dedicated workers. Both
counters peaked at eight in the checked build. There were no missed
requests, late FIN events, reported errors, refused admissions or
unreleased slots. This measures the complete behavior at a fixed
offered concurrency. Branch counts can differ as service times change.

Each entry is checked divided by ordinary, with its pointwise 95%
interval. Higher rate and lower CPU and latencies are preferable.

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.980 [0.851, 1.017] | 1.087 [1.021, 1.172] | 0.855 [0.770, 0.967] | 1.436 [1.311, 1.607] |
| H2 JSON | 0.954 [0.872, 1.016] | 1.098 [1.007, 1.146] | 0.780 [0.728, 0.939] | 1.479 [1.277, 1.554] |
| H2 metadata | 1.018 [0.978, 1.078] | 0.971 [0.944, 1.010] | 0.994 [0.909, 1.047] | 0.995 [0.909, 1.047] |
| H3 file | 1.009 [0.999, 1.056] | 1.000 [0.984, 1.007] | 0.900 [0.822, 1.133] | 0.994 [0.928, 1.037] |
| H3 JSON | 1.004 [0.966, 1.019] | 0.998 [0.987, 1.024] | 0.965 [0.905, 1.060] | 1.011 [0.985, 1.051] |
| H3 metadata | 1.033 [0.961, 1.097] | 0.990 [0.921, 1.057] | 1.002 [0.911, 1.063] | 1.002 [0.911, 1.063] |

H2 first data became faster even as completion became slower.
Among the combined large H2 samples, the raw median fell from
29.69 to 24.49 ms, but the 95th percentile rose from 55.15 to
79.86 ms. These pooled values only describe the distribution.
The paired intervals above govern the comparison. The receipts
cannot attribute an individual slow response to a specific reader.
The drop in the number served by the shared pool suggests testing
a fairer way to schedule checked reads.

## Scope and reproduction

The [design](../superpowers/specs/2026-12-31-http3-checked-overflow.md)
compares revision `50e9772196ad2e91570507820120fd0373b2e004` to
`baf045383ab2cd96d788372dd75bb433c947c3d9` from the
[Mac comparison](http3-mac-delivery-controls.md). The runner checked
the two exported server file lists and content digests. Only
`app_engine/http3_file_worker.py` differed. Both arms used a single
build of the Go edge, limited to two processors. Each used the
same verified hybrid TLS policies, private mTLS and fixture within
a block. The reference reader is used only for the disposable
immutable files in this comparison.

The new reader borrows the existing AnyIO pool when all eight
dedicated slots are busy. It opens without following a final link,
checks the file descriptor against the selected regular file before
and after each positional read, and closes it before returning the
chunk. It reads at most 64 KiB per pull and never reads ahead. It
retains a slot after cancellation until the in-flight read finishes.
A maximum of 56 shared slots leaves the combined bound at 64,
including detached operations. A refused or unfinished transfer
cannot earn credit. This protects this particular overflow route.
It cannot provide a transactional snapshot of mutable content
or recall bytes previously sent.

[Focused tests](../../tests/test_http3_file_worker_overflow.py)
check status, headers, exact data, saturation, changing paths and
lengths, short reads, backpressure, interrupted sends, repeated
cancellation and drain. The [saved blocks](../../benchmarks/results/http3-static-delivery/mac-checked-overflow/)
include the preflight and the complete 12-block measurements.
Each arm used 16 clients, one warm connection per client, for six
cases per block on IPv4 loopback with no added loss. Each timing
case had 256 responses and 16 primes. We used paired medians with
pointwise 95% intervals. The sample size does not support p99.

To reproduce from the measurement revision, use the
[pinned Mac setup](http3-reference-cells.md) and a new private
absolute output directory outside the repository.

```sh
"$py" -B scripts/run_http3_checked_overflow.py --client "$client" --output "$LAB/checked-overflow"
```

Replay the published evidence offline on the results revision.

```sh
"$py" -B -m pytest -q tests/test_http3_checked_overflow*.py tests/test_http3_file_worker*.py
```

Omit `APP_ENGINE_HTTP3_STATIC_WORKER` to disable the experiment.
Keep the entire Go lab disabled outside the isolated tests.

## Second comparison with a bounded queue

**Reject the first queue design.** It reduced CPU but did not
recover H2 completion p95. The [registered comparison](../superpowers/specs/2026-12-31-http3-queued-overflow.md)
at `133a5d6bbc1bc7a4455ab6a62cc4ebd3f667b38c` ran all three
readers with the same Go binary in all six orders twice. No new
dedicated thread or additional permitted read. Only the overflow
scheduler changed between the checked readers.

All 55,296 timed responses, 3,456 additional primes, 576 preflight
requests and 288 preflight primes succeeded. The original reader,
first checked reader and queue served 2,722, 2,041 and 1,890 overflow
transfers respectively, including timing primes. One delayed FIN
on the queue arm used the ordinary fresh path and stayed in all
measurements. No retained resource, refusal or failed transfer was
reported. The [raw records](../../benchmarks/results/http3-static-delivery/mac-queued-overflow/)
include the [replay](../../tests/test_http3_checked_overflow_queue_evidence.py)
inputs and bootstrap ratios. Use the same commands above on the
new revision, with a fresh output directory.

The queue served already requested chunks in bounded bursts on
the existing AnyIO pool, with a second worker for stalled storage.
Against one AnyIO task per read, H2 server CPU fell 6.5% and 5.8%
for file and JSON respectively. Their p95 completion ratios of
0.976 and 1.002 still overlapped parity. Against ordinary reads
p95 completion remained 45.7% and 48.3% higher. This fails the
registered condition. Do not infer a latency gain from an isolated
dispatch benchmark.

### Queue divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.999 [0.952, 1.025] | 1.031 [1.020, 1.058] | 0.751 [0.638, 0.796] | 1.457 [1.377, 1.520] |
| H2 JSON | 0.943 [0.906, 1.065] | 1.041 [1.010, 1.071] | 0.700 [0.656, 0.767] | 1.483 [1.329, 1.606] |
| H2 metadata | 0.985 [0.968, 1.024] | 1.019 [1.009, 1.081] | 1.005 [0.937, 1.062] | 1.005 [0.938, 1.062] |
| H3 file | 1.011 [0.994, 1.042] | 1.014 [0.990, 1.026] | 0.935 [0.772, 1.003] | 0.972 [0.937, 1.016] |
| H3 JSON | 0.999 [0.979, 1.019] | 0.995 [0.983, 1.009] | 0.930 [0.849, 0.982] | 0.984 [0.966, 1.027] |
| H3 metadata | 1.012 [0.994, 1.054] | 0.979 [0.952, 1.021] | 0.993 [0.962, 1.012] | 0.993 [0.962, 1.012] |

### Queue divided by the first checked reader

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.029 [0.984, 1.132] | 0.935 [0.910, 0.999] | 0.961 [0.874, 1.037] | 0.976 [0.929, 1.042] |
| H2 JSON | 1.016 [0.960, 1.105] | 0.942 [0.896, 0.984] | 0.879 [0.721, 0.949] | 1.002 [0.956, 1.098] |
| H2 metadata | 1.006 [0.970, 1.043] | 1.013 [0.970, 1.088] | 0.988 [0.968, 1.019] | 0.988 [0.968, 1.019] |
| H3 file | 1.004 [0.989, 1.030] | 1.001 [0.987, 1.010] | 0.983 [0.903, 1.057] | 0.988 [0.967, 1.019] |
| H3 JSON | 1.002 [0.990, 1.018] | 0.997 [0.981, 1.006] | 0.943 [0.801, 0.993] | 0.972 [0.939, 1.022] |
| H3 metadata | 0.997 [0.976, 1.037] | 1.008 [0.971, 1.042] | 1.005 [0.956, 1.048] | 1.005 [0.956, 1.048] |

### First checked reader divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.935 [0.893, 0.990] | 1.099 [1.028, 1.141] | 0.762 [0.666, 0.849] | 1.487 [1.440, 1.553] |
| H2 JSON | 0.991 [0.913, 1.044] | 1.092 [1.050, 1.127] | 0.810 [0.748, 1.020] | 1.421 [1.271, 1.515] |
| H2 metadata | 0.995 [0.957, 1.046] | 1.018 [0.938, 1.056] | 0.989 [0.955, 1.070] | 0.988 [0.956, 1.071] |
| H3 file | 1.000 [0.968, 1.049] | 1.014 [0.999, 1.034] | 0.960 [0.871, 0.988] | 0.978 [0.928, 1.031] |
| H3 JSON | 0.996 [0.986, 1.012] | 1.003 [0.992, 1.010] | 1.023 [0.921, 1.164] | 1.012 [0.977, 1.037] |
| H3 metadata | 1.013 [1.006, 1.065] | 0.971 [0.915, 1.010] | 0.996 [0.949, 1.070] | 0.996 [0.949, 1.070] |

## Third comparison with independent completion

The [separate completion signal](../superpowers/specs/2026-12-31-http3-overflow-completion.md)
at `5548a4aeae6cc8841cd0958ff0c41c45b08f9e40` allowed
the response task to await the data directly. A cancelled response
could discard the result immediately, with the slot still owned
until the file operation settled. All checks, queue bounds and file
operations were unchanged. The [saved run](../../benchmarks/results/http3-static-delivery/mac-overflow-completion/)
and [offline verifier](../../tests/test_http3_checked_overflow_completion_evidence.py)
cover 55,296 timed requests plus 3,456 primes and the separate
576 preflight requests plus 288 primes. Every response succeeded.
There were 2,683 ordinary, 1,892 shielded and 2,270 new overflow
transfers in the timed blocks including primes. No late FIN,
refusal, failure or retained resource was observed. Reproduce
as above from the third revision and a fresh output directory.

**Keep the completion change for the next experiment.** Against
the previous queue, H2 completion p95 improved by 14.7% and 20.1%
for files and JSON. Both intervals favor the separate completion
signal. Against the ordinary fallback p95 was still 15.6% and 22.5%
higher. The JSON interval was entirely above the 10% margin. Both
H2 rate intervals crossed the 5% margin. H3 metadata rate and p95
and JSON first-data p95 were uncertain against the ordinary arm.
No build qualifies for use outside the lab.

### Direct result divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.013 [0.944, 1.062] | 1.013 [0.983, 1.050] | 0.737 [0.618, 0.805] | 1.156 [1.093, 1.251] |
| H2 JSON | 0.988 [0.934, 1.065] | 1.060 [1.008, 1.079] | 0.733 [0.667, 0.805] | 1.225 [1.104, 1.343] |
| H2 metadata | 1.021 [0.974, 1.060] | 1.007 [0.967, 1.077] | 0.955 [0.933, 1.031] | 0.953 [0.936, 1.032] |
| H3 file | 0.998 [0.968, 1.016] | 1.013 [1.003, 1.026] | 0.981 [0.947, 1.035] | 0.989 [0.923, 1.035] |
| H3 JSON | 0.993 [0.989, 1.015] | 1.006 [0.987, 1.015] | 1.010 [0.973, 1.117] | 0.989 [0.973, 1.016] |
| H3 metadata | 0.957 [0.921, 1.010] | 1.016 [0.989, 1.046] | 1.023 [1.001, 1.243] | 1.023 [1.001, 1.243] |

### Direct result divided by the shielded queue

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.988 [0.940, 1.060] | 0.995 [0.951, 1.023] | 0.981 [0.933, 1.097] | 0.853 [0.814, 0.927] |
| H2 JSON | 1.043 [0.955, 1.109] | 0.989 [0.903, 1.016] | 1.003 [0.825, 1.040] | 0.799 [0.742, 0.849] |
| H2 metadata | 1.005 [0.989, 1.049] | 0.981 [0.956, 1.016] | 0.988 [0.945, 1.035] | 0.990 [0.945, 1.034] |
| H3 file | 1.004 [0.970, 1.050] | 1.002 [0.970, 1.028] | 0.982 [0.847, 1.065] | 0.979 [0.947, 1.062] |
| H3 JSON | 0.999 [0.978, 1.027] | 1.002 [0.975, 1.015] | 1.043 [0.996, 1.082] | 1.001 [0.958, 1.027] |
| H3 metadata | 1.016 [0.967, 1.029] | 1.057 [0.990, 1.076] | 1.006 [0.925, 1.045] | 1.006 [0.924, 1.045] |

### Shielded queue divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.031 [0.976, 1.065] | 1.023 [0.987, 1.071] | 0.724 [0.607, 0.769] | 1.343 [1.303, 1.432] |
| H2 JSON | 0.958 [0.884, 1.099] | 1.077 [1.017, 1.133] | 0.763 [0.697, 0.815] | 1.562 [1.309, 1.672] |
| H2 metadata | 1.006 [0.953, 1.044] | 1.029 [0.958, 1.106] | 0.953 [0.936, 1.034] | 0.954 [0.932, 1.034] |
| H3 file | 1.003 [0.964, 1.021] | 1.020 [0.991, 1.033] | 1.017 [0.915, 1.139] | 0.987 [0.944, 1.011] |
| H3 JSON | 1.001 [0.975, 1.021] | 0.997 [0.977, 1.030] | 0.967 [0.937, 1.015] | 1.004 [0.977, 1.027] |
| H3 metadata | 0.971 [0.937, 0.992] | 0.974 [0.931, 1.067] | 1.019 [0.972, 1.109] | 1.019 [0.972, 1.109] |

## Fourth comparison with a pinned descriptor

The [one-descriptor design](../superpowers/specs/2026-12-31-http3-overflow-descriptor.md)
at `92d85575b0d00b34d6fc3f04ff69aba4dcca9606` removed
repeated opens and closes without dropping the before and after
checks. No descriptor or bytes cross requests. An interrupted
transfer continues to occupy a slot until its outstanding read and
close are finished. This retains up to one read-only file per
overflow response, including outstanding cleanup, plus a temporary
directory descriptor while opening. The 56 overflow slots and
eight dedicated workers do not change.

The [results](../../benchmarks/results/http3-static-delivery/mac-overflow-descriptor/)
and [replay](../../tests/test_http3_checked_overflow_descriptor_evidence.py)
verify every one of the 55,296 timed responses and 3,456 primes,
plus 576 preflight responses and 288 preflight primes. In the timed
blocks including primes, ordinary, reopened and retained overflow
transfers numbered 2,710, 2,232 and 2,078. No late FIN event, failure,
refusal or retained worker was reported. Reproduce with the same
commands on this revision and a fresh output directory.

**The cost saving did not resolve the tail.** Versus reopening, H2
CPU fell 4.7% for files and 6.3% for JSON. File completion p95 rose
4.5%, with the lower bound 1.011. JSON completion p95 was uncertain.
Against ordinary reads the H2 p95 penalties were 30.7% and 23.8%.
Both intervals exceeded the margin. The H3 file completion interval
also allowed a regression beyond 10%. Do not use this variant as
a performance pass.

### Retained descriptor divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.999 [0.962, 1.107] | 1.010 [0.939, 1.055] | 0.730 [0.662, 0.798] | 1.307 [1.186, 1.399] |
| H2 JSON | 1.057 [0.987, 1.111] | 0.987 [0.955, 1.037] | 0.792 [0.625, 0.835] | 1.238 [1.136, 1.292] |
| H2 metadata | 1.017 [0.980, 1.077] | 0.970 [0.941, 1.029] | 0.972 [0.883, 1.046] | 0.972 [0.883, 1.047] |
| H3 file | 1.007 [0.969, 1.031] | 0.992 [0.962, 1.009] | 0.940 [0.893, 1.050] | 1.022 [0.967, 1.226] |
| H3 JSON | 0.993 [0.984, 1.035] | 0.991 [0.983, 1.032] | 0.916 [0.843, 1.058] | 1.008 [0.938, 1.038] |
| H3 metadata | 1.021 [0.992, 1.045] | 0.993 [0.941, 1.011] | 0.960 [0.933, 1.018] | 0.960 [0.933, 1.018] |

### Retained descriptor divided by reopening

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.050 [0.997, 1.094] | 0.953 [0.907, 0.988] | 1.011 [0.952, 1.075] | 1.045 [1.011, 1.100] |
| H2 JSON | 1.027 [0.986, 1.090] | 0.937 [0.897, 0.967] | 0.993 [0.917, 1.095] | 1.058 [0.960, 1.154] |
| H2 metadata | 1.017 [0.987, 1.050] | 0.973 [0.949, 1.006] | 0.964 [0.937, 1.016] | 0.964 [0.937, 1.016] |
| H3 file | 0.999 [0.949, 1.050] | 0.993 [0.965, 1.024] | 1.042 [0.868, 1.280] | 1.005 [0.918, 1.243] |
| H3 JSON | 0.999 [0.976, 1.061] | 0.986 [0.967, 1.025] | 1.014 [0.870, 1.075] | 1.005 [0.931, 1.036] |
| H3 metadata | 0.988 [0.944, 1.041] | 0.990 [0.964, 1.050] | 0.990 [0.965, 1.060] | 0.990 [0.965, 1.060] |

### Reopening divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 0.940 [0.918, 1.083] | 1.062 [0.994, 1.123] | 0.763 [0.620, 0.817] | 1.267 [1.119, 1.307] |
| H2 JSON | 1.012 [0.967, 1.050] | 1.050 [0.997, 1.108] | 0.732 [0.633, 0.805] | 1.165 [1.089, 1.308] |
| H2 metadata | 1.010 [0.948, 1.086] | 1.011 [0.941, 1.070] | 1.019 [0.895, 1.087] | 1.017 [0.895, 1.088] |
| H3 file | 0.996 [0.966, 1.044] | 0.990 [0.974, 1.031] | 0.978 [0.927, 1.086] | 1.020 [0.933, 1.052] |
| H3 JSON | 0.983 [0.963, 1.025] | 1.008 [0.987, 1.023] | 0.910 [0.846, 1.054] | 1.024 [0.958, 1.091] |
| H3 metadata | 1.034 [0.982, 1.053] | 0.975 [0.963, 1.009] | 0.966 [0.946, 1.048] | 0.966 [0.946, 1.048] |

## Fifth comparison with two shared operations available immediately

The [immediate dispatch experiment](../superpowers/specs/2026-12-31-http3-overflow-ready.md)
used `84ab90d7282ced4bcf244adb2ecb2209c95f053d`. It removed
the delay before starting the second pool worker. The measured
[blocks](../../benchmarks/results/http3-static-delivery/mac-overflow-ready/)
and [offline verification](../../tests/test_http3_checked_overflow_ready_evidence.py)
cover 55,296 timed successes and 3,456 primes plus the separate
576 preflight successes and 288 preflight primes. Ordinary, delayed
and immediate arms reported 2,760, 2,107 and 2,083 overflows including
timing primes. One delayed FIN in the delayed arm used a fresh
connection. No missing work, failures, refusals or retained workers.
Use the same commands with this revision and a fresh output directory.

**The timer does not explain the tail.** H2 completion p95 ratios
versus delayed scheduling were 1.003 and 0.984 with both intervals
overlapping parity. Compared with ordinary the JSON completion p95
ratio was 1.269 and its interval exceeded 1.10. File completion and
JSON rate overlapped their margins. H3 was inside the margins in
these blocks. Immediate scheduling is simpler and keeps the same
two-operation ceiling. It did not qualify as a fix.

### Immediate divided by ordinary

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.068 [0.980, 1.141] | 0.988 [0.951, 1.022] | 0.695 [0.495, 0.750] | 1.181 [0.996, 1.325] |
| H2 JSON | 1.003 [0.949, 1.070] | 1.020 [0.963, 1.064] | 0.759 [0.671, 0.881] | 1.269 [1.148, 1.454] |
| H2 metadata | 0.989 [0.974, 1.017] | 1.022 [0.964, 1.052] | 1.040 [1.017, 1.048] | 1.037 [1.018, 1.047] |
| H3 file | 1.017 [1.006, 1.058] | 0.992 [0.952, 1.022] | 0.875 [0.783, 0.981] | 0.973 [0.936, 1.002] |
| H3 JSON | 1.006 [0.991, 1.035] | 0.996 [0.968, 1.007] | 0.959 [0.920, 0.994] | 0.972 [0.948, 1.020] |
| H3 metadata | 1.000 [0.968, 1.057] | 0.986 [0.965, 1.036] | 0.977 [0.922, 1.021] | 0.977 [0.922, 1.021] |

### Immediate divided by delayed

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.001 [0.922, 1.032] | 1.022 [0.983, 1.072] | 0.909 [0.864, 0.962] | 1.003 [0.917, 1.072] |
| H2 JSON | 0.962 [0.882, 1.030] | 1.018 [0.984, 1.072] | 1.010 [0.880, 1.137] | 0.984 [0.942, 1.155] |
| H2 metadata | 1.011 [0.989, 1.035] | 0.996 [0.982, 1.031] | 1.026 [0.990, 1.069] | 1.024 [0.991, 1.070] |
| H3 file | 1.008 [0.968, 1.042] | 1.004 [0.978, 1.024] | 0.972 [0.897, 1.096] | 1.009 [0.951, 1.055] |
| H3 JSON | 1.013 [0.996, 1.049] | 0.991 [0.962, 1.001] | 0.947 [0.886, 1.018] | 0.960 [0.923, 1.003] |
| H3 metadata | 1.053 [1.019, 1.087] | 0.962 [0.935, 1.035] | 0.955 [0.939, 1.022] | 0.955 [0.939, 1.022] |

### Delayed divided by ordinary in the same blocks

| Case | Rate | CPU / success | First data p95 | Completion p95 |
|---|---:|---:|---:|---:|
| H2 file | 1.036 [1.014, 1.218] | 1.000 [0.909, 1.012] | 0.721 [0.544, 0.801] | 1.182 [0.948, 1.378] |
| H2 JSON | 1.040 [0.991, 1.073] | 0.998 [0.927, 1.025] | 0.740 [0.664, 0.815] | 1.239 [1.150, 1.342] |
| H2 metadata | 0.987 [0.962, 0.999] | 1.019 [0.969, 1.047] | 1.020 [0.972, 1.037] | 1.021 [0.972, 1.037] |
| H3 file | 1.029 [0.995, 1.050] | 0.986 [0.962, 1.011] | 0.900 [0.787, 1.013] | 0.943 [0.918, 0.988] |
| H3 JSON | 0.985 [0.961, 1.002] | 0.999 [0.989, 1.026] | 1.044 [0.911, 1.084] | 1.028 [1.008, 1.055] |
| H3 metadata | 0.982 [0.919, 1.032] | 1.031 [0.964, 1.067] | 0.976 [0.938, 1.041] | 0.976 [0.938, 1.041] |

## Follow-up

The [admission comparison](http3-overflow-scheduling.md) tested
whether repeated assignment of fast dedicated slots to new arrivals
could account for the remaining H2 delay.
