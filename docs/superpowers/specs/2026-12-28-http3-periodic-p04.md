# Periodic P04 measurement in the private guest

Follow up [the independent survey](2026-12-27-http3-queue-survey.md)
on atrium-yzhv0r.15. Keep the [limits](../../transport/acceptance-gates.v1.json),
transport, listener policy, application contract and security profile
unchanged. Use networkless disposable guests. Go remains off by default.

## Questions and controls

The original sustained run yielded zero stable private backlog samples.
The later survey saw simultaneous backlog in all six windows, mostly on
activity triggers. Replay the original failed observations. Measure time
in each phase, count changes in each domain and compare the responder
versions with the extra live table copy taken before the kernel read.
A moving scan cannot prove a violation or the absence of backlog.

Profile the cost of the observer on identical deterministic updates.
Reduce work while retaining every registered mutation, cross-role charge
peak, per-owner and aggregate peak, version, turnover, fresh selector
read, independent quarter-second report, pre/post socket conservation
check and terminal drain. Cross-check the optimized table against the
original path after each operation. Reject stale or partial writes.
Measure the cost of short requests and server CPU on the guest. Expect
a reduction relative to original tracking. Report increases too.
No new performance tolerance or release exception is introduced.

## Fixed periodic test

Keep the old periodic checks, single-socket checks and historical
evidence intact. Add a separately identified periodic reader on CPU 0
using the calibrated full-namespace diagnostic, with a fresh file
description and no activity trigger. Validate each complete observation
using the existing whole-system checks. Include managed changes. Reject
missing, contended, racing, invalid and changing observations as witnesses.
Retain failed reads, time gaps, counterexamples and skipped ticks. Never
pause client, adapter, application or provider work to obtain a sample.

Schedule by absolute monotonic time every 20,291,667 ns. Twenty-four
ticks span approximately the previous 487 ms sleep. This bounds the
full run below 120,000 dumps while supporting a cadence comparison
across **all** 24 phase offsets. No best-phase selection. Preserve the
64 MiB compressed limit. Compare actual short brackets with an outer
revision read at least 3 ms earlier and another at least 3 ms later.
Hold no measurement lock during waits, kernel calls, decoding or output.
Use the same kernel bytes for both tests. Mark unavailable outer reads
separately. A revision change disproves stability across the wider
interval. The experiment does not emulate the scheduling or precise
socket order of the original reader.

Require the existing coverage, validity, nonempty private unread or unsent
bytes with simultaneous activity in each of six five-minute windows
and at least one fully paired observation. Also require these witnesses
with all live hops and outside the exact socket callback queries. Show
±1 and ±5 ms sensitivity. Apply the same budget, capacity, delivery,
cancellation, cleanup, loss, memory growth and load checks to each run.
Keep the original periodic verdict, fixed-cadence verdict and full
release status separate. Never pool trials to fill missing intervals.

## Sequence

Use a single clean build with optional measurement switches. Run short
preflights first. Run five separate sustained guests with 300 s warm-up,
1,800 s measured, 5 s resource samples, 16 requests per identity and
one injected drop in 200 packets each way. Compare the control without
mutation tracking, original tracking, optimized tracking, optimized
tracking with the fixed reader, and original tracking with the fixed
reader. Reverse tracking order in the pair with the extra reader.
This provides two within-profile comparisons. Sequential trials share
physical hardware and cannot bound all host variation.

Reconcile raw evidence independently and publish sanitized files,
digests, reproducible replay and an explicit list of gaps. Preserve
any failed attempts. Revert by omitting the opt-in periodic and fast
switches. Omit all queue study switches to return to the control.
No deployment, changes to Atrium or promotion of the Go lab.


## Control follow-up recorded before the second full run

The first control refused one short HTTP/3 offer locally at 278 s
of warm-up. All 65,673 measured offers succeeded. Retain the failed
control and repeat that profile with identical input and limits.
Do the same for a pre-dispatch failure in another profile. Keep the
first comparisons available, include separate comparisons with the
repeats and report every failure. The original whole-socket verdict
is unchanged. Never combine coverage between repetitions. Inspect
the concurrent client slots and the recorded scheduling and service
intervals at each miss. A pre-dispatch refusal fails the complete
offer check even though it has no handshake to evaluate.
