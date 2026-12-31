# Preserve file identity when the dedicated readers fill up

At sixteen clients, both Go variants in the matched Mac preflight
reached eight dedicated file workers. The earlier build sent 291 of
the 768 large requests including primes through its ordinary Starlette
fallback. That path opens by name after the response headers. It
lacks the dedicated reader's descriptor and file identity checks.
The older receipts describe immutable synthetic files. They provide
no assurance for a changing file. Leave the feature disabled.

## Design

Keep all original route checks, the 64 KiB to 16 MiB eligibility
range, the eight dedicated workers, the ordinary AnyIO thread pool
for overflow, and one requested chunk of at most 64 KiB at a time.
On overflow open a checked, non-following file descriptor for each
pull, verify the regular file's identity and size, read only at the
requested offset and close it in the same thread. Verify the identity
again before returning data. No pending I/O between pulls, read-ahead,
admission increases or unbounded queues. Account for a cancelled read
until its worker actually returns. Refuse to claim drain with any live
work. Only the opt-in private delivery lab can exercise this reader.
The ordinary application path and unqualified off-size responses
are unchanged.

Check output and headers under saturation, change and cancellation
at first, intermediate and final reads, exact lengths, interruption,
bounded work, slot reclamation and repeated drain. Stop on any
incorrect or incomplete work. If the checked reader cannot be used
safely, disable the experimental file worker. Do not select the
old unchecked branch for deployment.

## Matched cost test

Use a separate host run after the [Mac controls](2026-12-31-http3-mac-delivery-controls.md).
Freeze both engine archives, prove only the file worker differs and
use one binary for both treatments. Set the strict Go delivery trial
to two, serving HTTP/2 and HTTP/3 on loopback, without advertisement.
Use full response validation as in the parent design, the pinned
TLS clients, hybrid TLS on both hops, private mTLS, no
impairment and 16 clients. Compare against the earlier reader on
the same immutable fixture in disposable directories only.

Run a 32-request preflight for each case with 16 additional primes,
then 12 alternating paired blocks at 256 requests per case with
the same primes. In each arm use all six warm cases on H2 and H3.
Shuffle the cases together with 20261222 plus the block number.
Require both arms to exercise overflow, include every fallback and
late FIN in accounting and performance, and preserve any stopped
attempt separately. Verify all data, TLS and negotiated protocols,
leases, process CPU calibration, cleanup and the checked branch's
final counters. Compare 36,864 timed responses plus 2,304 primes.
Use the same paired bootstrap intervals as the scheduling screen.

Report the change in throughput, CPU per success, first-byte p95
and completion p95 in every case. A lower throughput bound below
0.95 or an upper bound above 1.10 on any cost merits review, even
when other cases improved. No p99 claim for this sample size. No
security check can be traded for performance or relaxed to obtain
a pass. No release qualification or activation.
