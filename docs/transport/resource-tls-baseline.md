# Incumbent resource and HTTPS/TCP baseline

This baseline measures two standalone App Engine paths on loopback. The first
connects directly to stock Uvicorn over plaintext HTTP/1.1. The second connects
to an isolated nginx edge over verified TLS 1.3 and HTTP/1.1, with Uvicorn still
serving the app over loopback HTTP/1.1. The TLS cohort includes the added proxy
hop and its resource cost.

The engine source matches App Engine 0.3.6 at release commit
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. The [raw receipt][receipt]
records the benchmark checkout, harness and lockfile digests, dependency and
TLS-provider versions, negotiated protocol, cipher and certificate fingerprints,
host load, and each raw sample. The host was an Apple M4 Max with 16 logical
CPUs and 64 GiB of RAM, running macOS 26.5.1 ARM64 and CPython 3.12.15.

## Reproduce

In the standalone worktree containing this report, prepare the locked environment
with a POSIX host and an nginx build that supports TLS 1.3. Run the matched
comparison with the same workload settings:

```sh
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/benchmark_transport_capacity.py \
  --levels 1,4,16 --requests 120 --repetitions 3 --payload-bytes 1048576 \
  > transport-resource-tls.json
```

The runner uses four fresh engine instances, one for the static workloads and
one for the managed workloads in each transport cohort. Every listener binds
to loopback. Nginx uses a task-owned configuration, one process, temporary
certificates, and a client trust store scoped to the benchmark. It preserves
the request authority and replaces the forwarding headers. Request and
response buffering are disabled. The upstream pool holds at most 32 idle
connections. TLS session resumption and early data are disabled. The engine
trusts loopback forwarding headers only in the HTTPS edge cohort. The managed
fixture uses the local legacy process mode on this host.

## Measurement method

- The static trials cover engine identity JSON, 1 MiB JSON, and 1 MiB file
  responses at 1, 4, and 16 clients. Warm trials prime one keep-alive connection
  per client. Cold trials open a fresh connection per request. Transport traces
  verify actual reuse, TCP connects, and full TLS handshakes.
- Request latency ends after reading the response body. Time to first byte uses
  the first response-body chunk. The receipt includes request and byte rates,
  protocol and status, and nearest-rank P50, P95 and P99 where sample counts
  support them. P99.9 is unset for 120-request trials.
- CPU time is the change in process CPU time reported by `ps` over each timed
  workload. The receipt also expresses that change as a percentage of one CPU
  core. Resident memory is sampled per process in KiB. Engine, edge, and
  managed-child RSS describe separate processes.
- Connection memory deltas compare RSS before opening a cohort and while the
  expected frontend connections remain reusable. Stream memory deltas compare
  warm, idle connections with the same connections after all managed streams
  emit their first event. Fixture probes confirm that those streams are still
  active after the sample. Signed deltas include allocator and sampling
  variability. Released sockets or streams can leave retained process memory.
- The matched managed workloads repeat cold launch, warm session reuse, streamed
  upload, finite and paced SSE, concurrent streams, mixed short and long work,
  cancellation, lease cleanup, and scoped MCP discovery and invocation. Each
  resource stream additionally emits 24 events carrying 8 KiB of application
  payload at a 40 ms interval. The recorded throughput counts payload bytes.
- The reconnect probe interrupts a stream and opens a fresh client in the same
  gateway session, confirming the original child. The drain probe signals
  Uvicorn after the first event, and verifies the complete response, engine
  shutdown, and managed child exit. In the HTTPS run the edge stays alive during
  drain. After clients close, nginx receives SIGQUIT and is reaped.

## Observed results

The run recorded **12,960 successful static requests** across 108 trials.
All **3,240 cold HTTPS requests** negotiated full TLS 1.3 handshakes with
HTTP/1.1 ALPN. The client observed handshake latency of
**1.33 (0.46–7.18) ms**, expressed as median and observed range.
TCP connect timing was 1.09 (0.20–10.50) ms for direct Uvicorn and
1.15 (0.22–12.25) ms through the TLS edge. The measured edge was
`nginx/1.31.7` with `OpenSSL 4.0.3 29 Sep 2026 (running with OpenSSL 4.1.0 23 Oct 2026)`.

At concurrency four, successful requests per second were as follows. Entries
show the median and range across the three repeated trials. The cohorts ran
sequentially on the shared host.

| Workload | Uvicorn warm | HTTPS warm | Uvicorn cold | HTTPS cold |
|---|---:|---:|---:|---:|
| Engine identity | 1,628 (1,597–2,292) | 1,694 (1,434–2,169) | 1,076 (1,059–1,586) | 797 (687–941) |
| 1 MiB JSON | 422 (384–610) | 344 (300–407) | 336 (335–490) | 289 (242–296) |
| 1 MiB file | 461 (452–565) | 346 (344–348) | 390 (377–485) | 293 (269–302) |

For cold identity requests at concurrency four, the trial P99 latencies were
5.96 (3.64–6.00) ms for direct Uvicorn and 6.24 (5.21–8.36) ms for HTTPS over TCP.

### Managed workload and resource observations

| Measurement | Direct | HTTPS over TCP |
|---|---:|---:|
| 1 MiB upload latency, ms | 3.46 (3.33–3.52) | 3.66 (3.65–3.68) |
| First finite SSE event, ms | 6.97 (6.64–7.52) | 6.83 (6.82–7.28) |
| Scoped MCP discovery, ms | 1.46 (1.37–1.85) | 1.59 (1.36–1.63) |
| Scoped MCP tool invocation, ms | 7.95 (7.39–8.68) | 8.11 (7.74–8.54) |
| Uvicorn RSS change per warm-pool connection, KiB at 16 | 0.00 (0.00–0.00) | 0.00 (0.00–0.00) |
| Edge RSS change per warm-pool connection, KiB at 16 | — | 0.00 (0.00–0.00) |
| Uvicorn RSS change per active stream, KiB at 16 | 0.00 (0.00–16.00) | 0.00 (0.00–16.00) |
| Edge RSS change per active stream, KiB at 16 | — | 4.00 (0.00–25.00) |
| Child RSS change per active stream, KiB at 16 | 0.00 (0.00–24.00) | 0.00 (0.00–24.00) |

The connection samples followed the static traffic, with allocator and pool
memory already warmed. A zero RSS delta means the process RSS stayed at the
same sampled value. Use the raw before, during, and after measurements to
interpret these deltas and the variability across concurrency levels. The
receipt also records phase CPU time and useful stream bytes per second.

Both paths completed all 12 events of an in-flight stream after Uvicorn received
SIGTERM and then exited the managed child. Signal to engine exit was
709 ms direct and
666 ms through the TLS edge.
A new client recovered the existing gateway session and reached the same
managed child in both paths. Each nginx fixture exited cleanly after its
clients closed.

## Scope of the receipt

The receipts cover same-host TCP, one managed fixture, and certificate-verified
HTTPS with HTTP/1.1. Managed SSE streams are distinct from MCP tool responses.
The MCP server returned finite JSON. The separate [managed baseline][managed]
explains the authentication and session checks. The fixtures give repeatable
offered load. Sustained saturation, process isolation on the Linux broker,
impaired networks, TLS resumption, and other TLS policy profiles have separate
qualification stages.

[managed]: managed-http1-baseline.md
[receipt]: ../../benchmarks/results/2026-12-22-transport-resource-tls.json
