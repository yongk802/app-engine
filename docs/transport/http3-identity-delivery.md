# HTTP/3 engine identity delivery

The [Linux delivery study](http3-delivery-linux.md) found that the
private connection pool missed ordinary empty HTTP/3 requests to the
fixed engine identity endpoint. The provider supplies a body and an
unknown length for this request. The retry-capable pool only takes
bodyless metadata requests. With a new private connection on every
request, the warm metadata cell spent more CPU than the conventional
and H3 controls.

The later [strict timing comparison](http3-delivery-confirmation.md#linux-http3-metadata)
repeats this experiment after correcting the decision deadline.

## Scope

The [experiment](../superpowers/specs/2026-12-31-http3-identity-reads.md)
adds `appengine_h3identity` to `appengine_staticlease` in the strictly
local opt-in static lab. It is disabled by default. A machine calling
`GET /api/engine` over a verified H3 connection to the exact local
authority can reuse its own private connection after a confirmed empty
end of stream. Every request receives its own envelope, ordinary
middleware checks and generated response. No response is cached.

An unrecognized header, credential, body, query, alias or late trailer
cannot enter the new path. A pending first byte stays on the original
fresh path after the same two-millisecond budget. A successful initial
request can park only an authenticated, fully consumed 1–4096 byte
plain JSON response's connection. The existing lease limits, one
attempt, one-second idle and ten-second lifetime apply. Failed downstream
writes and flushes, changed request scope and frontend closure retire
the connection. The [tests](../../scripts/http3-edge/identity_scope_test.go)
exercise binding, anonymous admission, failure and pending-body handling.
To roll back this change omit the tag. Clear all lab switches to use
the conventional deployment.

## Evidence

Host and guest conditions match the [earlier study](http3-delivery-linux.md).
A setup attempt at `0427a28` stopped before registration because the
binary name collided with the ephemeral identity directory. No traffic
was generated. The runner now separates `bin/` from key material.
All measurements use `ca6dbdfcb174356c63988133b97b159ec7f06d3a`.
The controls are the incumbent nginx H2 stack, Caddy H3 and the combined
Go H3 build from the same source as the new identity build. Both Go
arms retain batching, static leases and mandatory hybrid private mTLS.

The [metered probe](../../benchmarks/results/http3-static-delivery/identity-probe/)
verified 256 timed responses plus 16 primes with no errors. The
combined control made 36 private handshakes across 36 warmed metadata
exchanges. The new arm made four and reused the connection 32 times.
Both made 32 separate handshakes for the 32 fresh clients. Each Go
request had exactly one private write and a verified hybrid connection.
No static file claim was emitted by either build.

The [unmetered run](../../benchmarks/results/http3-static-delivery/identity-timing/)
verified **163,840 timed responses plus 320 primes** across 20 complete
blocks. Each arm and mode used four clients and 1,024 timed requests
per block. No CPU throttling was recorded. In the new path the 80 warm
primes opened 80 connections and all 20,480 measured warm requests
reused them. Of 20,480 fresh connections, 20,478 used new leases and
two went through the verified late-FIN fresh fallback. None reused
a previous client's connection. All released their private resources.

### Median paired ratios

The bounds are per-comparison 95% bootstrap intervals from 10,000
block resamples at seed 20261222. Higher throughput and lower CPU and
latency are preferable. The first byte and entire response often
arrived together on this short message.

| Pair | Mode | Throughput | CPU per success | First byte p99 | Completion p99 |
| --- | --- | ---: | ---: | ---: | ---: |
| identity/both | warm | 3.546 [3.449, 3.637] | 0.268 [0.262, 0.270] | 0.280 [0.245, 0.316] | 0.280 [0.245, 0.316] |
| identity/both | fresh | 1.022 [0.971, 1.046] | 0.990 [0.965, 1.023] | 0.999 [0.885, 1.051] | 0.999 [0.885, 1.051] |
| identity/caddy | warm | 1.003 [0.961, 1.055] | 0.958 [0.933, 0.990] | 0.722 [0.591, 0.886] | 0.723 [0.591, 0.886] |
| identity/caddy | fresh | 0.601 [0.582, 0.612] | 2.054 [2.028, 2.109] | 1.208 [1.124, 1.425] | 1.208 [1.124, 1.425] |
| identity/nginx | warm | 0.895 [0.870, 0.927] | 1.425 [1.393, 1.436] | 1.314 [1.188, 1.507] | 1.311 [1.186, 1.503] |
| identity/nginx | fresh | 0.263 [0.257, 0.272] | 3.533 [3.471, 3.617] | 3.915 [3.067, 4.338] | 3.913 [3.056, 4.335] |

### Absolute medians

CPU is in milliseconds per verified success, latency in milliseconds
and throughput in requests per second. Column medians were calculated
independently. Ratios above pair the same blocks before taking medians.

| Arm | Mode | Requests/s | Engine CPU | Edge CPU | Total CPU | p50 | p95 | p99 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| nginx | warm | 4855 | 0.205 | 0.047 | 0.252 | 0.792 | 0.999 | 1.190 |
| nginx | fresh | 2573 | 0.264 | 0.282 | 0.545 | 1.395 | 2.189 | 2.970 |
| caddy | warm | 4346 | 0.207 | 0.165 | 0.372 | 0.815 | 1.356 | 2.413 |
| caddy | fresh | 1158 | 0.285 | 0.644 | 0.929 | 2.895 | 6.627 | 9.907 |
| both | warm | 1240 | 0.732 | 0.596 | 1.326 | 3.024 | 4.480 | 6.091 |
| both | fresh | 674 | 0.883 | 1.043 | 1.923 | 5.428 | 9.467 | 12.783 |
| identity | warm | 4401 | 0.218 | 0.137 | 0.355 | 0.851 | 1.248 | 1.646 |
| identity | fresh | 679 | 0.882 | 1.045 | 1.934 | 5.412 | 9.425 | 12.531 |

**Decision.** Retain this opt-in optimization for evaluation.
The paired warm result against the previous Go build was 3.55 times
the throughput, 73% less serving CPU per request and 72% lower p99.
Warm CPU and p99 improved over Caddy H3 by 4.2% and 27.7% respectively.
The throughput interval includes both losses and gains. The warm
comparison against nginx H2 lost 10.5% throughput and used 42.5% more
CPU. Fresh connections showed no clear change compared with the Go
control. They remained substantially slower and more expensive than
both incumbent controls. Look at the cost of both handshakes before
drawing conclusions about mobile clients that reconnect frequently.

This workload is a local anonymous engine version read. It gives
no evidence of gains for general API, MCP, remote desktop, mobile
networks, credentialed traffic or mixed-load operation. The lab is off
and all release requirements remain in force.

## Reproduction

[Replay and checksum tests](../../tests/test_http3_identity_evidence.py)
verify the [full summary](../../benchmarks/results/http3-static-delivery/identity-timing/summary.json.gz)
without running network trials.

```sh
python -m pytest -q tests/test_http3_identity_study.py tests/test_http3_identity_evidence.py
```

From the pinned clean source and environment above, with private
absolute scratch outside the checkout, the first command emits a
single probe block digest. Set `PROBE_SHA256` to that digest before
starting the comparison.

```sh
python -B scripts/run_http3_delivery_guest.py --design identity --output "$LAB/probe"
python -B scripts/run_http3_delivery_guest.py --design identity --output "$LAB/timing" \
  --probe "$LAB/probe" --probe-sha256 "$PROBE_SHA256"
python -B scripts/http3_delivery_replay.py "$LAB/timing" "$LAB/probe"
```

**Scope of the 2 ms check.** This build raced a timer against one read.
The scheduler could make both cases ready, and Go could select the
read. The measurements establish what was delivered and counted.
They cannot certify that every enrollment occurred before a strict
two-millisecond deadline. The [worker study](http3-worker-delivery.md)
records this limitation as well.
