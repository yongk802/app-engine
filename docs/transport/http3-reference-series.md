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
