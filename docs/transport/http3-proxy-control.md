# Conventional HTTP/3 proxy control

The control runs the original standalone App Engine 0.3.6 source at
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. Caddy and nginx each forward
HTTP/1.1 to the same loopback Uvicorn process within each trial. The client
measures nginx HTTPS with HTTP/1.1, Caddy HTTPS with HTTP/2, and Caddy HTTP/3.
The Caddy arms isolate the client-facing protocol change within the same
proxy implementation. The nginx arm repeats the prior HTTPS edge policy
on the new test platform.

The three arms use the [isolated network lab](network-lab.md) with a fresh
container per run. The workloads run unprivileged in private client and
server network namespaces. The proxies listen only on the lab server's test address.
Docker publishes zero ports. Both proxies in a run use the same disposable,
certificate-verified TLS 1.3 certificate chain with a P-256 leaf. Each run
generates a fresh key pair. Early data and TLS session resumption are disabled.
Caddy's administration listener is disabled. The synthetic managed backend
uses the fixture's legacy process mode inside the disposable container.

The Mac host was an Apple M4 Max with 16 logical CPUs and 64 GiB of memory.
Its ARM64 Rancher Desktop Linux VM had four vCPUs and approximately 5.8 GiB
of RAM. All arms ran sequentially with Caddy 2.11.9, nginx 1.28.3, CPython
3.12.16, and the engine's locked dependencies. PycURL 7.45.7 uses libcurl
8.23.0 with GnuTLS 3.8.14, ngtcp2 1.22.1, and nghttp3 1.13.1. The receipts
record the immutable image, source archive digest, tool versions, network
checks, proxy settings, and per-request measurements.

## Reproduce

From the standalone App Engine checkout with Docker and the pinned engine
commit available, use a fresh output directory.

```sh
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/run_http3_proxy_control.py /tmp/app-engine-http3-control-results
```

The runner saves each gzip-compressed JSON receipt before moving to the next
arm. It returns a failing status if any lab check or workload does not pass.
The Dockerfile pins the source and runtime dependencies used to build the
independent client. The runner preserves the original engine archive and
stages benchmark-only code separately. The published PycURL driver has a
static-gate annotation documenting how upload errors reach the waiting
response. Replacing its annotated exception comment with the measured
comment, `# noqa: BLE001 - propagate errors from the upload iterator`,
reproduces the recorded driver digest.

## Comparison scope

The clean static workload uses the baseline fixture IDs `small_json`,
`large_json`, and `file_download` at 1, 4, and 16 clients. The JSON and file
assets each contain 1 MiB. Each combination uses 120 requests in each of three
trials, with separate warm and cold connection modes. The client checks the
body of each static asset before the timed trials and checks status and body
length during measurement. Every timed request checks the libcurl response
protocol. Warm samples must reuse the primed connection, and cold samples
must each create a connection. First-byte latency starts at dispatch and
ends at the first response body bytes.

The clean managed tests reuse the [standalone managed fixture][managed]
and check approval, four sessions, streamed upload integrity, complete SSE
delivery, a paced reader, overlap, upstream cancellation, same-child
continuity, cleanup, and scoped MCP discovery, invocation, and revocation.
The pinned MCP workload returns finite JSON. The SSE measurements are from
managed application routes.

The [historical measurements][baseline] used macOS loopback, HTTPX/Python
TLS, and nginx 1.31.7 with OpenSSL. The lab uses Linux virtual Ethernet,
libcurl/GnuTLS, and an older nginx release. The lab also groups clean
static and managed workloads in the same engine instance. Comparison to the
historical absolute values is descriptive. Protocol-to-protocol comparisons
use the common lab platform. The Linux nginx HTTP/1.1 arm anchors the
existing TLS topology. A verified nginx HTTP/2 control remains a separate
requirement for later qualification if the selected comparator supports it.

