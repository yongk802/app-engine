# Standalone HTTP/1.1 baseline

The initial run measured App Engine 0.3.6 at commit
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445` on December 22, 2026. The host was an
Apple M4 Max with 16 logical CPUs and 64 GiB of RAM running macOS 26.5.1 ARM64.
The client and server shared that host. The engine and its dependencies ran
with CPython 3.12.15 and the published lockfile. The [JSON receipt][receipt]
contains the lockfile hash, dependency versions, and all timed requests.

## Reproduce

From the App Engine checkout containing this document, create a disposable
worktree at the measured engine revision and copy only the benchmark harness
into it. The harness did not exist in the original engine release.

```sh
benchmark_root="$(mktemp -d)"
git worktree add --detach "$benchmark_root" 1d0b1a9e606b6025f9ea930b3b681e81ec1ea445
git show HEAD:scripts/benchmark_transport.py > "$benchmark_root/scripts/benchmark_transport.py"
cd "$benchmark_root"
shasum -a 256 scripts/benchmark_transport.py
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/benchmark_transport.py \
  --requests 200 --concurrency 8 --repetitions 3 --payload-bytes 1048576 \
  > transport-http1.json
```

Compare the harness digest with the receipt's `harness_sha256`. To measure a
later revision containing the harness, run the last two commands in its
standalone worktree.

The runner requires POSIX process signals. It starts the normal `engine.py`
entry point on a kernel-assigned loopback port and supplies a temporary home,
state root, and static app. It times the engine identity API plus 1 MiB JSON and
binary file responses served by the app on its isolated origin. The client
requests identity encoding and uses one HTTP/1.1 connection pool per worker.

Warm trials prime each worker's pool before timing. Cold trials disable
keep-alive. A pinned HTTPX/httpcore trace records successful TCP connects and
their elapsed time. An unverified connection mode makes the command fail.
Ordinary termination signals allow the runner to stop Uvicorn and remove its
temporary state. Each sample records the negotiated HTTP version, status,
body size, first body byte, total latency, and request errors. Throughput uses
the elapsed time for the entire worker cohort. Child CPU time covers the
complete engine run, including startup, warmups, and shutdown. Trial summaries
use nearest-rank quantiles and leave P95, P99, and P99.9 unset below 20, 100,
and 1,000 successful samples respectively. Those cutoffs only allow descriptive
reporting. Qualification needs a larger sample and a variability analysis.

## Observed results

Each row summarizes three trials of 200 requests at concurrency eight. Ranges
are the lowest and highest observed successful throughput. Latency columns
are medians of the three trial percentiles.

| Workload | Connections | Successful req/s | P95 first body byte | P99 total |
|---|---|---:|---:|---:|
| Engine identity JSON | Warm | 710–926 | 14.1 ms | 16.1 ms |
| Engine identity JSON | Cold | 430–576 | 18.7 ms | 24.6 ms |
| 1 MiB static JSON | Warm | 95–192 | 36.1 ms | 172.5 ms |
| 1 MiB static JSON | Cold | 101–166 | 37.5 ms | 154.8 ms |
| 1 MiB file | Warm | 134–191 | 29.2 ms | 93.0 ms |
| 1 MiB file | Cold | 116–149 | 41.0 ms | 106.3 ms |

All 3,600 timed requests returned HTTP/1.1 200. The JSON and binary app
assets returned their configured size. The 1,800 cold requests each opened a
TCP connection. Warm requests reused their connections during the timed
trials. The server reached the readiness probe in 682 ms,
used 13.32 seconds of child CPU time across the run, and
completed graceful shutdown.

The receipt covers plaintext loopback HTTP/1.1, steady request concurrency,
and static data. It supplies the first incumbent comparison. Managed uploads
and execution, streamed events and cancellation, authenticated MCP, memory
and cleanup profiling, TLS, browser negotiation, and impaired links are later
benchmark stages.

[receipt]: ../../benchmarks/results/2026-12-22-transport-http1-baseline.json
