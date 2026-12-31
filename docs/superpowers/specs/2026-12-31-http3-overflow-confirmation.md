# Confirm the cost of checked overflow under sustained file pressure

The [conditional worker screen](../../transport/http3-overflow-scheduling.md)
showed lower H2 CPU and earlier data. It could not exclude a
throughput loss on JSON or all increases in p95. Confirm against
the ordinary reader in fresh blocks. Retain all earlier attempts.

Use the two exported engine trees verified in the screen. Check
their complete archive digests against the saved plan at
`487901f4ce74db4f0130cbc3f4596862c52cf0d4` and require that
only the file reader differs. The old reader is for immutable
fixtures only. Use one Go edge binary with two-way parallelism,
the established H3 client and the pinned conventional client,
hybrid TLS on both hops, unadvertised loopback, no impairment,
the same warm H2 and H3 files, JSON and metadata at 16 clients
and the same file and request caps.

After a verified preflight of 32 per case, alternate both orders
for 20 new paired blocks of 1,024 responses per case. Preserve
the shared case shuffle with seed 20261222 plus the block number.
Expect 245,760 timed responses, 3,840 primes, plus the separate
384 preflight responses and 192 preflight primes. Require all
work to verify and all resources to be released. Stop the series
on failed work, accounting error, changed input, or bad cleanup.
Save any stopped attempt separately. Do not reuse any earlier
results to fill cells.

Measure throughput, total server CPU per success, and first body
data and completion p95 and p99 in every case. Use pointwise
95% intervals for the median of the paired ratios across blocks,
with seed 20261222 and 10,000 draws. Require rate lower bound
at least 0.95 and all cost upper bounds at most 1.10 to establish
non-regression. Require rate lower bound above 1 and CPU upper
bound below 1 with all latency margins met to claim a joint gain
on a case. Report adverse and uncertain metrics separately.
Neither the initial screen nor this static confirmation can
qualify a release. Keep Go disabled.
