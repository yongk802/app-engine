# Check saturation without one AnyIO dispatch per chunk

The [first checked overflow](../../transport/http3-checked-overflow.md)
preserved file checks and hurt HTTP/2 completion p95. The change
in first data and completion suggests a scheduling imbalance.
Separate eight-reader experiments with cached synthetic files
showed substantially less dispatch cost when an AnyIO worker handled
several ready operations. Treat that as a lead only.

## Keep the safety envelope

Use the identical checked operation before and after each 64 KiB
positional read. Open and close the descriptor in that operation.
Keep the eight dedicated workers unchanged. Admit at most 56 shared
requests, counting detached reads. Submit at most one ticket per
shared stream. Never speculate on the next pull, share bytes across
requests, cache a file descriptor, or put a stalled client in a
worker thread.

Process pending tickets in arrival order in the existing AnyIO
pool. Return the token on empty or after 56 operations, even with
continuous arrivals. Allow one more pool task if other reads
have been queued with no progress for 5 ms. This is a scheduling
heuristic, with no change to client deadlines. Verify a stalled
storage operation cannot by itself monopolize the queue. Preserve
ownership through cancellation and shutdown. Reject partial
evidence or a live worker after drain.

## Paired comparison

Repeat the [original design](2026-12-31-http3-checked-overflow.md)
on the same immutable loopback fixtures and original thresholds.
Compare three archives with a single Go binary. Only the file reader
may differ within the engine trees. Use the original Starlette
fallback at `baf045383ab2cd96d788372dd75bb433c947c3d9`,
the first checked reader at `50e9772196ad2e91570507820120fd0373b2e004`,
and the new checked queue. Freeze all three archive digests.
Use a preflight with 32 requests per case, then 12 paired blocks
of 256 per cell. Use every permutation of the three arms twice,
with a shared shuffled case order in each block. This is 55,296
timed responses and 3,456 primes, plus 576 preflight responses
and 288 preflight primes. Compare all three pairs.

Retain the queue only for further experiments if its H2 completion
p95 is measurably better than the first checked reader on both
large workloads. Report all throughput lower limits below 0.95
and CPU and p95 upper limits above 1.10 against both controls,
including uncertainty. Leave any unresolved regression open.
Do not remove safety checks, extend the rollout or change the default.
