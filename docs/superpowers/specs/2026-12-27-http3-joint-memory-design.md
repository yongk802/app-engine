# Simultaneous buffers and sustained memory in the isolated transport lab

This follows the [eager producer study](../../transport/http3-producer-queues.md).
Apply the [frozen gates](../../transport/acceptance-gates.v1.json) without
changing the ordinary server, private TLS policy or deployment. Keep
unrelated traffic off the lab namespace. The new observer must require
an explicit build and a private directory created by this verifier.

## Measurement

In the same isolated Linux VM, collect a before group from the Go edge,
Python engine and managed fixture. Wait for every reply. Sample Linux TCP
and UDP sockets by hop with the existing observer. Then request a fresh
after group. Use a monotonic coordinator clock and record the total bracket
and kernel scan times. Use local datagrams in a disposable private directory.
Send only a sequence number as the query. No keys, session names, tokens,
request headers or body content in the output. Keep any association keys
in memory and persist only anonymous sizes and counters.

A stable reading requires unchanged non-resetting mutation counters AND
identical queue levels across the scan. Equal endpoints alone are insufficient.
Retain moving samples, gap information and missed reads. Distinguish
cross-process coherence from a perfectly atomic kernel snapshot. Linux
reports sockets sequentially. Do not suspend the workload. Do not add
independent high water marks to claim a simultaneous measurement.

Observe uploads awaiting credit, private responses awaiting credit, response
copy occupancy, ingress, H2 DATA, QUIC STREAM retention, datagram queues,
both TLS providers and kernel queues. During paired pressure account for
the pipe and the eager application argument separately. Treat credit as a
logical liability that may still cover data being copied. Separate payload,
connection wire data, socket allocation and application memory. Separate
overlapping aliases, including handler vs scheduler, QUIC pending vs copy,
TCP unsent vs unacknowledged, and multiple views of each private hop.
Preserve the existing reservation and counterexample checks of 256 KiB per
exchange and 16 MiB adapter-wide. One sampled lower bound can disprove a
limit. A collection of small samples alone cannot establish a hard cap.

## Order and acceptance

Run a short paired pressure and workload check first. Require actual signed
H2/H3, hybrid TLS, dedicated MCP preflight, per-identity capacity, cancellation,
digest, overload, release and drain evidence. Require stable active pressure
and evidence of nonzero occupancy at each measured layer. Keep the inline
3 MiB per call counterexample distinct from the pipe and ordinary workload.
Retain a run without the joint observer. Failed attempts remain identifiable.

Then measure the same clean build in the fixed managed profile without
the eager probes changing the sustained mix. Each of the two identities
offers eight replacement SSE streams, ten short requests per second and a
1 MiB upload every five seconds. Inject loss every 200th QUIC datagram per
direction. Retain 300 seconds warm-up, 1,800 seconds measurement and
five-second process samples. Compare the first and last five-minute median
RSS for the engine, edge, application, nginx and their sample-wise sum.
Allow growth of at most the larger of 10 MiB and 5% of that initial median.
Require coverage, resource and task reclamation, measured offers, correct
responses, no unexpected errors and the existing independent provider and
socket checks. Validate the whole run, including gaps, moving intervals and
counter resets. Do not infer anything about opaque allocations, arbitrary
producers, concurrent outer MCP traffic or an untested deployment.

Save compressed raw samples and an offline replay with hashes. Removing the
profile, probe helpers and joint build option restores the earlier lab.

## Fixed follow-up for scheduling failures

The first sustained attempt hit the client pending limit on both protocols
during warm-up. Keep this attempt through drain. Before looking at measured
outcomes, specify two further 35-minute runs on those same binaries.
Use the existing candidate profile once with joint sampling disabled and
then repeat the original joint profile once. Keep the same offer rates,
client caps, credit policy, transport, impairment and gate thresholds.
Preserve the outcome of each trial independently. No success in a later
trial can erase a scheduling or application failure in an earlier one.

All runs retain the independent VM heartbeat. Supplement it with aggregate
macOS paging and load samples. These began partway through the initial
warm-up. They cannot explain earlier stalls, attribute activity to any
particular host process, or establish causality. Keep them outside the
container and outside the RSS gate. Report the coverage actually available.
