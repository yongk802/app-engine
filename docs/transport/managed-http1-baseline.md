# Standalone managed HTTP/1.1 baseline

The managed run exercised App Engine 0.3.6 on December 22, 2026. The engine
source matched release commit `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`.
The recorded checkout `d2cef092dc1ddf0d29be9d22627ba1a9633c0248` also
contains the benchmark fixture. The [JSON receipt][receipt] includes the
source revision, harness and fixture digests, dependency versions, and
raw measurements for every repetition.

The client and engine shared an Apple M4 Max with 16 logical CPUs and 64 GiB
of RAM, running macOS 26.5.1 ARM64 with CPython 3.12.15. The runner started a
fresh engine on a kernel-assigned loopback port with a disposable home, app
root, and state. The synthetic managed process used the engine's legacy
process mode for the macOS fixture. The process was previewed, approved,
opened, and released through the normal launcher APIs.

## Reproduce

Run the managed benchmark from the standalone checkout containing this
document. To replay the exact engine checkout in the receipt, stage only the
managed benchmark runner into a disposable worktree at the recorded revision.
That revision already has the fixture and the plain HTTP/1.1 driver.

```sh
benchmark_root="$(mktemp -d)"
git worktree add --detach "$benchmark_root" d2cef092dc1ddf0d29be9d22627ba1a9633c0248
git show HEAD:scripts/benchmark_managed_transport.py > "$benchmark_root/scripts/benchmark_managed_transport.py"
cd "$benchmark_root"
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/benchmark_managed_transport.py \
  --repetitions 5 --sessions 4 --upload-bytes 1048576 \
  --event-count 12 --event-interval-ms 25 --slow-read-ms 40 \
  > transport-managed-http1.json
```

The runner requires POSIX process signals. To measure a later revision that
contains the benchmark runner, run the last two commands in its standalone
worktree. The receipt's `harness_sha256`, `base_harness_sha256`, and
`fixture_sha256` identify the exact scripts used.

## Observed results

Each repetition opened four distinct gateway sessions under the same local
owner. One cold launch started a managed child, and each warm open retained
that launch and child PID. The client sent each 1 MiB upload through the managed
proxy using a generator that supplied 64 KiB chunks. The child independently checked the upload's byte
count and SHA-256.

The finite and slow-reader SSE streams each delivered 12 events. The slow
reader paused 40 ms between events with 32 KiB of payload per event. Four
concurrent streams overlapped on the same managed child. The mixed workload
delivered a 48-event stream and three short requests on sibling sessions.
The receipt preserves each event arrival and request latency.

| Measurement | Samples | Median ms | Observed range ms |
|---|---:|---:|---:|
| Cold launch to ready | 5 | 222.31 | 164.98–227.21 |
| Warm session open | 15 | 7.93 | 5.22–8.63 |
| 1 MiB streamed upload | 5 | 4.24 | 2.89–4.38 |
| Finite SSE first event | 5 | 9.25 | 6.22–9.34 |
| Finite SSE completion | 5 | 300.68 | 294.70–304.17 |
| Slow-reader SSE completion | 5 | 464.25 | 460.79–474.83 |
| Four simultaneous streams, common overlap | 5 | 288.02 | 286.29–296.49 |
| Mixed workload, long stream completion | 5 | 1,252.30 | 1,249.49–1,253.97 |
| Mixed workload, short request | 15 | 4.65 | 3.56–5.63 |
| Client close to observed upstream cancellation | 5 | 0.93 | 0.69–1.08 |
| Scoped MCP discovery | 5 | 1.69 | 1.22–1.98 |
| Scoped MCP tool invocation | 5 | 7.34 | 6.69–11.09 |
| Session release to verified child exit | 5 | 460.64 | 389.28–521.33 |

All five cancellations were observed by the upstream fixture before any
session was released. A health request through the same session then confirmed
that the original child PID was still serving requests. After explicit release of all four sessions, each launch
reported stopped, its child PID had exited, and the runtime reported zero
active launches. The engine completed graceful shutdown.

MCP negotiated protocol `2025-11-25`. An ephemeral scoped key could discover
and invoke the fixture's echo tool and received an explicit denial for an
ungranted tool. Discovery left the process cold in all repetitions. The
server returned one JSON result per measured tool call, without a session
header. Authenticated GET for an SSE stream returned 405. A request without
credentials and a request after revocation both returned 401. The tool
measurements cover finite JSON responses, and the cancellation measurements
cover the managed SSE proxy.

These are descriptive loopback samples from a shared host. The paced reader
and simultaneous streams document the offered workload. Sustained memory
and backpressure, matched TLS, and impaired-network trials are separate
qualification stages.

[receipt]: ../../benchmarks/results/2026-12-22-transport-managed-http1.json
