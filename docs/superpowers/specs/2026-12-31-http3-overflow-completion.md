# Reduce event loop work while retaining file ownership

The [first queue](../../transport/http3-checked-overflow.md#second-comparison-with-a-bounded-queue)
improved HTTP/2 CPU, but did not improve completion p95 beyond uncertainty.
The dedicated worker resumes its consumer from a file read directly.
The shared worker also waits for a shield callback for every chunk.
Test the cost of that extra handoff without losing the lifetime guarantee.

Use the same queue, controls, checks, unchanged input and pull limits,
and separate slots for cancelled operations. Split the consumer result
from the independent signal of actual completion. Cancelling a waiter
may discard its result but must not cancel the file operation or
retire its slot. Settle the latter only on return from reading and
closing, or explicit rejection before dispatch. Verify the failure
case after the consumer has already gone.

Repeat the [three-arm comparison](2026-12-31-http3-queued-overflow.md)
with the ordinary reader, the shielded queue at
`133a5d6bbc1bc7a4455ab6a62cc4ebd3f667b38c` and the separate
completion signal. Keep the 16 clients, 12 balanced blocks of
256 per case, preflight and thresholds unchanged. Report all
intervals for rate, CPU, first data p95 and completion p95. Require
the two large HTTP/2 p95 upper bounds below 1 against the prior
queue. Require upper costs at most 1.10 and rate lower bounds at
least 0.95 against the ordinary reader to establish non-regression.
Retain earlier negative evidence. Go stays disabled.
