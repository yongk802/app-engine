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
