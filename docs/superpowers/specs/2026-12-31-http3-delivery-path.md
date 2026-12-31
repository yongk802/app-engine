# Measure the delivery changes with a delayed and lossy path

The fast local comparisons leave a central question open. Are the two
optimizations still useful on an impaired link? Restrict this diagnostic
to the existing disposable, networkless ARM64 Linux lab. Keep Go off.
Do not change any readiness gate. The owner's ceiling excludes the
original 1% treatment.

## Controls and limits

Use identical synthetic data, one disposable authority per series,
the frozen reference and the same offline Go client and toolchain for
all four arms. Assign nginx over H2 and Caddy over H3 to reference
Uvicorn. Compare the corrected stock Go H3 binary to the combined
candidate with large-response batching, bounded private connection
leases, the narrow metadata lease and checked file workers. Both Go
arms keep mandatory private mTLS and hybrid-only policy. Keep normal
Go parallelism on the same two guest CPUs. No special Mac setting.
Use two other CPUs for the client. The earlier control stacks retain
their plaintext private hop. Require the normal client checks on
TLS, protocol, connection lifecycle, exact body and EOF.

Each arm gets a fresh unprivileged app container, using a read-only
image with no external networking, host mounts or published ports.
Use only the existing [shaper](../../../scripts/http3_mixed_shape.py)
in the app container's private network namespace. Verify its identity
and require that it restores the original settings and exits. Use
the original paired seeds 20261222 and 20261224. Apply delay and
loss to TCP or UDP traffic on the assigned frontend port, in both
directions. Require MTU 1500, 25 ms each way, 0.5% configured loss
in each direction and the existing offload policy. These link
settings also change loopback packetization for the private hop.
Check both measured percentages separately for every arm including
warm-ups. Stop and save the attempt if either reaches 1%, if
any work fails or if ownership, resource accounting, controls,
response verification, measurements or cleanup cannot be proven.
Keep the shaper's independent 260-second deadline. No retries,
public advertisement, application credentials or user data.

## Sampling and interpretation

Use four parallel clients with a separate warm front connection
each. In each arm run two cells, a 1 MiB file and the small engine
metadata response. Each cell primes all four connections before
timing. Use two preflight blocks of 32 per cell, one per seed, to
check feasibility and repeatability. Pin the complete verified
preflight before timing. Use the same build tags in both series.
Abort if the slowest arm's driver time in preflight exceeds 32
seconds. The 200-request timing cells must fit the unmodified
shaper window with headroom. A redesign requires a new registration.

Use 16 paired timing blocks and 200 requests per cell. Rotate the
four treatments in a Williams design, balancing both seeds and
both case orders for each rotation. This gives 25,600 timed
requests and 512 separate primes. Keep both seeds separate in
the report as a sensitivity check. They do not represent 16
independent network profiles. Loss is stochastic at packet level
and matching seeds do not match the lost application bytes across
different wire protocols.

Use paired median ratios and pointwise 95% bootstrap intervals
with seed 20261222 and 10,000 draws. Compare the candidate against
each baseline and the baselines against one another. Report rate,
CPU per success in each server process and overall, first body data
and completion p50 and p95, lease use, loss and any throttling.
Do not estimate p99 from 200 responses. Report any throughput lower
bound below 0.95 or cost upper bound above 1.10. A gain against
a particular stack requires throughput lower bound above 1, CPU
upper bound below 1 and no latency upper bound above 1.10 on both
cases. Never pool metadata with files, substitute for managed mixed
load or extrapolate to actual devices or a release.

## Count-only diagnostic preflight

The [first run](../../../benchmarks/results/http3-static-delivery/linux-delivery-path-probe-stopped-1/block-01.json.gz)
at `113b1556c13e73b8adc492b92a9de8c8a565baa1` stopped at the
first nginx control. All four file primes and 32 files completed.
One of the next four metadata primes returned HTTP 502, so the
client issued zero timed metadata requests. Setup and teardown
completed, which explains the original arm's PASS label. Only the
block's stopped status controls eligibility. Neither these samples
nor a subsequent rerun can convert this first attempt to a pass.
There is no evidence of a particular cause.

Register v2 as a fresh diagnostic preflight under the exact same
schedule, process configuration, time budget, seeds and traffic.
Require all the same checks before timing. Stop at the first
failed cell. Also mark an arm failed if the guest exited normally
but validation failed. After both timers and restoration, count
fixed error strings in the anonymous process logs. Export only
nonnegative integer counts. Reject a truncated or oversized read,
missing, unexpected or nonzero counts. No requests are retried.
If this produces another stop, preserve it separately. A successful
pair authorizes only the registered diagnostic comparison.
