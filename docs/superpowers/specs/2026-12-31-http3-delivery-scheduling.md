# Does lower Go parallelism save CPU without slowing delivery?

The [CPU profiles](../../transport/http3-delivery-cost.md) suggested
substantial scheduler activity on large H2 and H3 responses. That
category overlaps necessary network work. Measure the net result of
changing only the Go edge scheduler. Fewer active Go workers may
increase head-of-line delay, especially for H3. Preserve losses,
including the effect on small requests.

## Boundaries

Use the same M4 Max, pinned Python and Go 1.27.5, quic-go 0.67.0,
four clients, worker and strict private delivery candidate. Keep
TLS 1.3 with X25519MLKEM768, private mTLS, per-client leases,
no replay, the first-read deadline, admission limits and all buffer
limits fixed. Run on IPv4 loopback with zero added loss and an
unadvertised H3 listener alongside H1 and H2. Use the pinned
conventional and H3-capable clients on their respective protocols.
Never expose a public port or change the default server. Omit the
trial build tag and linker option to remove the experiment.

Use four uninstrumented `appengine_schedtrial` builds. Compare the
automatic control with `GOMAXPROCS` limits 1, 2 and 4. Launch each
arm with a clean fixture and a new edge and engine. Share temporary
test certificates within a matched block only. No process may
inherit a new environment variable. Set the option at link time.
Verify the edge actually starts at the host default 16, uses its
assigned setting and exits with that setting. No profile, expensive
write metrics, startup or shutdown work in timing. Measure server CPU
on both processes per successful response. Keep driver CPU separate.

## Run order and stopping

Run package validation at parallelism 1, 2, 4 and 16 including
identity boundaries, cancellation, slow consumers, resource limits,
TLS rejection and bounded drain. Include race checks. Then run warm
and fresh preflight blocks of 32 requests each per arm, protocol and
workload (engine identity, 1 MiB JSON and 1 MiB file). Each warm cell
uses four additional client primes. Check actual wire protocol and
TLS group, reuse, all bytes, completion, private lease counts,
worker cleanup, CPU calibration and listener release. No fresh-only
block may reuse a lease. Account for late FIN fallback separately.

For timing, rotate the four arms in Williams order 0, 1, 3, 2,
shifting by one each block for 12 blocks. Use all nine warm cases
and fresh metadata on all three protocols. Shuffle these twelve
cases once per block with seed 20261222 plus the one-based block
number. Use the same shuffle within each arm. At 256 responses per
case this requires 147,456 timed responses plus 1,728 primes, after
2,304 probes and 144 probe primes. Stop on failed work or accounting,
drift, or cleanup failure. Preserve incomplete attempts separately.
Do not replace slow cells or discard outliers.

## Interpretation

Compare each cap to automatic within each case. Compute the median
of paired block ratios and pointwise 95% percentile intervals
(10,000 draws, seed 20261222). Report throughput, combined server
CPU per success, first byte p95 and completion p95. A 256-response
cell cannot justify p99. Show each workload individually. Keep the
engine and edge CPU split available. These exploratory comparisons
provide no simultaneous confidence guarantee.

The primary signal is a CPU upper ratio below 1 in **all four**
large H2/H3 cases. For an unrestricted follow-up also require the
throughput lower ratio at least 0.95 and CPU and both p95 upper ratios
at most 1.10 in every case. Report any significant degradation even
within those tolerances. A narrow improvement can justify only a
separate, explicitly scoped experiment. Before recommending a change
require independent confirmation with matched controls, larger cells
and concurrency, and cancellation and drain under load. No result
here qualifies the release, changes the frozen gates or authorizes
activation. Keep the default path and Atrium untouched.

## Independent active stream checks

After the delivery screen, use a separately linked diagnostic build
at each of the four settings for the existing synthetic managed
cancellation and active drain fixtures. Enable diagnostics only in
these checks, leave advertisement off and retain the private hybrid
profile, file worker and all admission limits. Verify the reported
parallelism, leases, workers, TCP and UDP release after every launch.
The managed fixture has no eligible static or identity transfers.
Opening a file worker or taking a private lease for those managed
requests is a failure.

Run H1, H2 and H3 at each setting in every round. On each protocol,
verify cancellation during independent sibling activity over five
blocks of 40 operations for 200 observations per setting. Rotate
the settings with the four-arm schedule starting at its first row.
Rotate the protocol order each round. Keep the original checks for
propagation, sibling continuity, the same child before release and
verified fresh connection after an intentional refusal. Retain the
100 ms loopback p95 bound on the receipt upper limit, two seconds
for reconnection and ten seconds for the work and cleanup in each
block. Also run one shutdown per protocol and setting with a live
24-event SSE stream, its lease held, and verify every event through
the final byte under the original five-second drain and ten-second
cleanup limits. Stop and retain incomplete or failing observations.
No added impairment. No concurrent timed campaigns.

This checks functional and time bounds on the managed fixture. It
cannot by itself establish latency equivalence, cancellation during
large static transfers, or compliance on a production build. Verify
the ordinary and race suites separately. No gate or default changes.
