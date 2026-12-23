# HTTP/3 mixed-upload retry

Bead `atrium-yzhv0r.30` follows the [native candidate trials][prior]. This
retry uses pinned App Engine `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`
at **50 ms RTT and 0.5% configured random packet loss in each direction**.
Both seeds use eight epochs, four managed sessions, four SSE streams per
epoch, a rotating 1 MiB upload paced at 64 KiB per 40 ms, and 512 short
requests per block. Each session has two active short-request slots.
The primary H3 retry keeps upload, SSE, and shorts on **one** verified
QUIC connection per session. nginx HTTP/1.1 allows up to four connections
per session. The [frozen qualification profile][gates] still specifies 1%.

## Original client at lower loss

All ten blocks recovered every request, upload, and SSE event and cleaned
up the managed sessions. Lower loss left the mixed H3 tail visible.

| Frontend | P95, seed 20261222 | P95, seed 20261223 |
|---|---:|---:|
| nginx H1 → Uvicorn | 239 ms | 296 ms |
| Caddy H2 → Uvicorn | 1,304 ms | 1,111 ms |
| Caddy H3 → Uvicorn | 2,046 ms | 2,084 ms |
| Go H3 → Uvicorn | 1,846 ms | 1,435 ms |
| Rust H3 → Uvicorn | 1,308 ms | 1,155 ms |

The baseline netem counters observed 0.137%–0.378% drops per direction.
The denominator is transmitted packets plus drops during the workload,
including transport recovery. The realized rates depend on the packet mix
and seed. The receipts include both impairment settings and the measured
RTT check.

## Attribution and changes

The earlier receipts showed short requests waiting for headers while SSE
continued on the same physical connection. Synthetic-only timestamps now
mark request issue, Go edge arrival when applicable, fixture arrival,
upstream response headers, and completion. Upload traces separately
record the generator's offered chunks and libcurl's consumption of them.
Cross-process wall-clock times locate the stall within the shared lab
clock. Request latency and short-slot scheduling remain monotonic.

The old benchmark assigned a fixed quota of eight jobs to each short
worker. A regression test showed that one stalled worker could hold
remaining queued work after its sibling reached quota. Workers now
drain one session queue with two active slots. A replay using recorded
service intervals found that quota imbalance accounted for less than a
millisecond of the previous H3 P95. The matched library tests both use
the corrected workers.

The original benchmark used nghttp3 1.13.1, whose default is
non-incremental client scheduling. The upstream v1.15.0 release changes
that default so a large upload is less likely to starve other requests.
A library-level probe against hash-verified release builds queued a GET
after a 64 KiB POST. Version 1.13.1 picked the GET after 65,565 bytes of
upload-stream framing and the upload FIN. Version 1.15.0 picked it after
1,200 bytes. Both variants use the same pinned Alpine build environment,
the same curl 8.23.0/PycURL client, and the same ngtcp2 and TLS components.
Each trial checks the loaded version in the receipt.
[Upstream scheduler change][incremental] · [nghttp3 v1.15.0 release][release]

The independent diagnostic uses quic-go through a private Unix socket.
It preserves the workload, independently verifies the server certificate
and H3 negotiation, and records physical dials per logical pool. The Unix
hop changes the client path. The diagnostic supplies cross-stack
evidence alongside the direct libcurl A/B comparison.

A traced short request from the original client took 2,691 ms after
issue. It reached the Go H3 bridge at 2,656 ms and the fixture at
2,663 ms. The edge had upstream headers about 8 ms after ingress.
The extreme delay therefore preceded bridge processing. A libcurl
transfer timestamp can record when request bytes were handed to the
transport. The edge timestamp separately verifies when the server
received the headers.

## Reproduce

From the standalone worktree, with Docker and the trusted App Engine
revision available, run the paired trials sequentially with an empty
receipt directory.

```sh
uv sync --locked --no-install-project --python 3.12.15
.venv/bin/python scripts/run_http3_candidate_trials.py /tmp/http3-mixed-retry \
  --arms nginx_h1 caddy_h3 go_h3 rust_h3 --phases primary managed \
  --seeds 20261222 20261223 --primary-loss-percent 0.5 --trace-short-path \
  --client-variants packaged stock incremental go-uds
```

The runner records the packaged client, identically built standalone
stock and incremental libraries, and independent Go client where
applicable. The independent client adds a local Unix HTTP hop. Its
auxiliary process is outside the client CPU snapshot, so this report
uses that arm only for latency and compatibility evidence.

## Matched retry results

Short-request P95 in milliseconds. Both libcurl columns used the same
curl, ngtcp2, GnuTLS, workload, two slots, and four physical QUIC
connections. The independent Go client also held four connections.

| Frontend | Seed | nghttp3 1.13.1 | nghttp3 1.15.0 | Independent Go client |
|---|---:|---:|---:|---:|
| Caddy H3 | 20261222 | 1,625 | 85 | 74 |
| Caddy H3 | 20261223 | 1,886 | 119 | 79 |
| Go H3 | 20261222 | 1,345 | 95 | 69 |
| Go H3 | 20261223 | 1,779 | 104 | 65 |
| Rust H3 | 20261222 | 1,096† | 94 | 75 |
| Rust H3 | 20261223 | 1,526 | 75 | 83 |

† The Rust stock block completed all 512 short requests, uploads, and
streams. A verification request after lease release returned HTTP 502
where the fixture expected 404. The receipt retains that failed cleanup
and its completed timing data.

All six upgraded blocks completed the workload and verified managed
cleanup. nginx H1 with the same traced, work-conserving driver measured
227 ms and 341 ms at P95 for the two seeds. The first paired Caddy block observed 0.237% upstream and
0.240% downstream drops with stock, and 0.238% upstream and 0.235%
downstream drops with the upgrade. Nearly equal observed drop rates
accompanied a P95 change from 1,625 to 85 ms.

The client-side scheduler accounts for the measured shared-connection
stall in this lab. The separate clean compatibility pass completed all
30 managed repetitions, including the three upgraded H3 frontends.
It checked uploads, SSE, upstream cancellation, scoped MCP, and child
process cleanup. Across the 26 traced mixed blocks, observed
directional drops ranged from 0.138% to 0.382%. The upgrade improved every H3 frontend, including
Caddy, and preserved the original upload placement. The independent
Go client reproduced the low tail on one connection per session.
Caddy and the native candidates all benefit from correcting the sender,
so the retry supplies a revised common baseline for transport selection.
Older or external client stacks still need compatibility measurements.

## Saved evidence

- [Lower-loss baseline receipts][baseline] preserve the original client and
  the original workload harness. Their harness digests match standalone
  source `da8e3a1`. The lab received the 0.5% impairment override.
- [Matched retry receipts][retry] record source `33e9701`, the two
  scheduler builds and their API probes, the measured directions and RTT,
  and each workload's raw result. The two directories contain 46 receipts.
- The maintained upgrade is a client-side optimization. The shorter H3
  tails apply to these two matched blocks at the requested loss setting.
  The 1% qualification profile has its own acceptance criteria
  and requires an independent repeatability pass.

[prior]: http3-candidate-trials.md
[gates]: acceptance-gates.md
[incremental]: https://github.com/ngtcp2/nghttp3/pull/449
[release]: https://github.com/ngtcp2/nghttp3/releases/tag/v1.15.0
[baseline]: ../../benchmarks/results/2026-12-23-http3-mixed-upload-retry/lower-loss-baseline/
[retry]: ../../benchmarks/results/2026-12-23-http3-mixed-upload-retry/matched-retry/
