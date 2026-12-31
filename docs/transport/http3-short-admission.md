# Can a short request still use a busy client slot?

This is a load-generator diagnostic for App Engine. The old client
immediately discards a scheduled offer when all six short workers in
that lane are busy. The experimental client waits for a slot only until
the original offer time plus 100 ms. It records a local miss if its
dispatch deadline expires. It never moves the schedule, adds workers,
retries an attempt or changes server admission. Select the original
client to roll back. The Go edge and Alt-Svc remain off by default.

The [window estimate](../../scripts/http3-buffer-lab/short-slot-wait.md)
uses saved observations and cannot say how an additional request would
have changed the next offer. The [live protocol](../superpowers/specs/2026-12-30-http3-short-slot-live.md)
predeclares the order, pins, exposure and thresholds. Every count below
refers to a new guest. Preserve the [existing paired series](http3-p04-upload.md)
and all of its unsent offers.

## Short preflight

Both isolated Linux ARM64 guests used the fixed periodic reader, a separate
client vCPU and the same Go 1.27.5 edge from
`9589f65c40949a3ed2d305f96f1dba2dc4c067bd`. Each warmed for two seconds
and measured for 20 seconds. The fixture dropped every 200th datagram in
each direction. H2 and H3 each reached eight concurrent event streams.

| Client | All measured requests completed / offered | H2 short | H3 short | H2 uploads | H3 uploads | Busy observations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Control](../../benchmarks/results/2026-12-30-readiness/slot-smoke-control-1-summary.json.gz) | 729 / 729 | 200 / 200 | 200 / 200 | 4 / 4 | 4 / 4 | 0 |
| [Wait](../../benchmarks/results/2026-12-30-readiness/slot-smoke-wait-1-summary.json.gz) | 733 / 733 | 200 / 200 | 200 / 200 | 4 / 4 | 4 / 4 | 0 |

The total includes event streams. The number completed in a fixed
window varies. The scheduled short counts use the original due time
in the left-inclusive, right-exclusive measured window. The upload
cohort uses the established start-time rule. Four uploads per protocol
cannot support p95. No worker contention arose, so this preflight alone
cannot show a benefit from waiting. Neither preflight qualifies P04.

Use `.venv/bin/python -B -m pytest -q tests/test_http3_slot_evidence.py`
to check the retained compressed summaries. The checks pin the builds
and run digests and recount every short slot, including the adjacent
warm-up and boundary offers. Recomputing the original transport and
queue observations requires the private raw run or a fresh isolated
guest. Only the redacted summaries are included here.

## Sustained comparison with the same six workers

The two predeclared guests each warmed for 300 seconds and measured
1,200 seconds. Each passed all 1,501 placement checks. Both used the
fixed reader and the same 0.5% loss rule per direction. The
[control](../../benchmarks/results/2026-12-30-readiness/slot-sustained-control-1-summary.json.gz)
completed 43,621 of 43,622 measured requests. The
[wait variant](../../benchmarks/results/2026-12-30-readiness/slot-sustained-wait-1-summary.json.gz)
completed all 43,680 requests. Neither guest recorded a late wake
beyond the 100 ms cutoff, a late dispatch, a 502 or a corrupt success.

| Client | Protocol | Offered | Attempted | Completed | Busy | Worker p95 (ms) | Due to completion p95 (ms) | Due to completion p99.9 (ms) | Upload p95 (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Control | H2 | 12,000 | 12,000 | 12,000 | 0 | 19.570 | 21.765 | 331.275 | 113.322 |
| Control | H3 | 12,000 | 11,999 | 11,999 | 1 | 22.045 | 24.070 | 340.153 | 122.167 |
| Wait | H2 | 12,000 | 12,000 | 12,000 | 0 | 21.978 | 23.901 | 235.685 | 119.229 |
| Wait | H3 | 12,000 | 12,000 | 12,000 | 0 | 24.494 | 26.088 | 216.224 | 129.913 |

The short latency columns use successful requests only. Each upload cell
includes 240 completed uploads. Upload p95 increased 5.21% for H2 and
6.34% for H3. Short p95 also increased while p99.9 fell. One ordered
pair with different event-stream counts cannot establish a change in
the underlying latency distribution.

At 735.1 seconds into measurement the control woke 0.176 ms after the
H3 offer was due. All six other client workers were busy. Their response
end stamps fell 0.743, 0.808, 25.928, 213.531, 245.058 and 245.161 ms
after that due time. The missing offer never left the client. The maximum
nearby scheduling lateness was 128.718 ms on the engine loop, 23.501 ms
in the guest and 12.488 ms on the host. These clocks do not isolate why
the earlier workers remained busy. A response end can precede slot release.

**No request in the wait guest encountered a full lane.** At most three
earlier workers were visible at a wake. Therefore zero offers waited,
expired, were admitted after a wait or completed after a wait. This
comparison alone gives no evidence of a rescue. The original missed
offers remain in their respective denominators. Keep the change
experimental and separate from [the reader comparison](http3-isolated-client.md)
and managed P04.

## Controlled busy-worker check

The [in-memory experiment](../../benchmarks/results/2026-12-30-readiness/admission-window-ebec2a1.json)
used both real Go 1.27.5 client schedulers with a test RoundTripper.
It supplied a seventh offer against six workers. The first six
responses were free, held until about 40 ms after the seventh due
time, or held past its 100 ms deadline. Each case ran three times per
arm, reversing the order in the middle repetition.

| First response target | Control delivered | Wait client delivered | Seventh dispatches after deadline |
| --- | ---: | ---: | ---: |
| Open | 21 / 21 | 21 / 21 | 0 |
| +40 ms | 18 / 21 | 21 / 21 | 0 |
| +140 ms | 18 / 21 | 18 / 21 | 0 |

The three extra completions reached the transport at 41.354, 42.132
and 40.989 ms from their original due time. All six workers were
occupied at each held wake. Both schedulers preserved that ceiling.
At +140 ms the wait client expired locally and made zero late sends.
Across all cases the control delivered 57 of 63, and the variant 60
of 63. The controlled check demonstrates the mechanism. It lacks a
network, TLS, a real server and packet loss. Never add these successes
to the live series or subtract them from historical misses.

To reproduce, use a clean `ebec2a113930efaf0e04eec05314854d4bfe1626`
with the cached Go 1.27.5 SDK. Run
`.venv/bin/python -B scripts/http3-buffer-lab/check_admission_window.py --repetitions 3`.
The [offline checks](../../tests/test_http3_slot_evidence.py) also
verify offer order, actual transport entry, body consumption and
closure, peak workers and expiration. The standard client remains
the control and rollback path.
