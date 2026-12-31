# Standalone reference series for the Go 1.27.5 package

The conventional comparison uses a single Apple M4 Max host with 16 CPU
cores and 64 GiB memory. It compares static responses from the frozen
incumbent with the [staged candidate](http3-packaged-lab.md). The
[registered order](../../benchmarks/results/2026-12-30-readiness/static-registration-4f448d0.json.gz)
fixes both repeatability blocks and all 24 possible comparison attempts.
Its SHA-256 is `4d09621fe5b10c88aed1090624a7bc2c25881ee8a21714389aa215c4830f8177`.
The [comparison design](../superpowers/specs/2026-12-30-http3-conventional-reference.md)
specifies the workload, estimators and missing configurations. Go remains
off by default.

## Same-source repeatability

[Block 1](../../benchmarks/results/2026-12-30-readiness/static-control-01.json.gz)
and [block 2](../../benchmarks/results/2026-12-30-readiness/static-control-02.json.gz)
used the registered order and finished in 266.389 and 264.667 seconds.
Both contained 108 runs of 1,024 requests. All 221,184 measured requests
were successful with no priming errors and valid CPU samples. Inputs,
per-request measurements, CPU bracket data and cleanup are retained.
Each cell has enough observations for p99. A p99.9 is unavailable.

The [54 matched cells](../../benchmarks/results/2026-12-30-readiness/static-repeatability.json.gz)
compare two executions of the same direct or nginx stack. Each number
below is the median across 18 cells of their two-block B/A ratios.
The ranges show the smallest and largest cell ratios. CPU measures
whole-stack CPU per response.

| Same-source lane | Throughput | p99 latency | CPU |
| --- | ---: | ---: | ---: |
| Direct H1 | 0.940 (0.874–1.153) | 1.074 (0.452–1.490) | 1.071 (0.976–1.182) |
| nginx H1 | 1.015 (0.801–1.205) | 1.047 (0.561–2.948) | 0.987 (0.802–1.166) |
| nginx H2 | 1.085 (0.841–1.380) | 0.804 (0.376–2.331) | 0.929 (0.822–1.065) |

Variation in identical stacks can exceed the margins, especially for
p99. These controls establish that the collection and CPU checks worked.
Keep both results. Apply the paired confidence intervals to each
comparison cell, with no correction for the observed noise and no
threshold changes. The control digest is
`f34e8b0ba077d69201b30e42d8af286f1c59b4ae9755d263b19d705f19318d78`.
To replay the registration, request statistics and ratios, run
`python -m pytest -q tests/test_static_reference_evidence.py`.

## Reproduction

Use private clean worktrees at the two revisions below, the offline
toolchain and [package proof](../../benchmarks/results/2026-12-30-readiness/package-e9502dd.json).
The harness checks both frozen gate files, Git revisions, app archives,
dependency versions, binary digests and linked nginx libraries. The
build below is a client-only build. The edge comes from the pinned package.

| Input | Revision |
| --- | --- |
| Static measurement driver | `4f448d0047cd76d6ec53e9a7f930f4c7dada0b84` |
| Go client | `d59a5740bda2eeb46237f9e8d81dc552dac130b9` |
| Go edge and candidate engine | `e9502dd0d6167bb3336f3373a328b7415c17e69c` |
| Incumbent engine | `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445` |

Set `scratch` to a fresh private directory outside the checkout, `pkg` to
the package directory, `proof` to its receipt, `py` to the preprovisioned
CPython 3.15.2 interpreter, and `driver` and `client_source` to the clean
driver and client roots. Use Go 1.27.5 on PATH. In a Bash subshell run
the following steps separately from other load generators.

```bash
set -euo pipefail
umask 077
unset SSLKEYLOGFILE
export GOWORK=off GOTOOLCHAIN=local GOPROXY=off GOENV=off
export CGO_ENABLED=0 GOMAXPROCS=1 PYTHONDONTWRITEBYTECODE=1
test "$(go env GOVERSION)" = go1.27.5
client="$scratch/cell-client"
test ! -e "$client"
(cd "$client_source/scripts/http3-edge" && go build -p=1 -mod=readonly -trimpath -o "$client" ./cmd/cell-client)
cd "$driver"
measure_static_reference() {
    "$py" -B scripts/run_http3_static_reference.py "$@" --client "$client" \
        --client-sha256 c774b5610fc2b5b39d85247d0467a914fb5fab8a594041aa2439fca43c914b20 \
        --edge "$pkg/darwin-arm64" --proof "$proof" \
        --proof-sha256 c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc \
        --output "$scratch/series"
}
measure_static_reference plan
```

Check the printed registration digest against the pinned value before
continuing. A changed host or binary needs its own registration and
controls. Keep every attempt. A partial file or stopped block blocks
further collection until independently reviewed.

```bash
registration=4d09621fe5b10c88aed1090624a7bc2c25881ee8a21714389aa215c4830f8177
measure_static_reference control --registration-sha256 "$registration"
measure_static_reference control --registration-sha256 "$registration"
measure_static_reference repeatability --registration-sha256 "$registration"
```