The [acceptance criteria][gates] require at least 200 successes for P95,
1,000 for P99, and 10,000 for P99.9. The clean receipt leaves these
per-trial fields null at 120 samples. The primary impaired profile
measures one eight-epoch block per arm using seed 20261222. That provides
a descriptive P95 when the workload conforms. CPU time and RSS snapshots
describe the scoped processes. Peak RSS, per-connection memory, and
per-stream memory are outside this control. The later qualification pass
requires independent paired blocks and confidence bounds.

## Observed clean results

All **19,440 static requests** succeeded across 162 trials. All nine
managed repetitions passed, including upstream cancellation and scoped MCP
authorization. The private lab recorded zero queuing-discipline drops
during these clean runs.

Static throughput below is median successful requests per second from
three trials at concurrency four. The raw receipts also cover concurrency
one and 16.

| Workload | Mode | Historical Uvicorn | Historical nginx H1 | Lab nginx H1 | Caddy H2 | Caddy H3 |
|---|---|---:|---:|---:|---:|---:|
| `small_json` | warm | 1,628 | 1,694 | 4,068 | 1,768 | 2,698 |
| `small_json` | cold | 1,076 | 797 | 39 | 29 | 38 |
| `large_json` | warm | 422 | 344 | 281 | 108 | 248 |
| `large_json` | cold | 336 | 289 | 33 | 20 | 33 |
| `file_download` | warm | 461 | 346 | 175 | 90 | 260 |
| `file_download` | cold | 390 | 293 | 29 | 21 | 32 |

At concurrency four, pooled warm identity-response median first-byte latencies
were 0.95 ms for lab nginx H1, 1.79 ms for Caddy H2, and 1.24 ms for
Caddy H3. Caddy H3 served about 1.5× the H2 throughput on warm identity
requests and 2.9× on warm file downloads. Lab nginx H1 served the most warm
identity requests. Frontend connection reuse mattered more than protocol
selection for throughput across these clean conditions.

Managed measurements are median milliseconds across three repetitions.

| Workload | Historical Uvicorn | Historical nginx H1 | Lab nginx H1 | Caddy H2 | Caddy H3 |
|---|---:|---:|---:|---:|---:|
| 1 MiB upload | 3.46 | 3.66 | 8.08 | 11.38 | 8.04 |
| First finite SSE event | 6.97 | 6.83 | 11.00 | 12.04 | 8.77 |
| Client close to upstream cancellation | 0.85 | 1.02 | 3.58 | 1.80 | 0.83 |
| Scoped MCP discovery | 1.46 | 1.59 | 2.76 | 3.49 | 1.92 |
| Scoped MCP invocation | 7.95 | 8.11 | 13.19 | 21.82 | 9.05 |

## Handshake and fallback

The independent libcurl CLI requested strict HTTP/3 and received a
certificate-verified HTTP/3 200 response over QUIC with TLS 1.3. The clean
probe reached application-connect at 29.60 ms. Caddy's H2 probe recorded
ALPN `h2` at 32.24 ms and an `Alt-Svc` advertisement for H3. Lab nginx
recorded ALPN `http/1.1` at 32.34 ms. The CLI reported AES-128-GCM for
Caddy and AES-256-GCM for nginx.

Across 3,240 fresh static connections per arm, median libcurl
application-connect timing was 29.58 ms for lab nginx H1, 35.23 ms for Caddy
H2, and 28.22 ms for Caddy H3. The QUIC and TCP timelines account for setup
differently. The report uses total time to application-connect for
cross-protocol comparisons. For historical context, the prior macOS nginx
run reported a 1.33 ms median incremental TLS handshake. The corresponding
incremental TCP TLS phase was 25.10 ms for lab nginx and 29.33 ms for Caddy
H2. The Linux client and VM differences affect absolute cold-start rates.

