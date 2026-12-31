# Mixed traffic with 0.5% loss per direction

This experiment compares nginx over HTTP/2, Caddy over HTTP/3 and
the App Engine Go lab over HTTP/3. The [registered procedure](../superpowers/specs/2026-12-30-http3-mixed-replay.md)
covers the workload, input pins, ordering, traffic controls and commands.
Run the steps sequentially on the private lab. Go remains off by default.

The owner's loss limit excludes the frozen 1% profile. A shaped packet
drop setting of 0.5% in each direction is permitted. Report realized
loss separately. Reject a full comparison if any required direction
reaches 1%. Neither the two-seed schedule nor this loss treatment can
qualify P02 or P03.

## Establish the client and control

The [development probes](../../benchmarks/results/2026-12-30-readiness/mixed-early-chronology.json)
retain the initial shutdown failure. The first Caddy exchange returned
200 on H3. The Caddy process outlived the five-second stop deadline.
A separate wait-only diagnostic recorded a clean exit after 29.917 s.
It has no timing or cleanup credit. The corrected lab config set
Caddy's [HTTP grace period](https://github.com/caddyserver/caddy/blob/v2.11.9/modules/caddyhttp/app.go#L132-L138)
to two seconds. Shutdown starts after closing the workload clients.
The next probe passed the original deadline. This setting applies only
to the disposable benchmark. It is unsuitable as evidence of active
stream drain.

At `15fa8e353da3904f8cde76ffe92914128a7392d4`, the
[probe plan](../../benchmarks/results/2026-12-30-readiness/mixed-probe-plan.json) and
[handshake results](../../benchmarks/results/2026-12-30-readiness/mixed-probe-summary.json)
bind the source archives, client, Linux image and
[Go 1.27.5 package](http3-packaged-lab.md). The candidate uses
compatibility TLS on the browser edge with private mTLS. Use the
[separate TLS observations](http3-staged-assurance.md) for strict hybrid
negotiation. The shaping helper and workload used a disposable network
namespace with no external interface. Only loopback traffic was exercised.

| Probe | ALPN | Response | TLS | Cleanup |
| --- | --- | ---: | --- | --- |
| [nginx](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-01.json.gz) | h2 | 200 | 1.3 | Verified |
| [Caddy](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-02.json.gz) | h3 | 200 | 1.3 | Verified |
| [Go](../../benchmarks/results/2026-12-30-readiness/mixed-probe-arm-03.json.gz) | h3 | 200 | 1.3 | Verified |

These handshakes recorded zero drops in both directions. They establish
connectivity only. Replay the retained observations without Docker using
`.venv/bin/python -B -m pytest -q tests/test_http3_mixed_evidence.py`.

## Matched diagnostics on 31 December

**H3 reduced short-request latency relative to nginx H2 here. The
supervised Go path lost to Caddy H3 on both latency and CPU.**
Every arm delivered 512 of 512 short responses, 32 complete SSE
streams and eight verified 1 MiB uploads. All sessions were closed
and all owned guests were removed. This is a diagnostic comparison.
The registered H3 advantage requires a different impairment and
more pairs. Keep P02 and the mixed component of P03 **BLOCKED**.

The [control sequence](../../benchmarks/results/2026-12-30-readiness/mixed-control-plan.json)
ran the same stacks twice in each seed block, in reverse order.
The eight [control observations](../../benchmarks/results/2026-12-30-readiness/mixed-control-summary.json)
had no short-request failures across 4,096 offers. Same-stack
second-to-first p95 ratios were 0.825 and 0.625 on nginx, 1.056
and 1.236 on Caddy. Total CPU ratios ranged from 0.981 to 1.044.
Latency varied substantially even before introducing the candidate.

The [comparison schedule](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-plan.json)
and [results](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-summary.json)
retain the two triplets in execution order. Both use 25 ms added
delay per direction. The first seed is client to edge, the next
integer is edge to client. The drop rates below are observed over
all filtered traffic from the probe through cleanup, including client
setup. Protocol packetization and offload settings affect the
denominator. Identical requested probabilities do not create identical
loss histories.

