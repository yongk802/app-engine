# Static delivery experiments

**Decision stays on hold.** These separate experiments investigate the
[conventional regression](http3-reference-series.md). Follow the
[registered plan](../superpowers/specs/2026-12-31-http3-static-delivery.md)
and keep the [qualification gates](acceptance-gates.md) unchanged.
All arms run only in a private lab. No change to the default server.

## Instrumented control

Source `ce2add450ad04d41c326eb209d27bf5a4693fb04`, [raw counters and client records](../../benchmarks/results/http3-static-delivery/meter-stock-01.json.gz)
(SHA-256 `1112f9a02173b536453f080eff7c707172aa3e5c29ef155c670e955e7dedd14a`). On the M4 Max,
12 isolated launches used four workers, warm and fresh H1 and H2 with
32 timed requests per launch and four additional primes per warm launch.
All 384 timed and 24 prime responses verified. All engines and edges
released their listeners. Each edge verified private TLS 1.3 with a
validated peer chain, X25519MLKEM768 and no resumption on each response.
The same client checks the frontend negotiation and the entire response
payload. Counts include primes, exclude the startup probe, and combine
all launches for the indicated workload.

| Workload | Responses | Private handshakes | Reuses | Mean handshake wall time | Body reads | Body writes | Flush calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Static JSON and file, each 1 MiB | 272 | 272 | 0 | 2.020 ms | 17,408 | 17,408 | 17,680 |
| Small engine JSON | 136 | 16 | 120 | 1.442 ms | 136 | 136 | 271 |

For the large responses there were **64 writes and 65 flush calls per
MiB on average**, with no positive writes of 4 KiB or less. The private
TLS reader delivered 16 KiB on average. The edge's immediate flush
policy also flushes headers. This points to regular fragmentation
between the private TLS reads and the 32 KiB response buffer. It gives
a reason to test two-read coalescing after first data. Header and body
flushes can overlap. Proxy calls do not measure wire frames or packets.

A fresh private connection for every static transfer is intentional
in the original bridge. The general transport can retry a request on
a stale connection, and a URL that looks static can dispatch application
code. The second experiment must preserve single-attempt forwarding
and access checks. Elapsed handshakes can overlap across workers.
Neither their sum nor these instrumented timings establish CPU savings.

### Reproduction

Use the [reference environment](http3-reference-cells.md), pinned client
and an unused output path inside private scratch. In a clean isolated
checkout at the stated source with the pinned offline toolchain run

```sh
"$py" -B scripts/run_http3_delivery_profile.py --client "$client" \
    --name stock --output "$scratch/meter-stock-01"
```

The [runner](../../scripts/run_http3_delivery_profile.py) builds the edge
with `appengine_deliveryprofile`, verifies the clean binary and fixture
sources, then saves `result.json.gz` even on a stopped attempt. The
reader accepts only the fixed numeric shutdown schema. Temporary keys,
host paths and raw logs stay out of the result. The profile cannot be
used to grade an uninstrumented comparison.
