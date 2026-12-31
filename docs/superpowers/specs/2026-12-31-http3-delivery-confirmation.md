# Confirmation after strict timing and worker shutdown corrections

Review of the [identity measurements](../../transport/http3-identity-delivery.md)
and [worker screen](../../transport/http3-worker-delivery.md) found two
cases that merit new evidence. Take a monotonic decision deadline before
starting a live H3 first read. Refuse reuse if a delayed completion is
selected at or beyond two milliseconds. Keep the first byte or read
error for fresh dispatch. Drain cancelled file workers with the event
loop still running, reject admissions once draining starts and refuse a
clean shutdown claim with any active owner. Keep both prior studies
unchanged and distinguish old and corrected results.

## Confirmatory trials

Use a single new clean candidate revision, full byte checks with
verified TLS and wire protocol, four independent clients, zero added
loss and the existing private profiles. Start each series with warm and
fresh delivery checks at 32 requests per cell with four additional
primes on warm sessions. No timing credit for failed probes. Use 20
blocks for each comparison with 1,024 timed requests per cell. On
each block apply the four-arm Williams order 0, 1, 3, 2 with the next
cyclic relabeling. Each arm occupies each position five times, as does
each ordered adjacent pair. Never run the timed series simultaneously.
Retain any failures. If incomplete, preserve the stop and require a
new clean series following a correction. No substitution of an earlier
successful run.

1. Repeat the [identity study](2026-12-31-http3-identity-reads.md)
   exactly on the corrected code, including both connection modes.
2. Confirm the [static worker experiment](2026-12-31-http3-demand-delivery.md)
   on the same pinned Linux ARM64 guest, increasing the number of blocks
   and per-cell requests as above. Keep arm labels and workload order
   rules unchanged. Verify an identical Go binary in the two candidate
   arms, count every worker decision, and include any explicitly verified
   fresh late-FIN fallback in its original cell.
3. Confirm conventional service on the [same Mac](2026-12-31-http3-delivery-controls.md)
   with the original `d59a574` driver. Warm H1 and H2, all three
   conventional workloads, six cells per arm. Arm indices are the
   incumbent nginx plus Uvicorn, stock corrected Go, Go with batching,
   static and identity leases, then the same binary with the file
   worker enabled. Use the original seed plus block number to shuffle
   cell order identically across arms. Disable QUIC and advertisement in
   these TCP cells. No relaxation of hybrid policy or private mTLS. Confirm
   socket reuse and worker enrollment for the eligible file transfers.
   Engine identity must never enroll as a static file.

The sealed probes use delivery counters. All timing builds omit these
meters and keep the fixed numeric resource summaries at shutdown. Check
body integrity and actual protocol on every exchange. Keep every
measurement and worker outcome. Admission or cleanup violations stop
the series. Report CPU across both serving processes. Obtain block
ratios of the candidate over the paired control, median and 95%
percentile bounds with 10,000 draws and seed 20261222. Include p99 of
first body data and whole completion, throughput and CPU per response.
Keep results by arm, cell and platform. Require the entire individual
interval to favor the change for a demonstrated benefit. Report
unfavorable and uncertain cells. No p99.9 at this sample size.

These are narrow, controlled studies. They do not cover all protocols,
payloads, client populations, platforms or sustained operation. The
frozen gates and original release workload still govern any release
decision. No public listeners, activation, Atrium changes or losses at
or above 1% per direction.
