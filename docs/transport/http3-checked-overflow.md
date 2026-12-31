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
