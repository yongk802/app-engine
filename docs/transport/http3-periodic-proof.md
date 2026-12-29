# P04 under sustained load with two periodic readers

**The fixed reader passed the original periodic rule in all four
sustained guests where it ran.** It also passed the separate independence
test in all 24 measured windows. The original reader failed in all six
guests. All other sustained checks passed. The [machine-readable
results](../../benchmarks/results/2026-12-29-http3-periodic-proof.json) preserve each decision and failed attempt.

Recommend the fixed reader for periodic evidence in this managed lab.
Keep the original as a control. Adoption in the qualification workflow
is a separate decision. The frozen checks still run unchanged, P04 and
atrium-yzhv0r.15 remain open, and Go stays off by default. No application
or transport source changed. Nothing was deployed.

## Sustained results

A is the original reader alone. B adds the fixed reader. C and D keep
both readers and add ordinary and mixed-size authenticated MCP traffic.
Every measured request succeeded, including all 395,885 managed requests
and all 3,600 MCP calls. Each row represents a fresh guest.

| Arm | Managed | MCP | Old scans with backlog | Old eligible | Fixed eligible / paired | After all exclusions / paired |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A1 | 65,524 | — | 791 | 0 | — | — |
| B1 | 65,989 | — | 655 | 0 | 177 / 39 | 169 / 38 |
| B2 | 66,109 | — | 572 | 0 | 179 / 37 | 174 / 35 |
| A2 | 66,180 | — | 659 | 0 | — | — |
| C | 65,935 | 1,800 | 524 | 0 | 141 / 28 | 138 / 26 |
| D | 66,148 | 1,800 | 596 | 0 | 213 / 51 | 208 / 51 |

Each cell below counts independent eligible samples followed by the
fully paired subset. The original requirement is one eligible reading
per window and at least one pair **per run**. Even the smallest
independent count was 15 and each window had at least two pairs.

| Arm | 0–5 min | 5–10 | 10–15 | 15–20 | 20–25 | 25–30 | Longest gap, ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B1 | 36 / 11 | 31 / 2 | 32 / 9 | 19 / 4 | 25 / 4 | 26 / 8 | 146.48 |
| B2 | 24 / 5 | 27 / 8 | 31 / 9 | 33 / 5 | 28 / 4 | 31 / 4 | 101.98 |
| C | 15 / 4 | 25 / 2 | 33 / 6 | 20 / 5 | 24 / 3 | 21 / 6 | 101.60 |
| D | 22 / 7 | 49 / 13 | 33 / 12 | 49 / 12 | 28 / 4 | 27 / 3 | 99.47 |

Gap refers to consecutive complete periodic observations. Warmup is
excluded. Across 335,940 measured complete reads, the first and last
in each guest fell within 37 ms of their respective endpoints. Every
window had at least 10,270 stable active observations. The fixed reader
recorded 710 qualifying samples under the original rule. Four touched
an exact probe. Another 17 touched an old scan. No remaining sample
lacked an endpoint or crossed a window boundary. That leaves
**689 independent readings and 150 pairs**.

## What the old reader missed

The old reader met its timing and validity requirements in every run.
It saw live private backlog in 3,797 of 21,828 measured scans. All
3,797 changed during collection. Where the extra pre-kernel copy was
available, 2,663 of 3,530 had changed already and all 3,530 differed
at the closing read. The same failure appeared in A1 and A2 with the
fixed reader absent. All six guests also passed exact socket coverage
with 2,976 eligible exact readings, 842 paired.

| Arm | Median old bracket, ms | Median fixed bracket, ms | Outside exact probes | Stable with wider bracket | Successful offsets at 487 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| B1 | 6.444 | 0.525 | 175 | 4 | 3 / 24 |
| B2 | 5.563 | 0.469 | 178 | 2 | 3 / 24 |
| C | 5.494 | 0.464 | 141 | 1 | 3 / 24 |
| D | 5.554 | 0.466 | 212 | 3 | 1 / 24 |

The first two columns use all complete measured reads. Widening the
revision checks around the **same** kernel dump by at least 3 ms on
each side left only 10 of 706 eligible readings stable. Another
597 changed and 99 lacked an outer reading. Keeping every 24th
scheduled tick at each possible offset rarely retained six positive
windows and a pair. These subsets share a trace.
Both the short read interval and sampling frequency matter. Keep
the tested schedule unless a new experiment establishes equal coverage.

Over the four full traces, all 35,856 snapshot comparisons and 26,306
live queue table comparisons at shared revisions agreed. First-copy
contention prevented 12,510 of 414,045 ticks from taking a dump.
Second-copy contention affected 9,464 dumps and socket races affected
two. There were 111 skipped schedule positions. All 401,535 available
dumps were screened and no counterexample was found. The archive
records all exclusions, even when no reading could earn credit.

## Memory, delivery and cleanup