Review the same-source results first. Use the SHA-256 of the verified
repeatability output as `control_hash`. Each comparison invocation selects
only the next contiguous block. Both controls and comparisons use
1024 measured requests per cell and one connection per worker for warm
reuse. Priming failures and request errors are preserved.

```bash
for iteration in {1..20}; do
    measure_static_reference comparison --registration-sha256 "$registration" \
        --control-sha256 "$control_hash"
done
measure_static_reference grade --registration-sha256 "$registration"
```

The [saved driver checks](../../benchmarks/results/2026-12-30-readiness/static-tests-4f448d0.json)
cover counter collection, fixture integrity, ordering, invalid treatments
and grading. A successful check of the runner does not grade a transport.
The [mixed replay](../superpowers/specs/2026-12-30-http3-mixed-replay.md)
uses an independent client and a separate recording format. Its
[offline checks](../../benchmarks/results/2026-12-30-readiness/mixed-tests-15fa8e3.json)
include earlier archived epochs. That diagnostic uses 0.5% loss per
direction and cannot certify the frozen 1% treatment.

## Independent timing checks

The [offline audit](../../scripts/http3_timing_audit.py) measures each
pair of process snapshots as a percentage of the client's elapsed time.
It also measures the excess of the enclosing start and end signal bracket
over the same elapsed time. The bracket excludes both snapshots. The two
costs are separate. Their distributions across the **216 control cells**
give context for CPU comparisons.

| Time divided by client elapsed | Median | p95 | Maximum |
| --- | ---: | ---: | ---: |
| Both snapshots | 0.0095% | 0.1201% | 0.1457% |
| Extra time inside bracket | 0.0057% | 0.0655% | 0.1028% |

These wall-clock fractions cannot bound the error in CPU consumption. The registered
design specifies no numeric polling limit. No correction or additional
performance threshold was applied. Run the evidence test above to replay
these values from the complete controls.

## Retained comparison from 30–31 December 2026 UTC

The candidate is package `e9502dd`. The [90 paired cells](http3-reference-cells.md)
compare ordinary HTTP traffic. They do not measure HTTP/3 clients.
Each of the 20 complete blocks contributes 144 raw workload runs.
The same nginx run supplies the reference for both Go settings.
Keep these results separate from the [two mixed H3 triplets](http3-mixed-reference.md)
and from later builds with corrected startup output and sign-out.

### Coverage and the failed control

An [instrument stop](../superpowers/specs/2026-12-31-http3-static-interruption.md)
at attempt 12 occurred before returning a CPU calibration or starting
any arm. It is the sole exclusion, independently reviewed before attempt
13. The first eleven completed blocks and all later attempts remain in
their original order. The resulting 11 forward and nine reverse blocks
have unequal representation. The order table is descriptive and does
not adjust the registered estimates.

In [attempt 17](../../benchmarks/results/2026-12-30-readiness/static-comparison-17.json.gz),
workers 8 and 13 received HTTP 502 during two of the 16 nginx HTTP/2
warm-ups for 1 MiB JSON. Their handshakes took 2.112 and 2.138 ms.
The client recorded the errors after 4.143 and 3.976 ms. This fixture
serves a static file with no application entry point. The conventional
[proxy](../../scripts/transport_benchmark_tls.py) forwards over loopback
HTTP/1.1 with retries disabled. The adjacent download and small JSON
runs completed, and the same processes remained alive. These facts
cannot distinguish a proxy problem from an upstream connection or
response problem. Private process logs were temporary.

The [driver](../../scripts/http3_static_driver.py) withholds the start
signal after a priming failure. That one control has no measured requests,
elapsed time or CPU bracket. Its 1,024 planned requests remain in the
denominator. The two corresponding candidate runs each completed all
1,024 requests. Both comparisons fail throughput, p99 and CPU with only
19 pairs and no estimate or confidence interval. The [priming rule](../superpowers/specs/2026-12-30-http3-static-client.md)
and [zero unexpected error limit](acceptance-gates.v1.json) also preclude
outcome parity under P05. These six metric failures reflect one control
outcome. They provide no evidence of a Go slowdown. We kept the failure
and made no retry.

Across all arms there were **2,949,120 planned, 2,948,096 issued and
2,948,096 successful timed requests**. Priming was separate, with 10,078
of 10,080 successful. All 2,879 started workload runs had valid CPU
measurements. Timed fresh requests made 1,474,560 connections and
1,105,920 TLS handshakes. Warm requests reused their primed
connections. No measured TLS handshakes resumed. There were no timed
response failures. P99.9 is unavailable in every block because the
1,024 samples per run fall short of 10,000.

### Conventional performance decision

**P01 FAIL and P03 FAIL.** Each row has 90 decisions. The last
column combines failures with intervals and the two outcomes from the
shared control. Throughput and p99 can fail on the same workload.

