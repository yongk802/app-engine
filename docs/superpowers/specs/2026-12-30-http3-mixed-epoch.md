# Mixed diagnostic client, 30 December 2026

This is a descriptive replay at 50 ms added RTT with independent **0.5%**
random loss per direction, no jitter and no additional bandwidth cap.
The outer runner owns the isolated path, paired seed order, route and
treatment observations, immutable tools and process lifetimes. The client
records requested loss only. Neither a successful arm nor a matched triplet
qualifies [P02 or P03](../../transport/acceptance-gates.md#p02-primary-h3-benefit).
Go stays off by default and release remains blocked.

## Contract

Use the corrected PycURL 7.45.7 and curl 8.23.0 environment from the
[matched retry](../../transport/http3-mixed-upload-retry.md). Select
`/opt/nghttp3-incremental/lib:/opt/h3curl/lib` in `LD_LIBRARY_PATH` before
starting Python. Both consumers must report nghttp3 1.15.0. Use the same
unprivileged Linux user and PID namespace as the lab engine and edge.
With the staged scripts on the import path, call

```python
result = await http3_mixed_diagnostic.measure(
    arm, port, ca, {"engine": engine_pid, "edge": edge_pid}, loss_percent=0.5,
)
```

The supported arms are `nginx_h2` and `caddy_h3` on the pinned incumbent,
and `go_h3` on the supervised authenticated candidate. Use a single-process
edge and one managed child. A separate OpenSSL handshake checks the selected
ALPN and loopback IP certificate. A strict curl request checks the actual
response version. The timed PycURL pools independently check TLS and every
response version, recorded as `http_version` on the SSE, upload and short rows.

## Fixed observations

The control pool approves four sessions. Prime four distinct one-connection
pools with managed health checks that identify the same child. Reuse the
frozen eight epochs and two short slots per session. Each epoch waits for
four first events, then starts one rotating upload and schedules 64 shorts
at 12.5 ms intervals. Check all 48 × 8 KiB events per stream at the 25 ms
fixture interval, the 16 × 64 KiB upload paced at 40 ms, response integrity,
and at least 32 scheduled and eight issued shorts within the common overlap.
Keep late outcomes. Latency runs from scheduled enqueue to completed response.

Sample Linux whole-process CPU clocks just before the first epoch and after
each epoch. Record monotonic sampling brackets and measured resolution.
Require three distinct owned identities with stable parent and start ticks,
positive totals, nondecreasing counters and resolution at most 1 µs.
Sum engine, active edge and app deltas over one complete batch. Exclude
the client, priming, verification and cleanup. Release all four sessions,
check invalidation, wait for stopped state and verify child exit. The client
bounds each independent command at eight seconds and the exercise at 180
seconds with up to 15 seconds for release during cancellation.

Require `status == "PASS"`, `stage == "finished"`, `primary.valid` and
`cleanup.verified`. Preserve `probe`, `client`, `primary_connections`,
`primary.epochs`, `primary.short_latency_ms`, `cpu.samples`, `cpu.delta_ns`
and `cpu.total_ns`. Report nearest-rank `p95_ms` only on a complete valid
512-short measurement. Leave `p99_ms` null. Retain failed arms and all
completed epochs, including on interruption. Do not export credentials,
session identifiers, exception messages, TLS transcripts or process IDs.
