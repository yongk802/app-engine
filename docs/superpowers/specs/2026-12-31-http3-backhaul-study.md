# Measure private TLS connection reuse under the mixed workload

This experiment belongs to `atrium-yzhv0r.27`. It applies to the
standalone Go lab only. It cannot change the registered comparison,
qualify P02, clear a prior missed offer, or enable Go by default.

## Why this is worth a trial

In [both diagnostic triplets](../../transport/http3-mixed-reference.md)
the edge and Python processes used more CPU than in Caddy's stack.
The current private HTTP/1.1 bridge reuses sockets only for engine
metadata. For each other request it sets `DisableKeepAlives` to avoid
transparent library retries on arbitrary app effects. That means
repeating an authenticated TLS handshake for each managed short read.
The comparisons change more than one component. They cannot say how
much this policy costs.

Keep the Go 1.27.5 toolchain, quic-go version, HTTP/3 frontend, private
mTLS policy, application revision, workload, process limits and client
unchanged. Compare two binaries built from the same commit. The default
control retains the current routing. The only alternate build tag is
`appengine_readreuse`. Do not deploy either binary. Revert by rebuilding
without the tag or by restoring the existing lab artifact.

## Invariants before timing

Use the standard library's [single-connection API](https://pkg.go.dev/net/http@go1.27.5#Transport.NewClientConn)
and inspect the [pinned implementation](https://go.dev/src/net/http/clientconn.go)
locally. In this SDK an HTTP/1 client connection hands a request directly
to one connection. The normal transport handles retry decisions separately.
Confirm this property with a lost-response test, including a supplied
idempotency header. Recheck it on every SDK change.

* Consider only bodyless GETs to a managed session proxy. The original
  design included static files. Before measurement, a review found that
  `/apps/` can also dispatch a dynamic entry point in `engine.py`.
  Exclude that entire prefix. Keep resource limits and criteria unchanged.
  Keep uploads, writes, unusual framing, explicit close, unmatched URLs,
  the enrolled byte-credit lab and the dedicated MCP route on their
  existing paths. Retain existing metadata handling.
* Match a single frontend connection, host, exact path and credential
  scope. Do not persist credential material or export any scope identifiers.
  Only the fixed private TLS target is eligible. Preserve the original
  verified TLS configuration, private certificate and TCP socket counter.
  Run all authorization and forwarding checks again for each request.
* Use one exclusive lease per private HTTP/1.1 connection. Cache only
  complete 200 responses' reusable sockets after successful body close.
  Never cache responses. Retire on failure, cancellation, incomplete
  consumption, timeout or shutdown. Never resubmit a dispatched request.
* Bound idle sockets across the metadata and managed paths together at
  32, half for each in the alternate build. Use at most one idle socket
  per frontend, expire after one second of idleness and bound the life
  of each cached connection. Keep the shared 128-socket dial limit,
  active request limits and per-stream copy budgets. Use no waiting
  queue and do not preconnect.
* Test expiry, failures, no duplicate dispatch, principal and origin
  separation, cancellation, concurrent use, shutdown, hybrid-required
  mTLS, mixed H2/H3 access, body integrity and the default control.
  Require focused and race checks before the comparison. Retain any
  failure. Stop on a security or accounting mismatch.

On Go 1.27.5 the HTTP/1 direct connection bypasses ordinary pool
admission. Its close path still consults the per-host pool counter.
Create a dedicated clone using only the shared counted dial function
for that limit. Keep the normal transports' per-host counters intact.
Test the common cap before dialing and after shutting down. Report
lease counts at the end of the workload and the shared socket count
after closing the backend transports. Socket reuse does not establish
delivery to the remote user.

## Measurements

First check a local repeated-read fixture. Count authenticated upstream
connections, retained or active slots, request effects, body digests
and exits. For an independent Linux run, use the
[loopback mixed procedure](2026-12-30-http3-mixed-replay.md) with
Go on both sides. Run one probe per build, then two complete
same-control pairs with the first two seeds. Inspect the controls before
the comparison. Keep the first two existing seed pairs and add ten
new pairs. Use 20261222 + 2i and its successor, for i from 0 through 11.
Run control then alternate for even i and reverse for odd i.
No overlapping timed work, extra retries or replacements. Record
each attempt, including failures, before advancing.

The connectivity probe only reads engine metadata. Require zero managed
leases. The full schedule has up to 521 eligible reads across five clients.
These include five health primers and four post-release health checks.
Count only observed leases. A pending body probe may fall back to a new
socket. Require at least ten reuses, more than all non-short lookups
combined, and at most 509 (each of four short-request clients must open
its first socket, and at most one health request repeats within a scope).
Record total reuses as a bound on the contribution of the short requests.

Each arm uses four sessions on four H3 connections, eight epochs,
512 short responses, 32 streams and eight verified 1 MiB uploads.
Require the original overlap, scheduled enqueue clock, 25 ms each way,
0.5% requested loss per direction, observed loss below 1% per direction,
payload verification, resource checks and cleanup. Compare identical
source archives and independent binary pins. Include both input hashes,
build flags and all CPU roles. A clean guest must precede the next arm.

Compute each pair's alternate/control ratios for whole-stack CPU per
complete batch and nearest-rank p95 short latency from the scheduled
time. Report unrounded inputs, median ratios, range, sign counts and
two-sided distribution-free intervals from the second and eleventh
ordered ratios (coverage 99.37% for 12 independent continuous pairs).
Also report the first two seeds separately to distinguish repeated
from new conditions. Report the upload-session share of the slowest
26 requests, client delay and per-role CPU descriptively. Each batch
has insufficient data for p99 or p99.9 under the frozen policy.

Advance the idea to further testing only if all cases deliver, every
invariant holds, the median CPU ratio is at most 0.90 with the upper
bound below 1.00, and the upper latency ratio is at most 1.10.
These are exploratory criteria. No outcome grants adoption or a native
performance pass. Record any cost or ambiguity. Future deployment
would still need independent review and a new full qualification.
