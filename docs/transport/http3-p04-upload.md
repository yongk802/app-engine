# Managed P04 qualification and upload latency

**Managed P04 passed with the fixed reader.** The old periodic reader
remains active as a control. Its own witness check failed in both new
sustained guests. Both passed all common checks. Go stays off by
default and release remains blocked. See the [qualification evidence](../../benchmarks/results/2026-12-29-http3-p04-upload/p04.json).

## Upload p95 remains unresolved

All 20 planned pairs ran, ten in each order. A used ss alone and B
added the fixed reader. All 19,200 paired uploads succeeded on reused
public-side connections. The two preliminary control guests completed
another 960. No attempt was excluded, replaced or retried. The
[paired results](../../benchmarks/results/2026-12-29-http3-p04-upload/uploads.json)
include the individual p95 values, run order, timing and uncertainty.

| Paired change with the fixed reader | HTTP/2 | HTTP/3 |
| --- | ---: | ---: |
| Median relative p95 change | −3.28% | +0.37% |
| 95% paired bootstrap interval | −17.67% to +21.95% | −15.84% to +18.94% |
| Median p95 difference | −1.649 ms | +0.239 ms |
| Pairs with higher p95 | 7 / 20 | 10 / 20 |
| A first, median change | −2.57% | +5.07% |
| B first, median change | −7.61% | −4.79% |
| Median relative change in mean latency | −0.25% | +0.78% |
| Median relative change in p50 | +0.28% | +1.01% |

The intervals allow both a slowdown and an improvement. They do not
establish parity. The preliminary ss-only repeats alone moved from
64.341 to 58.908 ms on HTTP/2 and 74.793 to 71.753 ms on HTTP/3.
Across the 20 paired controls, HTTP/2 p95 ranged from 49.356 to
247.961 ms and HTTP/3 from 61.270 to 278.947 ms. The machine-readable
verdict remains `FAILED_CHECKS` because of the delivery failures below.

![Paired p95 changes for all 20 blocks, confidence intervals and unsent short offers](../../benchmarks/results/2026-12-29-http3-p04-upload/paired-p95.svg)

### What contributed to slow uploads

* Both protocols moved in the same direction in 17 of 20 pairs.
  Of 240 slowest slots per protocol across blocks, 154 overlapped
  between protocols in A and 148 in B. Much of the tail is shared.
* The managed exchange through response headers dominated the slowest
  5% of requests. The median across guests of that phase's tail mean
  was 100–116 ms across the two protocols and readers. Backhaul TLS
  took 6–7 ms on the same basis. The median within-pair mean change
  for TLS was −0.073 ms on HTTP/2 and +0.018 ms on HTTP/3.
* In 3,318 of 4,800 matched slots, both engine event loops had no
  recorded delay of 5 ms or more in the fixed timing window. The
  median per-block mean B minus A was +0.26 ms on HTTP/2 and −0.03 ms
  on HTTP/3. When only B had such a delay (697 slots), the differences
  were +6.89 and +6.38 ms. When only A did (627 slots), they were
  −14.56 and −13.38 ms. The timing association cannot distinguish
  host contention from work delaying the engine itself.
* Only 132 of 4,800 B targets coincided with an inner fixed read.
  Compared with the other targets in those same guests, median mean
  gaps were −0.12 ms and +1.97 ms. This narrow exposure test does
  not measure the observer's cost during the rest of the upload.
* **Instrumentation used CPU.** Whole-guest use rose in 15 of 20
  pairs. The median increase was 0.037 cores (95% interval +0.021
  to +0.051), or +8.71% relative to the paired control. Combined CPU
  use for the four server roles showed no corresponding increase.
  Guest CPU includes client and observation work.

Keep the fixed reader for the managed memory test. For a performance
decision, the next useful comparison would isolate the load generator
and reader on separate physical resources and measure engine event-loop
delay alongside the managed exchange. This lab shares a physical host
and places the client and observers on the same guest CPU.

### Keep the delivery failure visible

Of 1,842,937 measured diagnostic offers including controls, 1,842,901
completed successfully. The [delivery audit](../../benchmarks/results/2026-12-29-http3-p04-upload/delivery.json)
accounts for all 36 missed short offers. None left the client. The
combined completion and TLS check failed in three guests. Every
successful request had the expected ALPN, status and hybrid group.

| Guest | All six short workers busy | Woke at least 100 ms late | Misses |
| --- | ---: | ---: | ---: |
| 03 A | 1 | 2 | 3 |
| 19 B | 11 | 0 | 11 |
| 20 A | 16 | 6 | 22 |

The busy workers were still serving requests when the next scheduled
offer arrived. The 11 misses in 19 B occurred between 628.6 and
630.7 seconds. Collection paused to inspect that failure before the
control ran. The gap between sustained phases was 27.6 minutes.
The other two affected guests used ss alone. These short-request
misses occurred in the separate diagnostic. All 42 diagnostic guests
passed the local RSS and queue screens and remained ineligible for
the 30-minute P04 decision.

