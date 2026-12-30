# Diagnostic host context for missed short requests

This follow-up is exploratory. The first isolated control produced 47
local misses while the Mac reported a one-minute load average of 73 to 93.
No change to the registered [placement comparison](2026-12-30-http3-client-placement-design.md)
or its delivery rule is authorized.

Use all archived short schedules in both 42-guest comparisons. Verify the
original source and file digests. Use the measured window and due timestamps
already verified by the short-dispatch scorer. Validate each guest wall clock
against its monotonic samples before aligning it with the host timestamps.
Keep a request unclassified if time alignment is uncertain. Compare the host
load at the last completed sample before the target with the host's 16 logical
CPUs. Use bins below 16, 16 to below 32, 32 to below 64, and 64 or more.
Report scheduled offers and both miss types by bin and placement. Compute
the same bins for the following sample as a sensitivity check. Report stale
samples and clock discontinuities separately. Keep warmup, drain, protocol
verification and resource failures visible in the primary study.

Mac load averages are smoothed system-wide measurements. They cannot prove
which component waited or why. Adjacent events and the two protocol lanes
share placement, clock and load. Do not infer independent replicates, assume
an exclusive host or exclude an arm on load. The new context cannot pass a
gate, override a failure, or be used to issue a replacement request.

The guest heartbeat exposes wall time and monotonic time. Accept an offset
range up to 10 ms, strictly ordered observations and start and end coverage
within 15 seconds of the Mac series. Map target time with the median guest
offset. Use only host samples with a read duration at most one second and a
gap from target at most 15 seconds. Classify the nearest previous completed
and next unstarted sample independently. Require the same bin for target
shifts of ±1 second before treating the association as stable. This is a
sensitivity check on wall-clock alignment. It provides no bound on the
clock error. Report both central and shift-stable counts for every bin.
