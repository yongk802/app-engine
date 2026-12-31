# Adjudication of conventional comparison attempt 12

On 31 December 2026 after eleven complete blocks, the reference driver
[stopped on attempt 12](../../../benchmarks/results/2026-12-30-readiness/static-comparison-12.json.gz).
The first 1,584 measured cells completed 1,622,016 of 1,622,016 requests
with no priming errors or missing CPU samples. No performance result was
graded before this decision.

## Evidence and decision

The record reports a `ValueError` after 7,868,000 ns, no calibration
object, no certificate and an empty arm list. Its SHA-256 is
`b9c2a80073c14ca7247f77c16d803d6bc5ebcb4124fe2d7fac8beca293c27ce8`.
The original journal remains in the private measurement directory with
zero bytes. The [decision](../../../benchmarks/results/2026-12-30-readiness/static-instrument-12.json)
binds its empty digest, all twelve observed block hashes, the source
revision and the two relevant source files. Its own SHA-256 is
`56610aacdfecf61e436f403bbc8db4e231eae9eb68c7f51dc09a60bd58ccfd00`.

An independent review checked the record, journal and source. The
[coordinator](../../../scripts/run_http3_static_reference.py) opens the
journal before entering `measure`. The only operations there before
assigning the calibration field are constructing the
[Darwin counters](../../../scripts/http3_static_cpu.py) and calibrating
them against the coordinator process. No server launch, certificate
setup, worker, priming or measured offer could have occurred. The
driver does not retain individual readings for a failed calibration.
The exact failed check is unknown. We cannot assign this to scheduling,
counter resolution, heat or either transport.

This is the [predeclared instrument exclusion](2026-12-30-http3-conventional-reference.md).
The [frozen procedure](../../transport/acceptance-gates.md#sampling-and-verdicts)
requires the first 20 valid complete blocks among 24 preordered attempts.
The original coordinator stops on any interrupted observation and does
not adjudicate it. The [continuation](../../../scripts/continue_http3_static_reference.py)
permits only this specific pre-arm fault. It binds the registration and
control, checks the original prefix byte for byte, requires the original
empty journal and preserves every original file. The original grader sees
a copy of block 12 with the fault marker and decision hash in memory.
The block hash in the verdict identifies the actual stopped record.
No other stop is allowed by this continuation.

## Remaining order

Continue with 13 and its registered seed 20261235. Stop at 21 if
all nine remaining attempts finish. Never rerun 12, reorder, rebalance,
substitute an arm, or run past the first 20 valid blocks. There will be
11 forward and nine reverse blocks instead of ten of each. Report this
imbalance with the intervals. Keep every path failure and the original
thresholds. Allow no gate credit from a short series.

The original driver checkout must be clean at
`4f448d0047cd76d6ec53e9a7f930f4c7dada0b84`. The review script runs
from a separate clean reporting checkout. It imports the original
workload and scorer under the original directory lock. Its preflight
compares the original registration and controls against the live inputs.
A fresh reproduction starts at attempt 1 using the [standard procedure](../../transport/http3-reference-series.md).
The commands below apply only to the actual interrupted history.
No empty marker may be synthesized to resume a different run.

```bash
set -euo pipefail
umask 077
cd "$driver"
reviewer="$reporting/scripts/continue_http3_static_reference.py"
continue_reference() {
    "$py" -I -B "$reviewer" "$@" --client "$client" \
        --client-sha256 c774b5610fc2b5b39d85247d0467a914fb5fab8a594041aa2439fca43c914b20 \
        --edge "$pkg/darwin-arm64" --proof "$proof" \
        --proof-sha256 c0264b129478d3f3d9aac6a111c76617f5b4342b5dfafa61179bbbc4619a2adc \
        --output "$scratch/series" --registration-sha256 "$registration" \
        --control-sha256 "$control_hash"
}
continue_reference check --attempt 13
for attempt in {13..21}; do
    continue_reference comparison --attempt "$attempt"
done
continue_reference grade
```

Keep the identity, source and input preflight from the original recipe.
The [review tests](../../../tests/test_static_reference_continuation.py)
check the prefix, stop type, clock stage, untouched observation, journal
identity, changed digest, second interruption, order and premature grading.
The master plan and the normal coordinator are unchanged.
