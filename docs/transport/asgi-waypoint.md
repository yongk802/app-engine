# Standalone Uvicorn ASGI compatibility waypoint

This comparison exercises the [versioned ASGI boundary](asgi-boundary.md) through the standalone Uvicorn entrypoint. It pairs the direct FastAPI callable (`APP_ENGINE_ASGI_ADAPTER=0`) and the opt-in ASGI wrapper (`APP_ENGINE_ASGI_ADAPTER=1`) in the same checkout. The direct arm is also the production default when the option is absent. The runner verifies the mode from Uvicorn startup output. The published [incumbent baseline](resource-tls-baseline.md) supplies the fixture definitions, and the recorded paired direct runs supply the comparison measurements.

## Reproduce

Use the locked Python 3.12 environment and an nginx build that supports TLS 1.3 on a disposable POSIX test host. Every listener binds to loopback. The matched TLS fixture uses temporary test credentials and verified HTTP/1.1 ALPN. Its nginx configuration provides no HTTP/2 profile.

```sh
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/benchmark_asgi_waypoint.py \
  --output asgi-waypoint.jsonl.gz
```

The default run predeclares 24 ordered block IDs and executes the first 20 pairs of complete arms, without automatic invalidation or replacement. Each arm runs 1,000 timed requests per cell for engine identity, a 1 MiB JSON asset and a 1 MiB file at 1, 4 and 16 clients. Warm and fresh connection cells are separate for direct HTTP/1.1 and TLS-over-TCP HTTP/1.1. Static preflight checks content, timed requests check HTTP and TLS behavior, and the receipt records full handshakes and verified connection reuse. The runner alternates arm order between blocks, preserves every request observation in the compressed file, and uses the [frozen paired confidence bounds](acceptance-gates.md#sampling-and-verdicts) per cell. The run writes its manifest before measuring and exits with `0` for `PASS`, `1` for `FAIL`, or `2` for `BLOCKED`.

The managed workload reuses the existing local synthetic app and the established standalone lease, streaming and MCP fixtures. Both modes and both transport profiles exercise launch and session reuse, paced upload, finite and concurrent SSE, scoped tool discovery and invocation, cancellation, reconnection and graceful shutdown. Managed outcomes here establish fixture compatibility. The managed workflow's existing local fixture uses the legacy process mode and scoped bearer authentication.

## Functional verification

Serving revision `d5f5be796e4f77ebf54bff1214da3f11ed4b4d8a` passed 800 conventional Python tests on the local host, with 11 skips in the selected environment. One test and one file that use wildcard listeners were selected separately and passed both tests in a disposable Linux container with networking disabled. This conventional run preceded six supplemental passing tests covering all three advertised MCP versions in both modes. Focused ASGI, authorization and mTLS body tests passed 69 checks. Direct and adapted browser runs each passed seven checks. The installed wheel started and drained in both modes on private test listeners.

## Measured comparison

The [compressed raw receipt](../../benchmarks/results/2026-12-22-asgi-waypoint.jsonl.gz) records a short run of four alternating blocks with 120 requests per cell per arm and one managed repetition per arm and transport. It ran in 216.57 seconds on the Apple M4 Max macOS 26.5.1 ARM64 reference host using CPython 3.12.15, Uvicorn 0.54.0 and nginx 1.31.7. The engine and runner source digests were verified before and after the run. The receipt pins the per-arm verified frontend configuration, fixture digests, startup mode observations, request measurements and normalized outcomes. The archive SHA-256 is `4c7af0d1af3b448b13678fe12782ed50aad400eda8f2bd8548da165a7e02e416`.

```sh
.venv/bin/python scripts/benchmark_asgi_waypoint.py \
  --blocks 4 --requests 120 --managed-repetitions 1 \
  --output asgi-waypoint-short.jsonl.gz
```

All 34,560 timed static requests succeeded. Each arm completed all 72 trials per transport profile with the required warm or fresh connection behavior, and the secured profile observed 8,640 full TLS 1.3 handshakes across both arms. All four managed profiles passed. They verified the same upload digest and 12-event finite response, observed upstream cancellation, reconnected to the same child, and completed all 12 drain events before child exit. The direct and adapted modes retained the fixture's scoped tool authorization and revocation behavior.

| Profile | Timed successes per arm | Adapted/direct throughput, median across cells (range) | Adapted/direct CPU per success, median across cells (range) |
| --- | ---: | ---: | ---: |
| Direct loopback HTTP/1.1 | 8,640 | 0.948 (0.694–1.254) | 1.088 (0.990–1.583) |
| Verified TLS 1.3 HTTP/1.1 | 8,640 | 1.102 (0.729–1.465) | 1.002 (0.866–1.458) |

Ratios are descriptive medians of each cell's paired point estimates. **Frozen conventional performance remains `BLOCKED`** for all 36 cells. Four complete blocks support no acceptance confidence interval, and 120 samples per arm and block leave P99 unset. The observed spread warrants the full paired run before declaring parity. The four blocks took 24–49 seconds of timed request work each. The median observed rate projects about 73 minutes of timed request work for the full matrix, before setup and managed checks. This receipt qualifies the exercised functional paths and preserves their timing observations for the next matched run.

### Context-only serving revision

The [second raw receipt](../../benchmarks/results/2026-12-22-asgi-waypoint-context-only.jsonl.gz) repeats the same screen on `8655be41d15a7af73fb2aa5427e9286541b06329`, which avoids constructing optional telemetry when no observer is configured. The run took 149.66 seconds. The source and runner digests matched before and after the run. The receipt SHA-256 is `9671a77c2bfb0aeee2c25c4f3925380216acdb9510a8571627d0eb52c1d9347c`. On this revision, the conventional local suite passed 807 tests with the same skips and separate network-test selection. The adapted browser suite passed seven tests.

All 34,560 timed requests passed, with 8,640 verified full TLS 1.3 handshakes. All four live managed profiles passed, including the reconnect, drain and revocation checks. The one-minute system load averages at the start and end were 8.85 and 9.19 on 16 logical CPUs. The first run's corresponding values were 14.97 and 15.13. Each receipt therefore describes its own paired sample under the observed shared-host load.

| Profile | Adapted/direct throughput, median across cells (range) | Adapted/direct CPU per success, median across cells (range) |
| --- | ---: | ---: |
| Direct loopback HTTP/1.1 | 1.028 (0.805–1.232) | 1.000 (0.833–1.333) |
| Verified TLS 1.3 HTTP/1.1 | 0.785 (0.609–1.017) | 1.066 (0.708–1.500) |

Conventional performance remains `BLOCKED` on the final serving revision for all 36 cells. The secured throughput point estimates warrant investigation under controlled load. Within the repeated direct control alone, the median relative throughput range across cells was 13.2% on loopback and 11.0% on verified TLS. Every direct-control cell exceeded a 5% relative range across the four blocks. This makes the short ratios unsuitable for attributing a regression to the adapter. The sample also falls short of both the 20 paired blocks and 1,000 per-arm successful requests per cell per block required for the frozen confidence and P99 checks. At the median completed block's observed rate, the full matrix would take about 57 minutes of timed request work on this host before setup and managed checks.

## Controlled reference run

The follow-up uses a fresh standard `ubuntu-24.04` x86-64 runner for this benchmark alone. The Mac screening host had competing local work. Both arms and the direct-control repeatability sample run on the same pinned Linux VM with fixed dependencies and the same isolated fixtures. Treat the earlier macOS receipts as screens. The runner records its CPU, kernel, nginx build, per-arm load and aggregate CPU ticks including steal time. On Linux, process CPU comes from cumulative user and system ticks in `/proc/<pid>/stat`, and RSS comes from resident pages in the same record. The receipt records the tick resolution. Low-resolution or unavailable data cannot establish parity.

The direct-control preflight uses eight counterbalanced pairs with 120 requests per cell and arm. Inspect repeat/direct throughput outside the descriptive interval from 0.95 to its reciprocal and retain all findings. The preflight establishes repeatability and has no qualification verdict. A fixture or integrity failure stops the job before candidate timing. The full comparison uses the frozen 20 paired blocks with 1,000 successful requests per cell and arm per block required for P99. It retains all attempted outcomes, including path errors. No blocks are replaced automatically and the same frozen paired bounds apply.

The earlier context-only Mac receipt showed the largest TLS gaps in blocks one and two, with opposite arm order. The slowest worker intervals explain the trial wall times. Of the 8.83 seconds of adapted excess across these two blocks, roughly 7.32 seconds accrued before the first response byte after subtracting TCP and TLS setup, 1.32 seconds during the remainder of the response, and 0.08 seconds in TLS handshakes. The 1 MiB workloads accounted for roughly 89% of the excess. The receipts localize the delay within the measured request path. They leave client scheduling, nginx, the upstream hop and application processing unresolved.

A separate [nginx timing diagnostic](../../benchmarks/results/2026-12-22-asgi-tls-edge-diagnostic.jsonl.gz) ran 2,560 verified TLS requests for a 1 MiB file at 16 clients, with warm and fresh sessions in four counterbalanced blocks. A temporary nginx access log correlated a synthetic request number with nginx request duration and upstream connect, header and response durations. Five requests exceeded 100 ms to first byte, all on the direct path in one warm block. For those requests nginx reported 3–12 ms to upstream headers and 38–42 ms total request time. The adapter-specific slowdown from the initial screen did not recur in this diagnostic. These local observations use shared-host load and extra instrumentation and are separate from qualification.

### First full run

[App Engine Actions run 51249289835](https://github.com/yongk802/app-engine/actions/runs/51249289835) completed all 20 blocks and 1,440,000 measured requests with zero HTTP errors. All four managed profiles passed. The runner used AMD EPYC 7763 x86-64, Linux 7.0.0-1020-azure, CPython 3.12.15 and nginx 1.24.0. One-minute VM load at arm completion ranged from 1.51 to 2.52 on four logical CPUs, with zero reported CPU steal. In the [direct repeatability receipt](../../benchmarks/results/2026-12-23-asgi-controlled-repeatability.jsonl.gz), 37 of 144 plaintext pairs and 32 of 144 TLS pairs were outside the descriptive throughput band. The full-run intervals use all 20 paired blocks.

All 18 plaintext cells and 15 of 18 TLS cells passed. Among valid TLS cells, the median of adapted/direct throughput point estimates was 1.002 and the median P99 ratio was 1.001. The lowest throughput confidence bound was 0.967 and the highest P99 confidence bound was 1.080, within the frozen thresholds. The previously observed broad TLS throughput deficit did not recur in these valid cells.

The [first full raw receipt](../../benchmarks/results/2026-12-23-asgi-controlled-first-run.jsonl.gz) records a failed overall verdict. For every block in each of the three single-client warm TLS workloads, both arms made an extra handshake precisely at timed request 1,000. The warm-up request plus the first 999 timed requests reached [nginx's default client keepalive limit](https://nginx.org/en/docs/http/ngx_http_core_module.html#keepalive_requests). That violated the required connection state, so those cells have no qualifying timing estimates.

The corrected benchmark fixture explicitly allows 4,096 requests on each frontend keepalive connection. The live regression test covers one warm-up plus 1,000 timed requests and confirms one TCP connection. Both arms use the same fixture and retain the frozen request counts and thresholds. The rerun starts again from the direct-control preflight.

### Corrected full run

[App Engine Actions run 51279521630](https://github.com/yongk802/app-engine/actions/runs/51279521630) completed at revision `93d4683c12124c9100e3853a19724f14eb038447`. The fresh VM reported the same CPU model, kernel and nginx release as the first full run. Its one-minute load at arm completion ranged from 1.37 to 2.50 on four logical CPUs, with zero reported CPU steal. The [direct repeatability receipt](../../benchmarks/results/2026-12-23-asgi-controlled-corrected-repeatability.jsonl.gz) contains eight valid pairs per cell. Of 144 ratios per profile, 37 plaintext and 30 TLS ratios fell outside the descriptive control band.

The [corrected full raw receipt](../../benchmarks/results/2026-12-23-asgi-controlled-corrected.jsonl.gz) contains 20 complete pairs for every cell. All 1,440,000 timed requests succeeded, there were no connection-verification failures, and both arms recorded exactly 180,000 fresh, full TLS 1.3 handshakes each. All four managed profiles passed. The artifact and revision were verified, and the paired medians and bootstrap endpoints were recomputed from the trial records.

| Profile | Passing cells | Inconclusive cells | Median throughput ratio across cells | Median P99 ratio across cells |
| --- | ---: | ---: | ---: | ---: |
| Loopback HTTP/1.1 | 16 | 2 | 0.9974 | 1.0017 |
| Verified TLS 1.3 HTTP/1.1 | 17 | 1 | 0.9974 | 1.0054 |

The earlier broad TLS throughput drop did not recur under controlled load. The remaining TLS cell had a throughput point estimate of 1.0004, with a confidence interval crossing the acceptance bound. In the corrected cold TLS measurements, 1,495 direct and 1,308 adapted requests took at least 100 ms to the first response byte. Those counts describe tails and carry no additional performance verdict.

| Inconclusive cell, all warm engine identity | Point estimates | Bounds outside acceptance | Required bound |
| --- | --- | --- | --- |
| Plaintext, one client | Throughput 0.960, CPU 1.062 | Throughput lower 0.94852, CPU upper 1.11001 | Throughput lower ≥0.95, CPU upper ≤1.10 |
| Plaintext, 16 clients | P99 0.994 | P99 upper 1.10176 | P99 upper ≤1.10 |
| Verified TLS, 16 clients | Throughput 1.000, CPU 1.033 | Throughput lower 0.94902, CPU upper 1.10046 | Throughput lower ≥0.95, CPU upper ≤1.10 |

**Measured verdict `BLOCKED`.** The three intervals crossed the frozen acceptance bounds. All other cells passed the benchmark criteria.

Archive SHA-256 digests are `b8a5a50cb055894838568f356bc80446b7f51f173c81517e8095e8aee29e381a` for the corrected repeatability run and `86b728799bc975c7c44e90fe15351e8328fb4af2a0641f940edbf93a25a5dd7b` for the corrected full run.

### Owner acceptance

On 2026-12-23, the project owner accepted the three warm engine-identity cells listed above as passing for the standalone Uvicorn waypoint. That decision satisfies the performance gate for `atrium-yzhv0r.10`. The measured verdict and raw receipts remain the record of the controlled run. Subsequent transport qualification uses the frozen acceptance bounds.
