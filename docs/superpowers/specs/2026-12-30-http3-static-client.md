# Single-cell conventional transport client

Measure one static cell for [P01 and P03](../../transport/acceptance-gates.v1.json).
Run the same pinned Go 1.27.5 client on each matched arm. Keep Go default-off.
The caller owns clean source and build verification, isolated processes, TLS
material, CPU counters, scheduling and gate decisions.

Use `cell-client --port P --protocol plain|h1|h2 --mode warm|fresh --workers 1|4|16
--requests N --workload small_json|large_json|file_download`. Supply
`--version X.Y.Z` for identity and `--ca FILE` for TLS only. Require
workers ≤ N ≤ 10,000 and port 1024–65535. Fewer than 1,000 successes cannot support P99.
Use the exact identity JSON, 1 MiB JSON and binary bodies from the existing
fixture. Set Host and TLS SNI to localhost for identity and
transport-benchmark.localhost for assets, with the port on Host. Dial IPv4
loopback directly. No redirects, proxy, compression or TLS resumption.

Prime one connection per warm worker. Verify the original connection on
every reuse. Fresh requests each get their own transport. Require HTTP/1.1
or HTTP/2 as selected and verify the lab CA, TLS 1.3, X25519MLKEM768 and
ALPN on HTTPS. Check every body byte through EOF, including priming.
Retain fixed error classes and fail on any unexpected outcome.

Emit a JSON `ready` line after priming. After sampling initial service CPU,
the caller sends `go\n` within 30 seconds. Emit `end` with elapsed time and
measured success and error counts as soon as the workers finish so the
caller can sample CPU again. Emit one bounded `result` with warmups and
samples in round-robin worker order. Timings are monotonic
nanoseconds. Request timing spans dispatch through body completion.
TTFB uses the first nonempty body read. Record TCP and TLS durations only
for new connections. A failed prime emits `ready` with errors and `result`
with no measured rows. Bound requests at 15 seconds and the cell at ten
minutes. Keep every outcome with no replacement. Verify offline using
in-memory tests.
