# Measure a single healthy queue with a second worker for stalls

[Shared admission](2026-12-31-http3-overflow-fair.md) restored
HTTP/2 completion p95 under sustained pressure. Its file throughput
was below ordinary. Check whether using one worker during progress
reduces the CPU and scheduling cost now that the checked queue
carries much more of the load.

Keep the same checked admission policy, operation, queue,
independent file descriptors and cancellation accounting. Dispatch
one pool task per burst, releasing it at once on empty or after 56
operations. Check for a stall every 5 ms while work is queued.
Permit the second worker only on other pending operations when the
first has made no progress. Keep spare dedicated slots available
for new admissions if both are stalled. Retain the same first,
intermediate and last read checks. Test all queue, cancellation
and pressure invariants including prompt progress on a blocked file.

Use the same [paired design](2026-12-31-http3-queued-overflow.md)
with ordinary, previous parallel admission
(`f79c0f1de8f13d52d922a2658b324b748de47667`) and conditional
second worker. Twelve balanced blocks, 16 clients, H2 and H3 with
256 observations per warm case. Require every request, prime and
resource check. Preserve every stopped run. Require CPU and first
and final p95 upper bounds at most 1.10, and throughput lower
bounds at least 0.95 against ordinary. Look for higher large H2
throughput and lower CPU than parallel admission with the full
interval favoring the improvement. Keep Go off. Any candidate
needs confirmation before a positive release claim.
