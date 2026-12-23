# Native HTTP/3 candidate trials

Bead `atrium-yzhv0r.7` compares executable candidates for the standalone
App Engine transport decision. The app, fixture, and HTTP/1.1 backends use
App Engine 0.3.6 at `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. The results
provide feasibility evidence for the later architecture decision and a
reference for the subsequent [qualification gates][gates].

| Candidate | Measured path | Operational boundary |
|---|---|---|
| Python | Hypercorn 0.18.0 and aioquic 1.10.0 terminate QUIC and call the original FastAPI application directly on loopback | One process and ASGI stream messages. Failure of the server process also stops the application host. TCP TLS and QUIC have separate TLS integrations in the same process. |
| Go | Go 1.27.2 and quic-go 0.67.0 terminate QUIC and hand requests to the standard Go reverse proxy, which streams over private HTTP/1.1 to Uvicorn | An owned binary and an additional request hop. TCP and UDP share the listener port. The bridge preserves authority and sets forwarding headers at the private hop. |
| Rust | Quinn 0.11.12, h3 0.0.9, and h3-quinn 0.0.12 with rustls 0.23.49 and AWS-LC terminate QUIC. Hyper streams over private HTTP/1.1 to Uvicorn | An owned binary and an additional request hop. This candidate has an H3 listener. Existing TCP ingress is the separate compatibility lane. |
| Caddy control | Caddy 2.11.9 terminates TLS and HTTP/2 or HTTP/3 and forwards HTTP/1.1 to the pinned Uvicorn backend | Independent, conventional proxy compiled with quic-go. |
| Uvicorn controls | The pinned release serves HTTP/1.1 directly on loopback. Under impairment, nginx 1.28.3 provides the secured HTTP/1.1 lane to the same pinned loopback server. | The direct run captures the cost of the engine without an edge. The nginx lane is the secured comparator under loss. |

Native bridge trials use ordinary HTTP/1.1 serialization on a local socket.
They keep the backend's existing loopback gate and use the same application
authorization and scope-key checks. The in-process candidate hands ASGI
scopes to the app without a network hop. A native Python extension and an
independently deployed remote hop would introduce different packaging,
identity, and failure boundaries. Those layouts were examined as design
options and remain unmeasured here. Provider interface references are
[Hypercorn configuration][hypercorn], [aioquic 1.10.0][aioquic],
[quic-go v0.67.0][quic-go], [Quinn][quinn], and [h3-quinn][h3-quinn].

The initial Python feasibility run served a certificate-verified H3
connection on the namespace's private test interface. The existing App
Engine listener guard returned 503 because the actual listener was outside
loopback. The successful negotiation and refusal are retained in the
[guard receipt][guard]. The subsequent Python trial runs in the
`--network none` container on actual loopback, where the engine's original
listener guard evaluates the real socket address.

## Reproduction

Run from the standalone checkout with Docker and the pinned App Engine
commit present. The command builds the trial image and candidate binaries,
runs the workloads sequentially, and writes one compressed receipt per arm
and profile. A failing workload contributes a failing exit status after
the remaining runs complete.

```sh
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/run_http3_candidate_trials.py /tmp/app-engine-http3-candidates \
  --arms caddy_h3 go_h3 rust_h3 nginx_h1 caddy_h2 python_h3 uvicorn_h1 \
  --phases fallback primary upload-isolated clean --seeds 20261222 20261223