| Metric | Pass | Blocked | Failed by interval | Failed without interval | Total failed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Throughput | 1 | 39 | 48 | 2 | 50 |
| p99 latency | 2 | 54 | 32 | 2 | 34 |
| CPU per response | 8 | 10 | 70 | 2 | 72 |

The [full table](http3-reference-cells.md) preserves natural units,
paired intervals and individual thresholds. The descriptive rows below
give the median of per-cell candidate/control ratios for complete
measurements. Each available cell has equal weight. Secured rows combine
both candidate flag settings. They share nginx measurements and do not
represent independent replications. A higher throughput ratio is better,
while lower latency and CPU ratios are better.

| Path | Complete cells | Responses/s | p99 latency | CPU per success |
| --- | ---: | ---: | ---: | ---: |
| Direct H1 | 18 | 0.969 | 1.027 | 1.024 |
| Warm TLS H1 | 18 | 0.710 | 1.256 | 1.665 |
| Fresh TLS H1 | 18 | 0.760 | 1.222 | 1.675 |
| Warm H2 | 16 | 0.744 | 1.237 | 1.957 |
| Fresh H2 | 18 | 0.732 | 1.285 | 2.045 |

The 18 direct Uvicorn comparisons had no interval failures. None
cleared both P01 thresholds. Of the 70 complete secured comparisons,
48 fell below the throughput requirement and 32 exceeded the p99 limit.
Every one of those 32 also failed throughput. All 70 exceeded the CPU
margin. The median cell ratios for secured traffic were 0.729 for
throughput, 1.254 for p99 and 1.743 for CPU. These are comparisons with
the conventional secured stack. This is a reason to **hold activation**
even before considering the separate control failure.

### Where the extra CPU appeared

For each process, convert user plus system ticks to microseconds using
the block timebase and divide by successful requests. Subtract the
incumbent from the candidate within each block and workload cell. The
table reports the median of the 20 paired differences per cell, then
the median across complete secured cells of that workload. The edge
column compares Go with nginx. The engine column compares the two
Python servers including the receiving end of their respective hops.

| Workload | Complete cells | Extra engine µs per response | Extra edge µs per response |
| --- | ---: | ---: | ---: |
| Engine JSON | 24 | 24.762 | 288.767 |
| 1 MiB JSON | 22 | 1,246.889 | 2,131.679 |
| 1 MiB file | 24 | 1,261.603 | 2,798.576 |

Both process deltas were positive in all 70 cells. The edge increase
was larger in 69. The slowdown was present with UDP disabled and on
warm connections. Both arm orders show the same direction in aggregate.
For four clients reading 1 MiB JSON on warm H2, first data arrived at
4.215 ms through nginx and 8.111 ms through Go with UDP off. Median
remaining time was 9.464 and 10.318 ms. That observation points to work
before first data as well as response forwarding.

The stacks differ in more than the edge. Go verifies private mTLS,
handles the authenticated adapter and requests immediate proxy flushes
in the [bridge](../../scripts/http3-edge/bridge.go). The incumbent uses
a clear loopback hop. These runs cannot assign a causal share to
encryption, application work, copying or flushing. If revisiting this
path, first profile write and flush counts on known-length static bodies
alongside private-hop setup and reuse. Preserve verification, the memory
limits, deadlines and immediate delivery of streamed output. Evaluate
one change at a time against both controls. The separate [managed read
experiment](http3-private-read-study.md) does not qualify a static fix.

### Timing coverage and replay

The same polling audit as for the controls yields these percentages of
client elapsed time across 2,879 start signals. The failed priming check
had no timing bracket. It remains in the grade.

| Fraction of elapsed time | Median | p95 | Maximum |
| --- | ---: | ---: | ---: |
| Both snapshots | 0.0082% | 0.1205% | 0.3502% |
| Extra time inside bracket | 0.0053% | 0.0693% | 2.1267% |

The [saved verdict](../../benchmarks/results/2026-12-30-readiness/static-verdict.json.gz)
has SHA-256 `66d8b023e8b5f9b36e23ce475cb9cbcb1b2ded224d18bf90e23615b2bad0f843`. It pins all 21
attempts including the stop. The [instrument ruling](../superpowers/specs/2026-12-31-http3-static-interruption.md)
describes the historical continuation. A new run starts at the first
registered attempt and must retain its own errors. The historical ruling
only applies to that exact measurement history.

Replay the original grader and regenerate all table entries in memory
without opening any listeners.

```sh
.venv/bin/python -B -m pytest -q tests/test_static_reference_evidence.py \
    tests/test_static_reference_continuation.py tests/test_http3_reference_table.py \
    tests/test_http3_static_verdict.py
```

An independent calculation starting from per-request latencies and
per-process user and system ticks reproduced all 264 intervals, their
decisions and the six failures with no estimates. Neither this check
nor the instrument calibration establishes equivalence across different
hosts. There is no public plaintext H3-enabled profile and the primary
mixed CPU profile remains unmeasured under the permitted loss ceiling.