| Arm | Peak managed stream / total, bytes | Peak summed RSS, MiB | Summed change, KiB | Slowest of two cancellations, ms |
| --- | ---: | ---: | ---: | ---: |
| A1 | 159,779 / 713,544 | 192.4 | +494 | 16.714 |
| B1 | 159,779 / 738,117 | 191.6 | −156 | 16.889 |
| B2 | 159,779 / 750,579 | 190.2 | +1,116 | 15.379 |
| A2 | 159,779 / 793,785 | 193.7 | +250 | 14.511 |
| C | 159,779 / 789,516 | 194.6 | −120 | 14.763 |
| D | 159,779 / 771,053 | 190.8 | −104 | 16.319 |

Every five-minute window had 60 process measurements. Each component
and the sum passed the RSS test. The largest component increase was
1,168 KiB for the engine in B2. All 44 queue gauges drained. Both
cancellations in each guest were confirmed, the leases were released,
the child exited and no owned process remained. This sample does not
establish cancellation tail latency or reversal of external effects.

Observed injected QUIC loss in the sustained profiles was 0.49990%
to 0.49999% per direction. This measures deliberate drops. C delivered
1,800 ordinary discoveries at 8.624 ms p95. D delivered 1,350 ordinary
calls at 9.970 ms p95 and 450 large calls at 11.642 ms p95. Each
guest exercised all three configured MCP versions equally.

These findings apply to this fixture, its managed credit limits and
the measured deployment profile. A stable reading only establishes
the observed queue state between its two fences. The study cannot
bound unobserved kernel allocations, arbitrary producers, every MCP
operation or production behavior.

## Cost of adding the fixed observer

The two sequences delivered 263,802 of 263,802 measured requests.
The clock and workloads ran independently in each guest, so the
number of offered requests can differ. CPU figures are average cores.
Latency columns show measured p95 in milliseconds.

| Arm | Guest CPU | Server CPU | H2 short | H3 short | H2 upload | H3 upload | H2 SSE | H3 SSE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A1 | 0.4964 | 0.4189 | 15.794 | 17.244 | 70.569 | 80.826 | 1,030.196 | 1,031.166 |
| B1 | 0.5659 | 0.4289 | 15.214 | 16.513 | 73.096 | 81.864 | 1,015.612 | 1,015.716 |
| B2 | 0.5082 | 0.3854 | 13.636 | 14.555 | 59.610 | 72.176 | 1,010.655 | 1,011.730 |
| A2 | 0.4590 | 0.3874 | 14.410 | 16.085 | 58.782 | 69.012 | 996.000 | 996.512 |

B minus A added 0.0695 and 0.0492 guest cores. The corresponding
server deltas were +0.0100 and −0.0020 cores. The guest includes
the load generator and observers. Short-request p95 fell in both
pairs, while **upload p95 rose in both protocols and both pairs**
by 1.28–4.59%. SSE p95 moved in opposite directions. With two
sequential pairs on a shared host, these are descriptive differences.
They do not establish a transport speedup or a causal upload penalty.

## What changed in the experiment

The [plan](../superpowers/specs/2026-12-29-http3-periodic-proof.md)
was fixed before collection. All guests run the original
[reader](../../scripts/http3-buffer-lab/joint_probe.py). It takes
separate provider snapshots around an `ss` scan and waits 487 ms
after each sustained read, or 41 ms under pressure. The final wake
can arrive early when the workload ends. The replay checks the
configuration and the recorded delays.

The second [reader](../../scripts/http3-buffer-lab/isolated/queue_survey.py)
copies one anonymous queue table on each side of a full kernel socket
dump. Its schedule advances every 20,291,667 ns independent of activity.
Both readers share the optimized queue publication path and a calibrated
kernel view. The exact private socket probes run throughout. Neither
periodic reader can earn credit from the other reader or the exact probes.

Each arm uses a fresh offline four-vCPU, 6 GiB Linux arm64 guest on a
shared Mac host. Managed HTTP/2 and HTTP/3 go through the Go edge with
private mTLS and TCP_NODELAY. One in 200 QUIC packets is dropped in
each direction. C and D add one authenticated MCP `tools/list` each
second through the separate nginx mTLS gateway to the same engine.
D pads every fourth request to 144 KiB. No arm enables the synchronous
MCP gateway instrumentation from the [prior study](http3-mcp-queues.md).
MCP exercises contention here. Its queues cannot supply managed backlog.

| Arm | Original reader | Fixed reader | Concurrent MCP |
| --- | --- | --- | --- |
| A1, A2 | On | Off | None |
| B1, B2 | On | On | None |
| C | On | On | Ordinary |
| D | On | On | Ordinary and padded |

After short preflights, the sustained order was A1, B1, B2, A2, C, D.
Each guest warms up for 300 seconds and measures for 1,800 seconds.
The managed pairs reverse their order. Only A versus B estimates
incremental observer cost. Both readers run in B. The experiment
cannot isolate the cost of running the fixed reader alone.