```

The [standalone harness history][trial-source] identifies the source state
for each receipt generation. The primary blocks, first Caddy upload-isolation
runs, and direct/TCP controls ran at `2d14409`. The clean H3 reruns,
Go cleanup replay, and second upload-isolation pass ran at `0dd4ee3`. The
dedicated negotiation receipts use the handshake parser at `86ab241`, and
the separately scoped Python managed run includes the cleanup finalizer
at `d6d6c81`. For those checks, use `--phases handshake`,
`--phases cleanup-diagnostic --arms go_h3`, or
`--phases managed --arms python_h3` with a fresh output directory and
`--seeds 20261222`.

The [namespace network lab][network] confines the impairment and fallback
workloads to a fresh container with isolated private interfaces. All arms
used the same Linux ARM64 VM, the pinned engine files, a fresh ephemeral
P-256 certificate for each TLS run, and the same independent
libcurl/PycURL load client. Warm trials check the expected connection
reuse. Candidate builds record image and binary digests. Python and the
direct Uvicorn reference use real loopback in this same image, which
places their clean numbers in a separate topology.

The clean trial uses the three original static fixture IDs at concurrency
1, 4, and 16, with 120 warm and cold requests in each cell. It runs the
managed fixture three times for scoped MCP discovery and invocation,
uploads, SSE, cancellation, and lease cleanup. The primary profile retains
the frozen layout of four managed sessions and eight epochs, with four SSE
streams, one rotating paced upload, and 64 short requests per epoch.
The configured impairment is 50 ms RTT and 1% loss in each direction.
Seeds 20261222 and 20261223 use opposite arm orders. Each seed yields a
descriptive block. The required inference and repetition counts for
qualification are specified separately. [Frozen acceptance gates][gates]

## Diagnostic method

The existing [proxy control][proxy] contained a clear concentration of slow
requests. All 26 of its slowest 5% Caddy H3 short requests shared the
uploading session. The P95 on that session was 2,432 ms across 128 requests,
versus 79 ms across 384 requests in the other sessions. In epoch 3 the
first two upload-session requests issued with zero slot wait and both took
more than 1.5 s to finish. The following requests waited for those two
slots. The upload generator handed off adjacent chunks with a 990 ms gap
during that interval.

Each new receipt separates scheduled offer, actual enqueue, dispatch to
the HTTP client, and response completion. libcurl easy-handle timing
retains the internal libcurl queue and transfer timings separately.
The chunk timestamps describe generator handoff to the client and the
SSE timings describe application delivery. Netem counters are per
interface across the workload.

The connection sensitivity run gives the upload one additional prewarmed
physical connection while keeping the original application session, SSE
pools, request schedule, slot limit, and impairment seeds. The changed pool
allocation makes this a diagnostic run outside the frozen comparison.
It tests how much the tail depends on sharing the connection and supplies
evidence for further investigation inside the client, provider, or bridge.

## Matched primary results

Each arm sent 512 short requests, eight verified uploads, and 32 complete
SSE streams per seed. Every epoch met the overlap requirement. As an
additional check, the shortest overlap before the last upload chunk still
covered 49 scheduled and 38 issued short requests across the valid
multiplexed blocks. The H3 and H2 paths kept one primed connection per
session. nginx H1 used a four-connection cap per logical session and opened
20–21 connections over each block. Each comparison includes the connection
policy of the specific frontend.

| Frontend | P95 at seed 20261222 | P95 at seed 20261223 | Lease and child cleanup |
|---|---:|---:|---|
| nginx H1 → Uvicorn | 267 ms | 265 ms | Passed both blocks |
| Caddy H2 → Uvicorn | 2,118 ms | 1,944 ms | Passed both blocks |
| Caddy H3 → Uvicorn | 1,848 ms | 3,525 ms | Passed both blocks |
| Go H3 → Uvicorn | 1,810 ms | 2,335 ms | Missed the eight-second cleanup deadline on seed 20261222. Passed on seed 20261223. |
| Rust H3 → Uvicorn | 1,711 ms | 3,280 ms | Passed both blocks |

The Go seed-20261222 latency data describes the completed requests before
the block failed cleanup. It cannot count as a valid qualification block.
The short-request medians for the H3 arms were 56–58 ms, close to 56 ms
for nginx H1. The P95 differences appeared at the tail. n=512 per arm and
seed supports a descriptive P95, and the two seeds expose substantial
run-to-run variation. The [historical proxy control][proxy] provides an
additional matched comparison from the earlier phase.

Across the six H3 blocks, all 156 short requests in the slowest 5% of each
block used the uploading session. At P95 the internal libcurl transfer
queue measured 0.02–0.03 ms in the H3 blocks, while waiting for one of the
two application short-request slots measured 1,501–3,128 ms. The first
issued requests that stalled occupied those slots and created the queue
for later requests. The empirical percentiles for slices of 128
uploading-session requests describe the observed sample only.

### Upload-connection sensitivity

| Frontend and seed | Shared upload connection P95 | Separate upload connection P95 | Short-slot wait P95, shared → separate |
|---|---:|---:|---:|
| Caddy H3, 20261222 | 1,848 ms | 92 ms | 1,501 → 1.80 ms |
| Caddy H3, 20261223 | 3,525 ms | 72 ms | 3,034 → 0.10 ms |
| Go H3, 20261222 | 2,128 ms | 72 ms | 2,017 → 0.14 ms |
| Rust H3, 20261222 | 1,711 ms | 109 ms | 1,528 → 5.26 ms |

All sensitivity blocks completed 512 short requests and passed streaming,
upload, and cleanup checks. A second Caddy seed-20261222 run produced 91 ms
with the separate connection. The separated upload kept the same
application session and used a fifth primed connection. The large change
with a separate connection localizes the bottleneck to sharing the
connection for this workload across both native candidates and Caddy.
Loss, congestion control, flow control, stream scheduling, the client, and
the bridge can still interact. The available traces leave the exact
mechanism unresolved.

The Go shared-connection reference in this table is the targeted cleanup
replay. It closed and invalidated the four leases by 441 ms, first
observed the stopped launch at 910 ms, and verified process exit at 966 ms.
The original eight-second deadline miss remains in the matched results.
The replay used the same seed and cleanup budget. Its success establishes
the possible stop path, with the cause of the intermittent miss still open.

## Clean compatibility and performance

Each successful clean arm completed 2,160 static requests, including fresh
and reused connections. At concurrency four, the table reports successful
requests per second from the single warm trial. Each managed column is
the median of three repetitions in milliseconds.

| Frontend | Small JSON req/s | 1 MiB JSON req/s | File req/s | Upload ms | First SSE event ms | Upstream cancel ms | Scoped MCP invocation ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| Direct Uvicorn H1, loopback | 4,249 | 246 | 233 | 4.92 | 7.77 | 0.91 | 7.08 |
| nginx H1 → Uvicorn | 3,724 | 277 | 291 | 6.61 | 9.16 | 2.88 | 7.74 |
| Caddy H2 → Uvicorn | 2,966 | 278 | 221 | 6.81 | 8.67 | 0.95 | 8.52 |
| Caddy H3 → Uvicorn | 2,400 | 224 | 248 | 6.48 | 8.50 | 1.65 | 9.46 |
| Go H3 → Uvicorn | 2,549 | 263 | 237 | 7.80 | 8.77 | 1.04 | 8.99 |
| Rust H3 → Uvicorn | 3,054 | 238 | 254 | 9.42 | 8.71 | 25.63 | 7.97 |
| Python H3, loopback | 1,290 | 28 | 29 | 164.56 | 11.53 | 82.95 | 17.50 |

The direct Uvicorn and Python rows use loopback and are reference points
for topology and application overhead. The five virtual-interface
arms used the same client and no added impairment in the clean profile.
The older macOS Uvicorn and nginx receipts use another client and host
topology. They remain [historical baseline evidence][baseline].
The 120-request clean cells cannot support the qualification tail
percentiles.

Python completed **2,159 of 2,160** static requests. One cold 1 MiB JSON
request at concurrency 16 timed out at about five seconds before the
client received a response body. The clean runner stopped before managed
workloads. A [separate Python managed run][python-managed] passed three
streamed uploads, SSE delivery and cancellation, same-child continuity,
scoped MCP authorization, and cleanup. Python cancellation took
72.5–89.6 ms in these repetitions.

The first clean runs for Caddy H3, Go H3, and Python aborted in the
OpenSSL instrumentation when the wrapper attempted to decode binary QUIC
stream bytes as text. Those receipts are preserved with the instrument
failure in the filename. The corrected probe discarded application bytes
and preserved only public handshake metadata. The table uses the complete
reruns. The first Rust clean result is available as an independent
repeat with the same engine and provider binary.

## Negotiation, fallback, and failure boundaries

Caddy, Go, Rust, and Python all completed certificate-verified strict
HTTP/3 requests. The independent OpenSSL QUIC client also completed a
verified QUICv1 handshake with each of those listeners when its client
offer was restricted to the single group `X25519MLKEM768`. This is
laboratory evidence for that key-establishment option. The synthetic
P-256 certificate authenticates the endpoint, and the trial leaves
shipping TLS policy and hybrid enforcement for the qualification stage.
[OpenSSL QUIC and certificate options][openssl]

With UDP blocked, Caddy and Go strict H3 attempts timed out. Both
automatic clients fell back to certificate-verified H2 on the same TCP
port and received successful responses. The lab filter counted three
additional dropped UDP packets per run. Caddy's application-connect
timing for the fallback probe was 133 ms. Go's was 204 ms. These are
single observations that include the client's fallback decision.

Python served both H2 and H1 on its TLS TCP port in the loopback
handshake check. Rust's TCP connection attempts to its UDP service port
were refused. Its H3 lane therefore requires a separately managed TCP
frontend for clients with unavailable UDP. The pinned Uvicorn backend
remains on loopback in both native bridge designs.

## Raw receipts

- [All compressed JSON receipts][raw] include the two impaired seeds, all
  clean controls, failed probes, the Python private-interface refusal,
  handshake and fallback results, and the diagnostic replays.
- [Go cleanup miss][go-first] and [go cleanup replay][go-replay] retain
  the original failed deadline and the observed state transitions on replay.
- [Python clean timeout][python-clean] and [Python managed run][python-managed]
  preserve the distinction between the failed clean cell and the separately
  verified managed workloads.

## Evidence limits for the architecture decision

- Runtime trials cover the Linux ARM64 lab. The cross-platform packaging
  and supported-client matrix still needs runtime verification.
- The independent handshake probes test the lab certificate and TLS
  parameters. The certificate is classical ECDSA. The public MCP mTLS
  assertion, authenticated deployment of a separate backhaul, broker
  isolation, and shipping cryptographic policy have separate acceptance
  gates. The benchmark fixtures use disposable scoped bearer keys and
  the legacy process driver inside the container.
- QUIC/TLS negotiation, H3 parsing, and the QPACK minimum needed by these
  workloads are exercised by real clients. Connection migration, idle
  cancellation or stalled downstream writes, extended CONNECT, full
  conformance, and graceful drain under traffic remain separate tests.
  The Rust bridge observes downstream cancellation during a response write.
  The periodic SSE fixture exercises that path.
- The [QUIC transport][rfc9000], [QUIC TLS][rfc9001], [loss recovery][rfc9002],
  [HTTP/3][rfc9114], and [QPACK][rfc9204] standards define the behavior
  measured here. The frozen acceptance plan requires more cells, repeated
  paired evidence, and security checks before shipping.

[proxy]: http3-proxy-control.md
[gates]: acceptance-gates.md
[network]: network-lab.md
[guard]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/python-private-interface-guard.json.gz
[hypercorn]: https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html
[aioquic]: https://pypi.org/project/aioquic/1.10.0/
[quic-go]: https://github.com/quic-go/quic-go/blob/v0.67.0/http3/server.go
[quinn]: https://docs.rs/quinn/0.11.12/quinn/
[h3-quinn]: https://docs.rs/h3-quinn/0.0.12/h3_quinn/
[rfc9000]: https://www.rfc-editor.org/rfc/rfc9000.html
[rfc9001]: https://www.rfc-editor.org/rfc/rfc9001.html
[rfc9002]: https://www.rfc-editor.org/rfc/rfc9002.html
[rfc9114]: https://www.rfc-editor.org/rfc/rfc9114.html
[rfc9204]: https://www.rfc-editor.org/rfc/rfc9204.html
[trial-source]: https://github.com/yongk802/app-engine/tree/codex/transport-http3-candidate-trials/scripts/http3-candidates
[openssl]: https://docs.openssl.org/3.5/man1/openssl-s_client/
[baseline]: resource-tls-baseline.md
[raw]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/
[go-first]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/primary-go_h3-20261222.json.gz
[go-replay]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/cleanup-diagnostic-go_h3-20261222.json.gz
[python-clean]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/clean-python_h3-20261222.json.gz
[python-managed]: ../../benchmarks/results/2026-12-23-http3-candidate-trials/managed-python_h3-20261222.json.gz
