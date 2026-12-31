# Avoid bypassing the checked queue under sustained file pressure

The [immediate dispatch study](2026-12-31-http3-overflow-ready.md)
still showed high completion p95 for HTTP/2 despite quicker first
data. At 16 clients the latest checked branch served only 2,083 of
13,056 large transfers. The ordinary arm used overflow for 2,760.
A request admitted after a dedicated worker finishes can overtake
an older transfer using the shared queue. Counts do not establish
that this causes the latency. Test an admission change.

When eight or more transfers are outstanding, keep new work on the
same FIFO for as long as there is shared capacity and the shared
workers are making progress. Older dedicated readers finish normally.
Avoid indefinite preference for one class of new arrival. Keep the
original dedicated path at lower concurrency and as reserve when
the shared limit is reached or both shared pool workers have gone
5 ms without progress. Reassess on admission without any wait or
additional timer. Never migrate a live stream. No new buffering,
worker, token or file operation. Verify 64 total admissions still
work and test a pair of blocked reads. This controls the order of
new admissions. It gives no per-identity fairness or storage deadline
guarantee.

Run the [balanced three-arm design](2026-12-31-http3-queued-overflow.md)
against ordinary reads and the previous immediate scheduler at
`84ab90d7282ced4bcf244adb2ecb2209c95f053d`. Use the same
12 blocks, 16 clients, 256 per case, probes, controls, checks and
reporting. Require less H2 completion p95 in both large cases
with the entire paired interval below 1 against the previous
scheduler. Require rate lower bound 0.95 or above and CPU and
p95 upper bounds 1.10 or below against ordinary. Include all
four metrics and all cases against both controls plus the paired
controls. Keep all earlier comparisons and retain Go default off.
