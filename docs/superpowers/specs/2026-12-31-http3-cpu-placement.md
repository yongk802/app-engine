# Isolate the edge and engine within the existing server CPU budget

The [single-processor result](../../transport/http3-delivery-link-scheduling.md)
showed a large system-time change when reducing Go parallelism.
Scheduling appeared in about one fifth of the private Linux profiles.
Test whether avoiding movement between CPUs and contention with the
engine helps. Losing scheduling flexibility could also cost latency.
This test does not identify the cost of a particular context switch.

## Paired design

Use the same pinned ARM64 guest, one logical Go processor and the
same unprofiled Go executable in both arms. Keep the original two
server CPUs, two separate driver CPUs and guest quota. The [CPU masks](https://man7.org/linux/man-pages/man2/sched_setaffinity.2.html)
apply only to the two server processes inside each isolated guest.

* Shared keeps both server processes on both available server CPUs.
* Split narrows every current thread of each process to one of
  those CPUs after launch and before traffic. Alternate which CPU
  runs the Go edge and which runs Python. Capture the original
  masks and verify all visible threads at both measurement
  boundaries. No host pinning or scheduling priority changes.

Use the prior [delivery link](2026-12-31-http3-delivery-link-scheduling.md).
Keep address validation, strict hybrid key exchange, private mTLS,
the original single-attempt path, TLS and payload checks, quotas,
timeouts and cleanup checks unchanged. Configure 25 ms and 0.5%
loss per direction. Require every measured direction below 1%.
Preserve any failure and stop without retry or silent exclusions.

Run two 32-request preflight pairs with the 32-second driver cap.
Then run sixteen fresh pairs with 200 requests per cell and four
warm-up connections per body. Include both 1 MiB files and 39-byte
metadata. Exclude primes and preflights from timed results. Rotate
seed, body order, pair order and CPU assignment so every pair
of factors has each combination four times. The first twelve rows of
the link schedule would confound the seed and workload order. The
full sixteen rows cover all combinations of the four factors once. Use the same CPU
measurement, shaper deadline and 10,000 chronological paired
bootstrap resamples with seed 20261222 as the compiler study.

## Interpretation and rollback

Report stack, engine and edge CPU per verified response, throughput
and first and last body byte p50 and p95. Report pointwise 95%
intervals and check the direction for each CPU assignment. Require
the file stack CPU upper bound below 1 and the metadata CPU upper
bound at most 1.10, rate lower bounds at least 0.95 and all latency
upper bounds at most 1.10. Disclose any point regression. Reducing
both CPU costs requires both upper bounds below 1. A within-Go
finding cannot establish a gain against the incumbent. Recheck any
promising result with the external controls before recommending it.
Preserve the failed proxy experiment. No release credit.

The placement option exists only in the measurement harness. Each
guest exits after its arm. Omit the experiment to retain the
ordinary masks. No changes to the host, Atrium or public listeners.
