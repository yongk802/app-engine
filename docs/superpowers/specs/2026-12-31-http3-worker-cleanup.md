# Static worker cleanup investigation

The [first full-stack probe](../../../benchmarks/results/http3-static-delivery/worker-stop-1/)
at `3a4e73b` stopped in the fresh worker arm. All 512 measured requests
and 32 primes passed their body checks. The warm worker arm admitted
and completed all 72 reads. The final worker snapshot failed the
zero active, zero failed or zero fallback check. Validation occurred
before retaining the individual field values. The precise cause of
that run remains unverified. No timings were taken.

Repeat only the original [metered probe](2026-12-31-http3-demand-delivery.md)
with numeric worker counters retained even when they fail validation.
Distinguish an interrupted worker after the last full-sized chunk and
before an explicit EOF from a transfer interrupted at the terminal
send. All of these count as failures. The candidate must still finish
every admitted transfer, verify all bytes and release every resource.
Do not weaken the gate or start a performance run on a failed probe.
Keep all attempts.
