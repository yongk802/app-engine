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
