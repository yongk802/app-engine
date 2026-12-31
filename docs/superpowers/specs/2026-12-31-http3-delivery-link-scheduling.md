# Screen edge scheduling under delayed delivery

The [first delayed comparison](../../transport/http3-delivery-path.md)
found both user and system CPU at the Go edge above the full
incumbent allowance for each 1 MiB file. Check whether reducing
parallelism cuts enough scheduling and wake-up work to matter on
this path. The [Mac experiment](../../transport/http3-delivery-scheduling.md)
found a first-data latency penalty at one logical processor. Retain
that result even if different behavior appears here.

## Scope and controls

This is a private diagnostic, with Go, UDP and advertisement off
by default. Keep the [existing design](2026-12-31-http3-delivery-path.md),
including its count-only preflight, isolated shaper, thresholds,
time limits, two seeds, cell order, workload checks, hybrid policy,
bounded private reuse and checked files. No retry or profile switch
on failure. No change to any release gate or running application.

Opt in with `--scheduler` on the existing
[runner](../../../scripts/run_http3_delivery_path.py).
Use the distinct scheduler schema. The balanced rotation now
covers these four variants in the base order below.

1. Reference nginx H2, with its original configuration.
2. Reference Caddy H3 with `GOMAXPROCS=1` only in its own environment.
   Require positive confirmation from the pinned Caddy binary.
3. Go H3 delivery candidate with automatic scheduling. Require
   an initial and final value of two logical processors.
4. Identical Go H3 candidate selecting one logical processor.
   Require the automatic value to be two and the selected and
   final values to be one.

Use the existing `appengine_schedtrial` tag and only its
`auto` and `1` linker settings for the two Go edges. No audit
profiling, new service switch, CPU quota or affinity change.
The load generator keeps two separate CPUs. Every guest must
release the server and all private leases. The shaper must
restore the original private namespace and both measured loss
rates must remain below 1% in every arm. Do not infer the
number of operating system threads from GOMAXPROCS.

## Stop rules and analysis

Run the two 32-request probes with four additional primes per
case. The 32-second maximum applies to both cases together for
each arm. Only launch the 16 matched 200-request blocks on the
same verified preflight and revision when both conditions hold.

* At least one seed shows file CPU per success at least 10% below
  automatic Go or no more than 10% above the full nginx stack.
* Neither case shows the same adverse result against automatic Go
  on both seeds. Adverse means a rate below 90% of automatic or
  CPU, first data p50 or completion p50 above 110% of automatic.

The [validator](../../../scripts/http3_delivery_path.py) applies
these rules before any timing launch. They only decide whether
more data would be useful. Record any stopped preflight without
promoting it to a timing result. Do not pool preflight with timing.

For a full run retain the earlier paired estimand, pointwise 95%
intervals, per-seed medians, separate CPU, loss and latency
accounting. Report the candidate against each control. Assess
file CPU in user and system time separately, using the same
two-tick sensitivity check. Require a lower throughput interval
bound above 1, upper CPU bound below 1, and all four latency upper
bounds at most 1.10 on both workloads to call a joint gain against
a particular control. Report rates whose lower bound falls below
0.95 and CPU or latency bounds exceeding 1.10. No cross-study
pairing or extrapolation to other clients, links or platforms.