## Fresh qualification

Both guests ran 300 seconds of warmup and 1,800 seconds of measurement.
The fixed reader ran first, followed by a new ss-only guest. Both used
the same Linux arm64 build at `738de4f567f8e64eb0887b96cf10dc0181cbd292`.
All 131,951 measured requests succeeded. No failures were observed in
warmup or drain. Both preflights passed. The file contains all four
replays and a separate decision for the earlier pinned study.

| Measured quantity | A · ss only | B · ss and fixed |
| --- | ---: | ---: |
| Completed / offered | 66,227 / 66,227 | 65,724 / 65,724 |
| ss scans with private backlog | 600 | 622 |
| Eligible ss observations | 0 | 0 |
| Summed RSS growth, bytes | 2,174,976 | 788,480 |
| HTTP/2 upload median / p95, ms | 38.302 / 54.014 | 37.741 / 60.739 |
| HTTP/3 upload median / p95, ms | 42.314 / 68.601 | 41.756 / 72.952 |

Each protocol had 360 measured uploads per guest. Both used hybrid
X25519MLKEM768 key establishment. Injected QUIC drops were 0.4999%
toward the server and 0.5000% toward the client, rounded to four
decimal places. The summed RSS allowance was 10 MiB in each guest.

| Fixed evidence after excluding the other probes | 0–5 min | 5–10 | 10–15 | 15–20 | 20–25 | 25–30 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Eligible | 32 | 31 | 26 | 16 | 27 | 32 |
| Fully paired | 4 | 8 | 7 | 5 | 4 | 3 |

The fixed reader retained 164 eligible observations and 31 fully paired
ones, with no observed counterexample. The longest measured gap was
104 ms. The earlier pinned proof also passes under the new selection
for all four applicable fixed guests, including the two with MCP load.
Its old verdict and failed preflight remain visible.

## Why repeat the upload comparison

The fresh pair reproduced the earlier increase. HTTP/2 p95 rose
6.725 ms (+12.45%) and HTTP/3 rose 4.351 ms (+6.34%) despite slightly
lower medians. Relative to A's p95, 35 of B's 360 HTTP/2 uploads and
22 of its HTTP/3 uploads were slower, versus 18 per protocol in A.
Omitting one matched five-minute window at a time changed the sign
in zero of six HTTP/2 contrasts and one of six HTTP/3 contrasts.
In the earlier two pairs, those reversals occurred in two and three
windows for HTTP/2, one and zero for HTTP/3.

The fresh pair's mean differences were +1.90 ms and +2.10 ms. The
managed request exchange accounted for +1.28 ms and +1.26 ms of
those differences. The private TLS phase contributed +0.23 ms and
+0.67 ms. That breakdown applies only to the means.
Only 11 B targets coincided with the inner fixed read. The two
protocols shared 11 of 18 upper-tail slots in B versus 6 in A.
The host timer was delayed by at least 5 ms near 246 of 360 targets
in B versus 15 in A. The [supplementary timing checks](../superpowers/specs/2026-12-29-http3-p04-timers.md)
were specified after seeing this pair and before the diagnostic runs.

## Qualification rule

