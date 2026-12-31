# Static controls and interpretation

Follow the [initial plan](2026-12-31-http3-static-delivery.md).
The [mechanism measurements](../../transport/http3-static-delivery.md)
stay separate. The first timing screen has five arms and ten blocks.
The fixed arm indices are nginx on the frozen incumbent, corrected stock
Go, batch, lease and both. All Go arms use the same app and compiler,
a stock build or the two named build tags and no delivery counters.

Use the Williams sequence 0, 1, 4, 2, 3, its reverse, and then both
orientations with each further cyclic relabeling by one through four.
Every ordered adjacent pair and every arm in each position should
occur twice. Shuffle the six warm H1/H2 workloads with the block seed
20261222 plus block number. Keep the order the same within a block.
The four primes per cell are untimed. The private socket counts include
primes. Use 256 requests and four workers per cell. Set no added loss,
delay or bandwidth constraint. One fresh server pair per arm. Pin each
source archive digest, dependency version, linked nginx libraries,
executables, scheduling method, policies and gates in the registration.

Capture errors, all transfer timings and successful client validation
using the existing [conventional client](../../transport/http3-reference-cells.md).
A failed prime, incomplete number of responses, different bytes, protocol
mismatch, leak, out-of-budget count, unassigned transfer or unresolved
CPU measurement prevents a favorable result. Preserve a stopped block.
A request failure invalidates the affected comparison and remains an
overall blocker. Never select only the successful subset of a block
series. Stop on a policy or cleanup failure. Keep complete registrations
distinct if any input changes.

For each workload and protocol compare each Go arm to nginx and each
treatment to stock. Compare both to lease and batch individually for
interaction effects. Use successful requests per second, total CPU per
success, component CPU per success, first body byte p50 and p95 and
completion p50 and p95. Mark a win only when the entire 95% interval
for the paired ratio is favorable relative to 1.0. Preserve unfavorable
and inconclusive intervals. Present aggregate medians across cells only
to describe direction. CPU covers the edge and Uvicorn. The client is
separate. Any p99 at fewer than 1,000 samples is invalid. The frozen
release comparison requires 1,024 and twenty complete pairs with the
required transport settings and all individual acceptance bounds.

Before any additional performance run register its scope, controls,
sample count, ordering and failure policy. The primary managed traffic
gate uses an impairment outside the owner's permitted range. Do not
change its status based on a static or lower-loss diagnostic. Keep the
standard app deployment, persistent storage and public listeners out
of these experiments. Roll back by clearing the lab profile and using
the unchanged conventional runtime.
