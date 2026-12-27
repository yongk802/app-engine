# Client scheduling and transport time in the P04 lab

This continues the [joint memory study](../../transport/http3-joint-memory.md)
at 1b19654 and its approved follow-up in atrium-yzhv0r.15. Work only in
the existing networkless deployment image. Preserve the frozen gates,
the application, the ordinary Go build, the identity policy and the
authenticated MCP preflight. Do not change the host or other containers.

## Questions

The Go generator has six pending short slots and one upload slot per
lane. It offers one short every 100 ms and one upload every five seconds.
Late wake-ups and full slots are separate pre-dispatch outcomes. Rebuild
the lower bound on occupied slots from all recorded worker lifetimes
at the actual decision time, including calls started before a window.
A worker owns its slot longer than the interval recorded in the trace.
The old telemetry cannot identify which part of an outstanding call
took time. Retain all 973 measured misses and 486 warm-up misses.

For the new run timestamp due time, wake, start, client send, edge
entry, fresh backhaul TLS start and finish, ASGI entry, managed HTTPX
call and return, response start, edge response, client headers and
completion. Use one Linux monotonic clock. A timing field on synthetic
short and upload responses carries only numbers. Install the hooks only
in the private observer build and enrolled lab. Do not change a route,
the body, the offered mix or admission. Measure the cost of the probe
with the header disabled. Report overlapping scheduler observations
separately from the disjoint request phases. A TLS or client span also
includes scheduling and peer work. Do not label it pure network time.

Collect independent Linux and macOS timer wake-ups, engine loop delay
and Linux runnable and CPU counters. Calibrate clocks around each trial.
Report gaps, uncertainty, actual thread placement and failures. An
engine waiting for CPU, a late event loop and a delayed guest are
different observations. Never subtract an unrelated CPU counter from
a request latency or infer the physical host's scheduling decisions
from an aggregate guest counter.

## Descriptive thresholds

Before the long series, define a slow short as at least 600 ms from
worker start to finish and a slow upload as at least five seconds.
These follow from slot count times offer interval. They are diagnostics,
not changes to a gate. Compare complete one-second bins containing
measured misses to the other bins. Show guest and host timer lateness
and loop lateness of at least 20 ms and main-thread runnable wait of
at least 50 ms per second as separate indicators. Use the same bins
for each indicator, report uncovered bins, and include a neighboring
second when describing delay associations separately. Host alignment
uses bracketing clock samples and interpolation, with no assumption
that this bounds drift between samples. Keep the earlier five-second
resource series separately for comparisons to the original run.

## Fixed sequence

Check the instrumentation in short trials before measured trials.
Hold all client slots, rates, request timeouts, private credits, buffers,
admission, receiver windows, every-200th QUIC datagram loss in both
directions, and five-second resource cadence fixed. Retain the existing
joint observer and a five-minute warm-up plus 30 minutes of mixed load.
Run the same binaries serially in this order.

| Trial | Placement | Response timing |
| --- | --- | --- |
| shared-1 | All four virtual CPUs shared | On |
| split-1 | Engine on CPU 3, load generator, edge and fixture on 0–2 | On |
| split-2 | Same split | On |
| shared-2 | Same shared | On |
| wire | Same shared | Off |

The split is a lab-only scheduling comparison. Preserve four Go execution
slots in each diagnostic. It cannot reserve a physical core. Report
timings per lane and operation, high-latency phases, observed misses,
RSS windows, real impairment, pressure, cleanup, and the off control.
Do not pool away a failed run or extend the series to select a passing
result. Keep incomplete diagnostics identifiable. Require a byte-for-byte
offline replay, independent counts and clean teardown. Removing the
extra build flag and lab profile restores the previous observer.
Go remains off by default. No deployment or product acceptance follows.

## Separate private-socket diagnostic

The corrected short checks showed a roughly 40 ms median gap from the
start of the ASGI body send to the edge reading data on both lanes.
The engine's private sockets had TCP_NODELAY off and usually had
unsent data immediately after that send. After the fixed series, run
one separate shared-CPU diagnostic with five seconds of warm-up and
120 seconds of observation. Compare two responses in each successive
pair of eligible /short starts at the engine, using a seeded coin
(Python Random, seed 20261227) to choose which one gets TCP_NODELAY.
Use only fresh private connections with the option initially off.
Preserve uploads, streams, scheduling, real loss, service limits and
all public-facing behavior. Leave the setting unchanged outside this
isolated experiment. Verify assignment against the observed socket
state. Discard neither member from outcome counts. Show complete pairs
in the measured window, their time separation, differences in elapsed
time, per-lane distributions and the fraction with unsent bytes.
Header delivery and the first managed body chunk are separate controls.

This diagnostic can isolate a socket contribution. It cannot establish
the exact ACK sequence or qualify a production change. Retain the
registered series and rollback unchanged, irrespective of this outcome.

## Independent sustained follow-up

The short socket diagnostic completed 1,200 measured response pairs.
The median within-pair difference in worker duration was 39.587 ms.
After observing that result, run **one** separate five-minute warm-up
and 30-minute paired experiment under the identical service, placement
(shared), admission, concurrency, loss and sampling policy. Use the
same assignment sequence and leave every operational setting untouched.
Keep its verdict separate. Do not use it to recast the five-run result,
which failed on measured traffic and also had a failed H2 preflight.

Report the number of complete and unmatched observations, offers by
phase, paired timing differences, deadline coincidence, first-body
latency, queue activity, cleanup and RSS. Verify the seeded assignment
even when a miss leaves an odd number of eligible starts. The contrast
is conditional on responses reaching headers and cannot recover a
request that never acquired a slot. It is no proof of an all-enabled
configuration or a production recommendation.
