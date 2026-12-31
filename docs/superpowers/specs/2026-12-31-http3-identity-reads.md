# Single-attempt private delivery for HTTP/3 engine identity

The [previous probe](../../transport/http3-delivery-linux.md) observed
36 new private handshakes on 36 warmed H3 metadata exchanges for every
Go arm. HTTP/3 GETs normally arrive with unknown length and a live body.
The existing pool is for empty metadata requests. Treating an unknown
length as empty would be unsafe. The ordinary HTTP pool can retry, too.

Test a separate `appengine_h3identity` build tag on top of the existing
batch and lease build and strict local static lab opt-in. Only the exact
anonymous H3 GET of `/api/engine` with matching localhost authority,
SNI and port, verified hybrid TLS, a confirmed empty FIN within the
existing two-millisecond probe, no trailers, credentials, query, raw
alias, transfer coding or unrecognized headers can enroll. Leave all
H1/H2, file and application routing unchanged. A timed-out read must
stay on the fresh path, including its first byte. Require one explicit
private attempt, no retries, a new request envelope and all normal
middleware. Only pool a verified, fully consumed success of 1 to 4096
bytes with plain JSON framing. Preserve the existing per-frontend
binding, deadlines, idle and shared caps, cancellation and failure
retirement. No payload, credentials or authorization are cached. Roll
back by omitting the new tag or disabling the lab.

## Design

Use the same sealed guest, CPU, wire and evidence rules as the
[Linux study](2026-12-31-http3-delivery-guest.md) with the
[late FIN check](2026-12-31-http3-delivery-fresh-accounting.md).
Use four arms in this order of indices, incumbent nginx H2, Caddy H3,
the previous combined Go H3 build, then that combined build plus the
identity lease. Both Go arms share the exact same source. Use zero
added loss, four clients and only the engine identity workload.

First require a clean metered probe, warm and fresh, with 32 requests
and four additional primes on warm cells. No fallback credit on the
probe. For every Go response require exactly one private write, a
verified hybrid private hop, zero static file enrollment and full byte,
connection and cleanup accounting. Verify the original arm still uses a
fresh handshake for each identity response. Require four dials and 32
hits on the new warm path. No reuse across fresh frontends.

Next use builds without delivery meters for 20 complete blocks of
1,024 requests per arm and connection mode. Rotate the four-arm Williams
sequence 0, 1, 3, 2 by cyclic relabeling on each block. Alternate mode
order within each rotation and invert that order in alternate rotations.
Each block uses the same connection-mode order for all arms. Require
zero dropped or failed offers, correct ALPN, request and response byte
checks, listener release, complete session accounting and no residual
resources. Keep any fails and explicitly measured fresh fallbacks in
the results. Stop on unverified policy, cleanup or accounting.

Compare the change with the previous combined build and both controls
using the same median of paired ratios, 10,000 resamples and seed
20261222. Include throughput, total CPU, per-component CPU and first
byte and completion p50, p95 and p99. An improvement requires the entire
95% interval to favor the change. Report every adverse or inconclusive
result as well. This is a diagnostic of a narrow, fixed route. No
activation, general readiness or change to the frozen gates follows
from this experiment.