## How a reading qualifies

The [unchanged rule](../../scripts/summarize_http3_dispatch.py)
uses the [original accounting](../../scripts/http3_joint_accounting.py).
Both series need a valid record chain, an observation within a second
of each measurement endpoint, gaps no larger than five seconds and
stable active observations in every five-minute window. Each of those
six windows needs a stable bracket with a charged adapter, an eligible
provider queue and actual private TCP data waiting to be read or sent.
Bytes merely awaiting acknowledgment cannot qualify. At least one
qualifying bracket over the whole measured run must also have no
unmatched edge or application slots. No pooling across guests.

The [second count](../../scripts/http3_periodic_proof.py) keeps
the original denominator and tests independence separately. It
checks the nonempty TCP and UDP calibration and compares every
available reader snapshot at matching provider revisions or ledger
steps. Agreement covers anonymous slots, unmatched counts and live
gauges. Only complete measured reads can establish positive agreement.
Kernel queues can change between reads. Compact worker memory fields
are placeholders. RSS comes from the process samples.

For isolation, set aside readings that touch an exact read, lack
any of the seven live managed endpoints, touch a legacy read, or
straddle a window boundary. Intersections use closed intervals and
separate searches so nested spans cannot hide a conflict. Count the
remaining positive windows and pairs again. Raced and incomplete
scans never add credit. Any available evidence of a limit violation
still counts against the reader. This is temporal separation on one
guest, with shared software and instrumentation.

The [frozen limits](acceptance-gates.v1.json) apply to managed
payloads. Keep shared provider and kernel observations separate.
Report the worst ledger peak per stream and across the adapter
against 262,144 and 16,777,216 bytes. Compare the first and last
five-minute RSS medians separately for engine, edge, app, gateway
and the sum at each timestamp. Allowed growth is the larger of
10 MiB and 5% of the first median.

## Retained preflight failure

All five short attempts are included. The first ordinary MCP preflight
delivered all 728 measured managed calls and 20 discoveries, but its
exact probes recorded four eligible readings with no pair. The
identical diagnostic repeat had four eligible readings and two pairs.
The repeat's only positive fixed pair touched an original scan, so
it earned no independent credit. Both records remain in the archive.
No sustained guest needed a repeat.

## Replaying the study

Use the [isolated lab guide](../../scripts/http3-buffer-lab/isolated/README.md)
for prerequisites and private inputs. The measurement checkout was
`c083d3a9188dcbe2259b74eac29bfee816ea240a`. The build reproduced
the prior temporary module replacement path because Go embeds it in
the binary. Only the two digest-matched binaries ran. All trials used
`private --queue-changes --queue-fast`. Add `--queue-periodic` for
B, C and D, `--mcp-discovery` for C and D, and `--mcp-padded` for D.
Add `--smoke` only for the 2+20 second preflights. Those preflights
do not meet the duration requirement.

The [replayer](../../scripts/summarize_http3_periodic_proof.py) works
offline against the [sanitized archive](../../benchmarks/results/2026-12-29-http3-periodic-proof).
It checks the build and isolation digests, the original receipt hash
using the pinned prior certificate identity, the ordered attempts and
their complete file digests. A separate [test](../../tests/test_http3_periodic_proof_receipt.py)
recounts positive readings, exclusions and RSS from the underlying
numbers without importing the replayer.

```sh
set -eu
archive=benchmarks/results/2026-12-29-http3-periodic-proof
out=$(mktemp)
trap 'rm -f "$out"' EXIT
rc=0
.venv/bin/python -B scripts/summarize_http3_periodic_proof.py "$archive" > "$out" || rc=$?
test "$rc" = 1
cmp "$out" "$archive.json"
.venv/bin/python -m pytest -q tests/test_http3_periodic_proof*.py
```

Exit 1 preserves failed attempts and control checks. The comparison
must also match byte for byte. Omit `--queue-periodic` to return
to A. Omit the lab profile to leave the normal path unchanged.


## Verification record

All 492 exported files matched the original guest artifacts after
the expected certificate-name substitution or lossless compression.
Two full macOS replays agreed with all 11 individual replays.
A third replay from a clean, read-only Linux arm64 checkout with no
network access produced the same JSON byte for byte. All three
returned 1 for the retained failures. The report SHA-256 is
`3f0551286834c74123cb6b1e1fa05c7591fa4f4118cd4251dedd035b98049ac3`.

All 19 focused checks passed. The broader macOS run passed 1,333
tests and skipped 17. The test that binds Uvicorn on all interfaces
was explicitly deselected to keep the lab private. The network-isolated
Linux arm64 checkout passed 522 HTTP/3 and assistant tests. Both suites
reported the existing Starlette test-client deprecation warning.
Ruff passed on the four new Python files. Both implicit and explicit
conventional configurations resolved without a Go edge.
