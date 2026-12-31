# Isolated H3 delivery study

This extension of the [delivery study](2026-12-31-http3-static-delivery.md)
is diagnostic. It can test a static HTTP/3 improvement against Caddy.
It cannot satisfy the mixed loss, conventional compatibility, platform
or sustained qualification gates. Do not activate Go on these results.

## Scope and costs

Use the existing offline Linux ARM64 hybrid provider image
`sha256:4da625807bec5fe28978962a107789ed36ae17e6f5baf65171a361c227f35dff`.
Take only Caddy 2.11.9 from the
[previously pinned image](../../transport/http3-mixed-reference.md)
with binary SHA-256
`762d7763ed8e303d50bf11fb0274627266907ea8c170720d7d9a6fd0b9bf5c65`.
No downloads, host volumes, exposed ports, host network, secrets,
persistent state or capabilities. The direct process is non-root on a
read-only container filesystem. All executables, ephemeral certificates
and synthetic app data live in owner-only scratch. Bind only loopback.
Caddy has no admin listener, no automatic HTTPS or early data. Require
strict TLS 1.3 and X25519MLKEM768 on all measured client connections.
No Go private-hop policy may be relaxed. Retain the conventional control
topology including its plaintext loopback connection to Uvicorn.

Use six arms in this order of indices. The incumbent release plus nginx
over H2, the incumbent plus Caddy over H3, then stock Go H3, batch only,
lease only and both from the same corrected commit. Pin the executable,
fixture and script digests and CPU environment. Use four CPU cores with
two for serving and two for the load generator. Retain CPU totals across
both serving processes and record per-component CPU and RSS. Measure
Linux process CPU nanoseconds with a calibrated process clock and
cross-check positive deltas against the user plus system tick counters.
No server CPU credit for client work. Record cgroup throttling. Keep
container timings separate from the macOS study.

## Wire, admission and delivery

Select an H3-capable version of the existing static client. Each worker
has one private UDP socket and one authenticated QUIC connection per
connection lifetime with a single HTTP/3 client bound directly to it.
No resolver, 0-RTT, resumption, fallback, retry or redial. Save local
socket creation in `connect_ns` and the full QUIC dial including verified
TLS in `handshake_ns`. These do not measure the same phases as TCP.
Check the real ALPN, response protocol, connection identity and full
bytes to EOF including the last byte. No HTTP/2 credit for an H3 arm.

QUIC requests with unknown lengths qualify for either optimization
only after a clean empty FIN without trailers. Preserve the existing
private managed-read probe's single-byte and time bound. Retire leases
when the frontend ends. Keep the existing authentication, authorization,
replay, socket, cancellation, first-body, buffering and reuse rules.

## Sequence

First require verified delivery for each control and candidate on
warm and fresh connections. Use four workers and 32 requests per cell,
plus four primes in each warm cell, with delivery counters enabled for
Go. Reconcile every private request write, transport assignment, lease,
TLS handshake, response byte and listener release. Verify the eligible
work engaged, metadata did not enroll and no lease was shared across
fresh frontends. Register and retain any failed probe before a correction.

For timing use uninstrumented builds. Repeat a six-arm Williams design
twice, 12 blocks, using cyclic relabelings of 0, 1, 5, 2, 4, 3 with the
second set reversed. One identical randomized workload order per block.
Warm only, four workers, four primes and 256 timed requests per cell for
the same small JSON, 1 MiB JSON and 1 MiB download. Zero added loss and
delay. Save raw timing arrays, server process measurements, all errors,
leases and cleanup. A failed or missing request invalidates the affected
comparison. Do not discard poor results. Stop on a policy or cleanup
failure. Use the [same estimator](2026-12-31-http3-delivery-controls.md)
and confidence rule, pairing each Go variant against both nginx H2
and Caddy H3 as well as its relevant Go control. P99 requires a
separate larger run. No comparison against a different protocol alone
establishes the benefit of the implementation.
