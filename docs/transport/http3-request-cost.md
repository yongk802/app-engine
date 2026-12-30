# CPU cost of a lookup and upload validation

The offline [profile plan](../superpowers/specs/2026-12-30-http3-request-profile.md)
compares the same synthetic lookup and upload operations on Darwin ARM64.
The question was whether two pieces of repeated work account for enough CPU
to explain the short-request delivery problem. Both changes saved CPU in
every pair. At the fixture rate, the median combined saving is **1.052 ms of
thread CPU per five seconds**. These measurements do not establish why a
worker missed a 100 ms slot or how much upload p95 changes over the network.

| Warm component | Original median | Candidate median | Median paired saving | Range of paired savings |
|---|---:|---:|---:|---:|
| One account lookup | 57.168 µs | 50.565 µs | 9.482 µs | 5.765–10.551 µs |
| One 1 MiB upload, limited minus plain | 191.762 µs | 150.901 µs | 44.760 µs | 15.141–54.458 µs |
| 102 lookups plus two uploads | | | 1.052 ms | 0.640–1.169 ms |

Compute the savings within each pair before taking the median. The first
pair saved 5.974 µs per lookup and 15.141 µs per upload. The separate
first-use measurements saved a median 15.511 and 48.979 µs respectively
across six pairs. File caches remained warm. A fresh process began each arm.
This is a component estimate for the original entry check. The later
dispatch authorization check adds separate work.

## Changes and bounds

- `0ca2be5` checks Content-Length at the first authorized body read.
  Two fixed 64-chunk streams used two checks instead of 128. Invalid
  headers remain refused on every subsequent read. Cumulative byte
  counting, entry deadline and disconnect behavior remain in force.
- `1e80dd2` opens the lock before trying to create the directory. Each
  outer resolution still forces an account read under the same locks.
  Nested callers retain refresh behavior. The separate observer counted
  102 refresh calls instead of 204 and the same 102 JSON decodes. No
  principal cache was added.
- Revert either candidate independently if compatibility changes. The
  [172 focused checks](../../benchmarks/results/2026-12-30-readiness/request-tests-5b29575.json)
  on the merged tree passed with one Starlette deprecation warning. These
  checks do not cover network pressure, contended file access or tail latency.
  The active isolated series continues at its registered source and compiler.

## Reproduce and verify

Use clean standalone worktrees at
`51e8098ba8c7406e61a0f3d462f2a2aa9a0e5907` and
`1e80dd215b7ee9a5525802741b0464bb15c9bcc9` with the same CPython 3.15.2
environment, Starlette 1.10.0 and locked dependencies. Use no service,
application secrets or network. For pair numbers 1 to 6, run this in each
tree, original first on odd pairs and candidate first on even pairs.
Direct stdout to a separate owner-only JSON file per arm.

```sh
nice -n 18 "$SERVER_315/bin/python" -I -B scripts/profile_request_cost.py --cycles 20 --pair "$pair"
```

[Calibration](../../benchmarks/results/2026-12-30-readiness/request-calibration-51e8098.json)
is excluded from the six pairs. The [twelve records](../../benchmarks/results/2026-12-30-readiness/request-pairs-1e80dd2.json)
include raw timings, operation counts, order, source hashes and the digest
of each original stdout record. Replay with
`python -m pytest -q tests/test_request_cost_evidence.py`. It reconstructs
each digest, checks identical harness, fixtures and non-candidate inputs,
then recomputes the signed differences from unrounded CPU totals.
