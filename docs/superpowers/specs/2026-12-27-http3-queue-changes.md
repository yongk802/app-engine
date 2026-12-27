# Queue changes in the isolated private TCP study

Continue atrium-yzhv0r.15 from the [first isolated trials](../../transport/http3-private-tcp.md).
Preserve every [frozen gate](../../transport/acceptance-gates.v1.json), the
[coherence rule](2026-12-27-http3-joint-memory-design.md), the earlier
failed readings and the conventional default. Work only in standalone
App Engine. Keep the private MCP gateway and strict TLS, loopback VM,
guest placement, identity cap of 16, cooperative producer, fixed
budgets and deterministic 1-in-200 drop in each QUIC direction.

## Instrumentation

The previous enabled run saw roughly 55 million server provider
changes. Accumulating a list or logging each transition to disk risks
measuring the logger. Instead, update a fixed-size numeric table on
every observed change under the source's existing serialization. Commit
each update with a short file lock in private guest tmpfs. Never hold
a measurement lock over provider calls, socket reads, waits or logging.
Record turnover, live and peak bytes, largest owner, opening and
retirement counts and a monotone revision. Check conservative stream
and aggregate charges after each update, including warm-up and teardown.
Account for short-lived changes even when the live level returns to zero
between reports. Include selector drains. Retain per-interval snapshots,
counts and maxima for offline verification. No traffic data or association
tags may leave the live collector.

Reconcile all server provider changes against the separately emitted
quarter-second records, verify credit totals and drain, and compare
live levels and revisions against stable original joint observations.
Cover the registered queues. Explicitly list missing provider-internal
allocations and uninstrumented applications. Report observer overhead.

## Independent evidence

Keep the whole-socket sampler and its exact acceptance checks. In a
separate event-triggered series bracket live private TCP observations
with nonblocking reads of the shared state. Check queue sizes against
independent kernel interfaces. Calibrate on nonempty queues. Require
identical revisions and levels, active adapter and provider bytes, and
real unread or unsent private TCP bytes for a stable witness. Show the
fully matched slots separately. Keep moving reads, contention, gaps and
counterexamples visible. Never convert a socket-specific observation
into a full scan. Require witnesses in every five-minute bin and at
least one fully paired observation. Missing evidence stays open.

## Sequence and rollback

Test changes, conservation, aliasing, invalid entries, stale data and
cleanup first. Run the original pressure probes plus a short enabled
and disabled check before sustained comparison. Use the same binaries
on fresh four-vCPU guests, one trial at a time. Run a 300 s warm-up and
1,800 s measurement with the observer disabled and enabled. Repeat
enabled if a result needs confirmation. Separate setup or fault runs.
Check all offers, stream and upload integrity, timing, cleanup, plateau
and capacity as before. Report every failure, preserve raw records and
replayable digests. Dropping the measurement flag restores the previous
path. No release credit for partial evidence or changes to Atrium.
