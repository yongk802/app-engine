# Standalone transport diagnostics

Use these signals in a restricted lab log to answer three questions. Did the
application start and drain? Which requests crossed the private TLS bridge?
Was a managed launch or write actually cleaned up? Collect an independent
client receipt when the answer depends on what the client received.

Set `APP_ENGINE_TRANSPORT_DIAGNOSTICS=1` on the standalone launcher for one run.
Unset it or set `0` to restore the original path. Other values fail startup.
This works with direct Uvicorn, `APP_ENGINE_ASGI_ADAPTER=1` or the
[separately enabled Go lab](http3-go-lab.md). It starts no exporter, creates
no route, and changes neither TLS policy nor listener defaults. Protect log
access, use a continuously drained local sink and limit retention. Keep
secrets and TLS key logs out of the capture. Provision an initial public
owner credential privately under the [launcher rules](../../README.md).
Existing credentials remain in place. Startup logs omit the credential.

## Read the records

The standalone process writes JSON on stderr after the prefix
`app-engine diagnostics ` (schema `app-engine.diagnostics.v1`). The edge
writes `app-engine edge diagnostics ` with schema
`app-engine.edge.diagnostics.v1` on graceful shutdown. A blocked sink can
lose records. Python allows 100 ms to drain its optional writer. Go shares
100 ms between both shutdown reports. A missing, truncated or inconsistent
record is a gap in the evidence. Save only validated, redacted fields.
Python submits the final application record before acknowledging the
terminal lifespan message. The host may exit as soon as it receives that
message. A stopped record alone cannot verify delivery of the acknowledgement,
process exit or socket release. Check all three separately.

| Signal | Operator interpretation and action |
|---|---|
| `runtime_ready` | FastAPI completed lifespan startup. Separately confirm launcher readiness and an authenticated loopback probe through the intended listener. Verify the actual client protocol and trust path. |
| `draining`, `stopped` | Stop admissions, let in-flight requests finish and check child exits. Require zero active requests, zero incomplete launches and released edge resources. Check the process and sockets independently after exit. |
| `failed`, missing final report or unmatched recovery counts | Hold promotion. Compare startup recovery attempts with confirmed reaping. Preserve unresolved ownership records and investigate the specific managed child before retrying. |
| `limited`, `failures`, gate occupancy, upload waits, invalid credits | Inspect 429/503 counts, provider limits, send waits and the client timeline. A 503 contributes to both counters. A wait can reflect normal backpressure. Investigate invalid credits before resuming. |
| `write_unknown`, cancellation, interrupted response or reconnect | Consult the [recovery rules](execution-recovery.md). Reconcile an ambiguous write against the original execution and revision before any new side effect. |
| Repeated errors or no successful client health check | Stop the lab trial, withdraw advertisement, drain the experimental listener and restore the verified [conventional profile](http3-go-lab.md). Recheck state, permissions and fresh and cached clients. |

Cardinality stays bounded by fixed labels for ingress, route family, HTTP
version, response status, outcome and runtime event. Final samples contain
the latest 32 exchanges and 32 runtime observations per engine plus at most
32 exchanges per edge. Client strings, raw routes, header values, body bytes,
keys and bearer credentials are excluded. Lengths and timings are aggregate
observations of ASGI calls. A terminal send return proves that the downstream
call returned. It cannot prove delivery or a durable write.

Join on the trusted request ID within one launch. Use the edge's local
connection number and per-connection request ordinal to distinguish
multiplexed work. These are synthetic identifiers. Use the edge frontend
protocol to classify HTTP/3, since the ASGI version describes the private
hop. Compare the two negotiated TLS records independently. Unknown or
resumed key groups give no evidence of hybrid exchange. A negotiated hybrid
group says nothing about certificate signature algorithms. The execution
tag uses a fresh per-engine key and cannot be used to resume work.
Background events can lack a parent request. An independent gateway request
has its own ID and must never be joined to the browser edge by timestamp.

## Reproduce the synthetic measurements

Use the clean revision in the accompanying records, pinned server environment
and verified curl with HTTP/3. Use a private temporary output directory outside
the checkout, with no TLS key logging. No publicly routable origin is needed.

```sh
umask 077
unset SSLKEYLOGFILE
export CGO_ENABLED=0 GOMAXPROCS=1 GOWORK=off GOTOOLCHAIN=local GOPROXY=off
(cd scripts/http3-edge && go build -mod=readonly -trimpath -p 1 -o "$OUT/edge" .)
"$SERVER_315/bin/python" -B scripts/verify_transport_diagnostics.py --edge "$OUT/edge" --curl "$CURL_H3"
"$SERVER_315/bin/python" -B scripts/benchmark_transport_observation.py
(cd scripts/http3-edge && go test -p 1 -mod=readonly -count=12 -run '^TestDiagnostics' -bench '^BenchmarkEdgeDiagnostics$' -benchtime=2000x -benchmem .)
```

Python alternates the order of enabled and disabled observers for 20 blocks
of 256 calls after 64 warm-ups per arm. The timer measures thread CPU time
with garbage collection paused. Go repeats each in-memory handler fixture
12 times and reports wall time and allocations. The programs use different
workloads and clocks. Neither is an end-to-end capacity measurement.

## Measured reference

At `60731af230feb3bcbc82aa1994a3aac3d877a509`, the [macOS ARM64
run](../../benchmarks/results/2026-12-30-readiness/signals-60731af.json) observed each of three
synthetic saves through preparation, commit and one repeated result.
All three modes checked a 1 MiB upload, ten ordered events, cancellation
on the same managed process and a 401 after revocation. Each engine reported
zero active requests at shutdown. Observed cancellation times were 3.905 ms
direct, 9.743 ms with the adapter and 2.504 ms through the edge. These
are individual observations on a shared host.

The Go sample joined the same execution across HTTP/1.1, HTTP/2 and HTTP/3.
Both hops reported TLS 1.3 and X25519MLKEM768 for each of the three steps.
The separate gateway succeeded with its own identity. The uncredentialed
browser request failed with 401. This result covers the controlled loopback
topology and synthetic role. Standard MCP remains [finite and
stateless](standard-mcp.md).

| Python fixture | Median added thread CPU per exchange |
|---|---:|
| Direct finite response | 8.87 µs |
| Adapter finite response | 10.61 µs |
| Direct 32-piece stream | 32.14 µs |
| Adapter 32-piece stream | 33.99 µs |

The Go bridge median changed from 4,748 to 5,872 ns per synthetic exchange
and from 3,256 to 3,968 bytes allocated (39 to 46 allocations). Keep
diagnostics opt-in. Compare [Python pairs](../../benchmarks/results/2026-12-30-readiness/observation-60731af.json)
and [Go batches](../../benchmarks/results/2026-12-30-readiness/diagnostics-go-60731af.json)
separately. The [focused regression run](../../benchmarks/results/2026-12-30-readiness/integrated-60731af.json)
records 566 passes and 17 warnings. None of these measurements qualifies
sustained capacity or a production listener.