The managed lab now uses `private --p04`. The [lab instructions](../../scripts/http3-buffer-lab/isolated/README.md#managed-p04-qualification)
cover preparation, collection and rollback. The change is confined to
measurement and scoring. Go remains off by default.

* B samples every 20,291,667 ns. The original ss reader still runs after
  487 ms of rest under sustained load and 41 ms under pressure. A uses
  only that original reader for periodic evidence. Both run the same
  queue-change accounting, exact kernel probes and optimized publication.
* Keep all six measured five-minute windows, the original one eligible
  observation per window and one fully paired observation per run.
  Require the same minimums after excluding overlaps with the exact probes
  and the original reader. Check calibration, trace continuity and table
  agreement at matching revisions. No guest can borrow coverage.
* An intact ss trace is mandatory. Insufficient positive observations can
  fail the original `joint_measurement` check without vetoing a complete
  fixed-reader proof. The original failure stays in the report. A gap,
  bad cadence, contradictory reading or any other failed common check
  still blocks qualification. A standalone control cannot qualify.
* Preserve the pressure, delivery, private mTLS, admission, cancellation,
  per-queue, peak, cleanup and resident-growth checks. The [acceptance
  gates](acceptance-gates.v1.json) and historical scorers are unchanged.
  This decision applies to the managed fixture only. It grants no release,
  deployment, arbitrary application isolation or client performance approval.

## Upload method

The [predeclared design](../superpowers/specs/2026-12-29-http3-p04-upload.md)
separates the prior 30-minute study, the fresh 30-minute qualification
and the 20-minute upload experiment. Use the same Linux arm64 guest and
the same build for each new trial. Keep a single guest running at a
time. CPUs 0, 1, 2 and 3 respectively host the client and observers,
edge, managed app and engine. The host scheduler remains shared.
Both protocols offer 1 MiB uploads every five seconds alongside short
requests and streams. HTTP/3 has every 200th packet dropped independently
in each direction. The HTTP/2 and HTTP/3 lanes use different identities.
Compare readers **within** a lane. Simultaneous offers share resources.

The diagnostic starts with two ss controls. Each subsequent pair has
one guest of each kind in the predetermined order. Each guest warms up
for 300 seconds and measures for 1,200. The diagnostic records the failed
1,800-second duration gate. It checks four five-minute RSS bins separately
and never contributes to P04. The raw input retains warmup, drain, missed
offers, failures and rejected attempts. Only successful requests starting
inside the measured window contribute to latency.

For each protocol, use the original nearest-rank worker p95. This is
rank 228 of 240 successes in a complete diagnostic arm. Fewer than
200 successes yield no p95, fewer than 1,000 yield no p99. The primary
estimate is the median of the within-pair B/A ratios. Resample full pairs
with replacement 10,000 times using seed 20261222, preserving the two
protocols together. Use ordered bootstrap medians 250 and 9,750 as the
95% interval endpoints. An interval including 1 leaves the direction
unresolved. Report B minus A in milliseconds separately. No pooling
across trials or qualification credit for P01–P03.

The compact traces match slots by scheduled time relative to each guest's
epoch. Worker latency excludes wake delay. Disjoint phases partition each
worker, including client preparation, backhaul TLS and the managed HTTPX
exchange through response headers. That exchange includes body transfer,
application work and waiting. It cannot identify application CPU time.
Tail overlap counts scheduled slots present in both lanes' slowest 5%.
For exposure checks use the target instant, independent of request length.
The fixed reader's inner read excludes deliberate padding. The planned
phase uses four equal intervals of its period, virtual in A. Compare
timer delays of at least 5 ms within [−10, +90) ms of each offer. These
are descriptive associations. No marginal percentiles are added.

## Reproduce

Run these commands from the result checkout with the lab Python environment.
The saved upload comparison must exit 1 because three delivery checks
failed. Require both the expected exit status and a byte-for-byte match.

```sh
set -eu
scratch_output="$(mktemp -d)"
data=benchmarks/results/2026-12-29-http3-p04-upload
.venv/bin/python scripts/summarize_http3_p04.py --prior-proof
.venv/bin/python scripts/summarize_http3_p04.py --series "$data/qualification" > "$scratch_output/p04-replayed.json"
cmp "$data/p04.json" "$scratch_output/p04-replayed.json"
status=0
.venv/bin/python scripts/summarize_http3_upload_study.py "$data" > "$scratch_output/uploads-replayed.json" || status=$?
test "$status" = 1
cmp "$data/uploads.json" "$scratch_output/uploads-replayed.json"
.venv/bin/python scripts/http3_upload_plot.py "$data/uploads.json" > "$scratch_output/paired-p95.svg"
cmp "$data/paired-p95.svg" "$scratch_output/paired-p95.svg"
```

The [earlier report](http3-periodic-proof.md) records the old decision.
`--prior-proof` evaluates that pinned report separately. The new
`--series` command rechecks both preflights and both full guests from
the archived observations. Upload replay reads those full traces, the
earlier A1/B1 and A2/B2 traces and the compact diagnostic records. It
excludes the earlier concurrent MCP variants from the upload comparison.
The completed comparison pins the 42 compressed inputs and the qualification
report. The saved diagnostics include all upload timings and per-file digests
of the 1,868 local source artifacts. On the measurement host, verify those
artifacts and rebuild the detailed dispatch audit with the following commands.

```sh
archives="$HOME/.local/state/app-engine/p04-upload-738de4f567f8"
status=0
.venv/bin/python scripts/summarize_http3_upload_study.py "$data" --archives "$archives" --delivery-audit \
    > "$scratch_output/delivery.json" || status=$?
test "$status" = 1
cmp "$data/delivery.json" "$scratch_output/delivery.json"
```

For new diagnostic collection follow the same clean, private preparation.
Use `private --upload-study control` for A and `private --upload-study fixed`
for B. Preserve each scrubbed archive under `repeat-1/optimized`,
`repeat-2/optimized` or `pair-NN/{optimized,fixed}` in chronological order.
Set `archives` to the local archive parent and `name` to that relative path.
Set `data` to a fresh result directory for each new study. The preflight
and collection commands use the named profiles in the measurement
checkout. Use the result checkout for scoring. After each guest run

```sh
.venv/bin/python scripts/http3_upload_diagnostic.py "$archives/$name" "$data/diagnostic/$name.json.gz"
.venv/bin/python scripts/summarize_http3_upload_study.py "$data" --archives "$archives" --partial
```

The first command checks the full guest and refuses to overwrite evidence.
The second verifies the local archive hashes and prints the next expected
arm. It returns 1 for an incomplete prefix or a failed check. Stop and
inspect a failed screen. Never replace a slow trial, missed offer,
refusal or application error. Keep the larger scrubbed diagnostic
archives locally with SHA-256 digests of all inputs in the compact records.