With the lab's UDP drop filter active, the strict HTTP/3 probe reached its
three-second timeout without an HTTP response. The automatic client got a
certificate-verified 200 over TCP with ALPN `h2` and still received the H3
advertisement. Its application-connect time was 128.69 ms, including the
fallback decision. The IPv4 filter counted three additional UDP drops
during these probes.

## Managed traffic under packet loss

Each arm completed eight epochs, 512 independent short requests, 32
48-event SSE streams, and eight paced 1 MiB uploads. All payload checks and
lease cleanup checks passed. Every epoch met the required overlap. Even
when overlap ended at the final upload chunk, each epoch included at least
49 scheduled arrivals and 36 issued requests. The measured RTT increase
was 50.61–50.67 ms. The lab configured 1% independent loss in each direction
and its 1,200-packet UDP round-trip probe delivered 1,175 packets in each
run. The packet mix varied by arm.

Request latency starts at the scheduled arrival and ends when the response
completes. Queue time measures actual enqueue to issue. Issue-to-completion
starts when the request is handed to the HTTP client. Each latency column
reports its own distribution in milliseconds.

| Frontend | Successful shorts | P50 | P95 | Queue P95 | Issue-to-completion P95 | Mixed block seconds |
|---|---:|---:|---:|---:|---:|---:|
| Lab nginx H1 | 512/512 | 57.3 | 254.1 | 109.7 | 156.2 | 14.40 |
| Caddy H2 | 512/512 | 99.4 | 1,669.1 | 1,496.5 | 441.9 | 20.12 |
| Caddy H3 | 512/512 | 58.6 | 1,586.4 | 1,433.7 | 155.1 | 17.51 |

The Caddy arms each retained one multiplexed connection per logical client
throughout the block. The nginx clients could each use up to four
connections concurrently. They opened 21 connections across their four
pools over the block, including the four priming connections. The
HTTP/3 P95 was about 5% lower than Caddy H2 and 6.2× the nginx H1 P95
in this block. The H3 queue distribution shows where much of the tail
latency accumulated. The comparison includes different frontend connection
pooling policies and one realization of packet loss.

| Frontend | Proxy CPU seconds | Uvicorn CPU seconds | Managed child CPU seconds | Client CPU seconds | Proxy ending RSS, MiB |
|---|---:|---:|---:|---:|---:|
| Lab nginx H1 | 0.25 | 1.77 | 0.52 | 1.39 | 7.7 |
| Caddy H2 | 0.61 | 1.81 | 0.54 | 8.51 | 49.7 |
| Caddy H3 | 1.22 | 2.43 | 0.76 | 1.47 | 50.8 |

## Raw receipts

- Clean static and managed workloads. [nginx H1][cleanh1], [Caddy H2][cleanh2], [Caddy H3][cleanh3]
- Matched mixed workload under impairment. [nginx H1][primaryh1], [Caddy H2][primaryh2], [Caddy H3][primaryh3]
- UDP-blocked negotiation. [Caddy fallback][fallback]

[baseline]: resource-tls-baseline.md
[managed]: managed-http1-baseline.md
[gates]: acceptance-gates.md
[cleanh1]: ../../benchmarks/results/2026-12-23-http3-proxy-control/clean-nginx_h1.json.gz
[cleanh2]: ../../benchmarks/results/2026-12-23-http3-proxy-control/clean-caddy_h2.json.gz
[cleanh3]: ../../benchmarks/results/2026-12-23-http3-proxy-control/clean-caddy_h3.json.gz
[primaryh1]: ../../benchmarks/results/2026-12-23-http3-proxy-control/primary-nginx_h1.json.gz
[primaryh2]: ../../benchmarks/results/2026-12-23-http3-proxy-control/primary-caddy_h2.json.gz
[primaryh3]: ../../benchmarks/results/2026-12-23-http3-proxy-control/primary-caddy_h3.json.gz
[fallback]: ../../benchmarks/results/2026-12-23-http3-proxy-control/fallback-caddy_h3.json.gz
