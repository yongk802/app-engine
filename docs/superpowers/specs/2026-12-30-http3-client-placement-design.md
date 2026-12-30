# Isolate dispatch in the matched upload comparison

The owner requested this follow-up to the [managed P04 study](../../transport/http3-p04-upload.md)
for atrium-yzhv0r.15. Use the previous 42 guests as a historical reference.
Keep the original delivery and latency rules. Report any observed improvement,
retain every loss and leave unresolved failures open. This experiment has
no P04 or release authority. Keep Go default-off and Atrium unchanged.

## Placement and evidence

Add a fifth guest CPU only for the named upload diagnostic with
`--isolate-client`. Keep one networkless, 6 GiB Linux arm64 guest
running at a time. Keep the reader, ss and sampler on vCPU 0, the
edge on 1, the managed application on 2 and the engine on 3. Start
the load generator on 4 before passing its workload. Record all
client thread masks at startup and audit all roles every second
during sustained load. Verify the real online CPUs, receipt, loader,
boot inputs and launch profile. Keep the 2 s maximum audit gap and
require every observed mask to match the five-CPU map. Reject shared
or missing samples. Keep legacy four-CPU validators intact and show
which topology they measure.

Changing the number of workers or waiting for queue space would change
the workload. Keep six short slots per lane and the 100 ms deadline.
A separate physical client would change networking and impairment.
Guest CPU separation removes direct competition on the guest run queue.
The hypervisor and physical host remain shared.

## Before interpretation

Use the [same order, number of pairs and statistical method](2026-12-29-http3-p04-upload.md).
Run the two 2+20 second preflights, control then fixed. Preserve a
failed preflight and diagnose before a new attempt. Then run two control
repeats and 20 ordered matched blocks, with 300 s warmup and 1,200 s
measurement per guest. Use the identical workload, one QUIC drop in
200 per direction, original observer in A and both readers in B.
Stop on an unexpected security, integrity, memory or queue violation.
Inspect any dispatch failure before continuing. A local miss, slow arm,
refusal or workload error stays in the results, without replacement.
Keep every original source digest, the sanitized reports and the
complete scrubbed guest archives for independent replay.

Compare measured offers and successful completions, including all outcomes
by phase. Require zero unexpected outcomes for clean delivery. Audit
all 36 old misses and any new misses by reconstructing each due time,
worker wake, active same-lane slots and in-flight phase. Use the original
timer context of one second before through 200 ms after wake. Count
independent requests as well as repeated slot observations. Report the
client's wake lag and queue occupancy even without misses. Use paired
nearest-rank worker p95 and due-to-finish sensitivity with whole-block
resampling. Distinguish an uncertain direction from parity. Report any
before/after change as an observation. These runs cannot prove that
guest placement caused a change across days.

## Implementation and rollback

Test selection, invalid combinations, startup and drift detection first.
Change only the private launcher, guest and lab load path. Pin the clean
measurement revision and verify both builds before collection. Reuse the
old timing, queue, memory, cancellation and protocol checks. Test the
independent archive and missed-dispatch scorer against the known losses
and negative fixtures. Recompute all published summaries from evidence.
Omit the new switch to restore the four-CPU layout. There is no runtime
configuration change.