| Seed | Arm | Short p95 ms | To edge | To client | Edge CPU ms | Engine CPU ms | App CPU ms | Stack CPU ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20261222 | [nginx H2](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-01.json.gz) | 391.973 | 0.316% | 0.405% | 266.2 | 1801.7 | 536.6 | 2604.4 |
| 20261222 | [Caddy H3](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-02.json.gz) | 79.966 | 0.159% | 0.250% | 904.9 | 1822.3 | 614.9 | 3342.1 |
| 20261222 | [Go H3](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-03.json.gz) | 109.955 | 0.176% | 0.273% | 1560.8 | 2629.2 | 626.5 | 4816.5 |
| 20261224 | [Go H3](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-04.json.gz) | 82.585 | 0.121% | 0.218% | 1376.1 | 2319.1 | 535.3 | 4230.6 |
| 20261224 | [Caddy H3](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-05.json.gz) | 65.618 | 0.113% | 0.183% | 870.6 | 1721.1 | 589.9 | 3181.5 |
| 20261224 | [nginx H2](../../benchmarks/results/2026-12-30-readiness/mixed-mixed-arm-06.json.gz) | 406.621 | 0.259% | 0.382% | 297.5 | 1882.4 | 581.2 | 2761.1 |

CPU is the sum of the three process clocks over a complete batch of
eight epochs. Client CPU is excluded. Totals use unrounded inputs.
The incumbent revision is `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`.
The candidate is `e9502dd0d6167bb3336f3373a328b7415c17e69c`.
Both application revisions and their front doors differ. The contrast
measures the combined effect of these differences.

| Seed | Go p95 / nginx | Go p95 / Caddy | Go CPU / nginx | Go CPU / Caddy |
| --- | ---: | ---: | ---: | ---: |
| 20261222 | 0.2805 | 1.3750 | 1.8493 | 1.4412 |
| 20261224 | 0.2031 | 1.2586 | 1.5322 | 1.3297 |

Both the edge and Python engine contributed to the higher CPU total
versus Caddy. The app CPU difference changed direction. A causal
comparison would require holding the application revision and the
private-hop policy constant. Each arm has 512 short timings.
P99 and P99.9 are unavailable. Two seed blocks cannot support the
required confidence interval. The earlier [corrected client
trials](http3-mixed-upload-retry.md) used different transports and
an earlier build. Keep their effect estimates separate.

## Where the long delays occurred

For each arm, take the slowest 26 scheduled short responses, including
the observation at nearest-rank p95. Exactly 128 of all 512 scheduled
requests share the rotating upload session. The table gives descriptive
means within the selected 26. These subsets do not support additional
tail estimates.

| Seed | Arm | Shared upload session / 26 | Total ms | Enqueue to issue ms | Issue to app ms | App marker to completion ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 20261222 | nginx H2 | 22 | 551.709 | 391.147 | 118.802 | 40.495 |
| 20261222 | Caddy H3 | 22 | 96.395 | 2.203 | 58.305 | 35.046 |
| 20261222 | Go H3 | 19 | 279.337 | 140.962 | 95.958 | 41.497 |
| 20261224 | Go H3 | 23 | 135.394 | 32.698 | 52.275 | 49.408 |
| 20261224 | Caddy H3 | 16 | 80.952 | 0.185 | 42.030 | 37.961 |
| 20261224 | nginx H2 | 26 | 646.291 | 461.285 | 143.218 | 39.861 |

Total time includes delay between scheduled and actual enqueue. Two
short slots per session can remain occupied by earlier work. Waiting
before issue is visible even though curl's internal queue was short.
The same-guest app marker uses wall time, while client intervals use
monotonic time. No independent edge marker was present. The marker
cannot separate client transfer, loss recovery, edge scheduling,
backhaul, or app dispatch. The data suggest investigating why earlier
requests hold a slot when an upload shares the connection. They do not
justify raising concurrency limits or changing the scheduled workload.

Across all 14 measured arms, the [independent clock checks](../../scripts/http3_timing_audit.py)
found no early enqueue or upload gap below 40 ms. Minimum send spacing
was 40.022042 ms. Each CPU sample sat between the expected epochs
or just outside the batch. The largest total time spent inside the nine
sample calls was 142,750 ns per batch. The largest excess at the two
outer boundaries was 24,958 ns. These wall intervals cannot bound
per-process CPU error. Replay both timing and workload assertions
with the evidence test above. The hashes bind the probe to the
controls and the controls to the two new triplets.

The [delivery profile](http3-delivery-profile.md) covers first events,
inter-event stalls, paced uploads and short requests on all sessions.
It is an offline analysis of the same timestamps.
