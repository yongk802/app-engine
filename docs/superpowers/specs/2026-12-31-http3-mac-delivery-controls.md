# Confirm delivery gains against two Caddy configurations and nginx

The [screen](../../transport/http3-delivery-scheduling.md) found a clear
two-thread gain on large H3 transfers over automatic Go and a concern
on H2 JSON p95. Test the same change in the controls. Do not ascribe a
gain over the existing Go runtime to native integration unless it also
holds against a suitably configured proxy. Keep the original deployment
decision and frozen gates.

## Controls

Use the pinned M4 Max, Python environment, workloads and verified
clients. Four clients are the primary comparison. Separately run a
16-client stress comparison. All five settings use fresh disposable
engine and proxy processes in each block, shared temporary certificates
within a block, IPv4 loopback, no impairment and no external listeners.
Use the existing Linux control configuration for Caddy with administration,
automatic HTTPS, resumption and early data disabled. Serve only the
synthetic, credential-free fixture. No changes to Atrium.

| Setting | Engine and front | Protocols | Private connection |
|---|---|---|---|
| nginx | Reference 1d0b1a9 with nginx 1.31.7 | H1, H2 | existing plaintext loopback |
| caddy | Same reference with official Caddy 2.11.9 for Mac ARM64 | H3 | existing plaintext loopback |
| caddy2 | Same Caddy and reference with GOMAXPROCS=2 | H3 | same |
| auto | Restricted App Engine delivery candidate with automatic Go parallelism | H1, H2, H3 | hybrid mTLS |
| two | Same candidate with GOMAXPROCS=2 | H1, H2, H3 | hybrid mTLS |

Verify Caddy's startup report and both Go settings. The Caddy release
uses its own Go and quic-go versions. Pin the archive and executable
from the [release](https://github.com/caddyserver/caddy/releases/tag/v2.11.9).
Verify the file against both the API SHA-256 and release manifest
SHA-512. Use only this local control, without system installation.
The private protection and toolchain differences are costs of the
architectures. Preserve them. The clients must actually use H3,
H2 or H1 as assigned, with TLS 1.3, X25519MLKEM768, no resumption,
the established cipher, and the expected body and connection lifecycle.

## Schedule

Preflight each series separately with 32 requests per cell, twice
for repeatability. Preserve overhead, CPU and outcomes. Explicitly
pin each complete preflight before timing that series. Use an
independently shuffled case order within each block, shared by arms
after filtering to applicable protocols. Seed with 20261222 plus
the block number and 100 times client count. Use the prior odd
Williams order twice for 20 timed blocks. Generate the order for
arms nginx, caddy, caddy2, auto and two. Launch no other performance
trial concurrently.

At four clients run warm 1 MiB JSON, 1 MiB file, metadata and fresh
metadata for each assigned protocol. Include every prime outside the
timed bracket. Use 1,024 timed requests in every cell. Expect 819,200
timed responses and 2,400 primes. At 16 clients run the three warm
cases on H2 and H3, with an expected 430,080 timed responses and
6,720 primes. No H1 or cold stress claim. Never pool the two series.

Verify every request, content digest, latency, calibrated CPU count,
lease and release. Preserve the eight worker limit. At four clients
any overflow fails accounting. At sixteen the design deliberately
exceeds capacity. Require a peak of eight for any use of the ordinary
reader, account for it explicitly and include it in cost and latency.
No failed or retained worker is allowed. Report late FIN fallback
separately. Stop the affected series on drift, bad protocol, any
missing or failed positive work, invalid accounting, or cleanup error.
Preserve failed receipts separately. Start an independent series
only with a complete valid preflight. No cherry-picking or reusing
individual blocks from a stopped attempt.

## Decision

Use the median paired ratio over 20 complete blocks. Compute pointwise
95% bootstrap intervals with the established 10,000 draws and seed
20261222. Include first-byte p95 and p99, completion p95 and p99,
throughput and combined edge and engine CPU per success. Verify the
engine and edge split separately. Compare two to auto on each
protocol, caddy2 to caddy, and both H3 candidates to both Caddy
settings and to nginx H2. Compare both conventional Go paths to
the equivalent nginx controls. Do not combine controls or workloads.

Require a throughput lower bound above 1 and CPU upper bound below
1 on both warm H3 large workloads at four clients for a joint gain
over a specific control. Require first-byte and completion p95 and
p99 upper bounds no higher than 1.10. Repeat the same rule for stress.
Identify every throughput lower bound below 0.95 or CPU or latency
upper bound above 1.10 outside these primary cases as well. Distinguish
adverse effects from uncertainty. These pointwise screens cannot
qualify the full release. Keep the experiment behind its existing
opt-ins. Omit the scheduling tag and linker setting to roll back.
