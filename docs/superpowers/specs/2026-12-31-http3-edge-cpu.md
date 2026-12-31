# Investigate the remaining CPU cost of delayed H3 delivery

The [single-processor study](../../transport/http3-delivery-link-scheduling.md)
left 2.692 times the nginx stack CPU cost per file. The Go edge
dominated the gap. Even its user time exceeded the full allowance.
Caddy was close to native Go. Check the packet path before further
changes to the reader, TLS policy or application code.

## Hypotheses

* UDP writes might seldom contain multiple packets even when the
  provider can request segmentation. Count calls with the actual
  UDP_SEGMENT control message separately from calls with several
  datagrams. Do not equate an interface setting with sender behavior.
* Inspect the single-processor edge on this link. Measure CPU stack
  overlap with QUIC send and receive, I/O, runtime scheduling,
  packet protection, private reads, TLS and response delivery.
  A profile is an attribution tool. Avoid adding inclusive costs.
* Use Go profile-guided optimization (PGO) as a controlled compiler
  intervention. It could save user CPU on frequent code paths
  without changing a single security or buffering setting. It will
  not make kernel time disappear. Test independently of profiling.

## Sequence

Use the [same two seeds and settings](2026-12-31-http3-delivery-link-scheduling.md)
on the networkless ARM64 Linux lab with four warm clients, a 1 MiB
file and 39-byte engine metadata. Keep the same engine archives,
one logical Go processor, TLS 1.3, hybrid-required private mTLS,
bounded workers and leases, payload and protocol checks. Keep the
32 s preflight cap, independent 260 s shaper deadline, cleanup
and measured loss strictly below 1% in each direction of each arm.
Stop and retain an incomplete series on any error. No retries,
new public services, activation, production or Atrium change.

1. Two socket probes of 32 requests per cell, then two independent
   CPU observations of 200 per cell. Include the usual four warm-ups
   per cell. Only the private socket test executable counts writes.
   The CPU executable uses the ordinary UDP implementation. The
   measurements include startup and shutdown. Neither test
   executable participates in timed comparisons. Require at least
   100 CPU samples per profile and at least 90% recognized stacks.
   Reduce profiles to integer histograms and digests. Merge the two
   profiles only in private scratch for compilation, then discard
   the original profiles and merged file. No debugging listener.
2. Build the same uninstrumented single-processor edge with and
   without the merged PGO input. Verify every binary hash and retain
   the same client, environment, certificate, shaper and Go flags
   apart from PGO. Run both 32-request preflights with matched
   single-processor Caddy H3 and reference nginx H2.
3. Use the first eight balanced four-way blocks of the previous
   scheduler design with the PGO candidate in the former automatic
   slot. Then use four additional paired native blocks, balanced
   by order and seed. Each arm has 200 requests per cell and
   four primes per cell. This yields 16,000 timed requests and
   320 separate primes. Use only matched blocks for each estimate.
   Never mix the profiling or preflight observations into timing.
   A stopped series is not a completed comparison.

## Interpretation

Use paired medians and pointwise 95% percentile bootstrap intervals
with 10,000 draws and seed 20261222. Report rate, total, edge and
engine CPU per success, first data and completion p50 and p95
separately by workload. No p99 from 200 samples. Require an upper
CPU bound below 1 with a rate lower bound at least 0.95 and every
latency upper bound at most 1.10 against unoptimized Go on both
workloads for a CPU saving inside existing safety margins. Disclose
any estimated latency increases or rate decreases even inside these
margins. Check whether the file advantage against nginx remains
and report both proxy comparisons. Use the original stricter joint
gain condition for release discussions. This is a diagnostic on
one guest with repeated network seeds. No release credit or change
to defaults. Roll back by omitting the experimental build inputs.

## Observer startup correction

At `363a6bcf4cd7506dcf6f3121574bcbf25af437a2` the first
[socket probe](../../../benchmarks/results/http3-static-delivery/linux-edge-cpu-stopped-1/block-01.json.gz)
exited before traffic or shaping. The test executable used
`main` in the linker options. In a test build the target variables
belong to `app-engine-http3-edge`. Recompiling both ways and
checking the symbol table confirmed the missing string definitions.
Require those definitions before launch, including a check that
the timed build has no test observer. The schedule, measurements,
stop rule and thresholds stay unchanged. Retain the failed launch
separately and begin the entire series on the corrected revision.
