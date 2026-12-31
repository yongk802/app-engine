# Can a safer static forwarding path beat the conventional control?

Owner follow-up to the [no-go](../../transport/native-readiness.md).
The 20-block series measured conventional H1 and H2 on both settings
of the Go edge. Go had higher CPU in every secured comparison with an
interval, even without UDP traffic. The two leads are frequent writes
and the cost of a new private TLS connection for each file. Neither has
a performance claim yet. Keep the default profile, production, Atrium,
the parked sustained investigation and all frozen gates unchanged.

## Isolated experiments

1. **Measure the existing behavior.** Pin the corrected tree, stock
   policy and Go 1.27.5. An opt-in build counts private HTTP reads,
   proxy writes and flush attempts, bytes, private handshakes, verified
   TLS facts, reuse and errors. Use an owner-only synthetic static
   application on IPv4 loopback. One workload per launch including its
   warm-ups. Preserve all raw outcomes. Never export personal data,
   raw headers, scope keys, file names from requests, tokens or logs.
   Counts describe calls at the proxy, not packets. Time client reads
   independently. Check small engine JSON as an untreated control.
2. **Delivery only.** Coalesce subsequent private reads for confirmed
   regular static responses inside the existing response loan. Send
   first data immediately. Keep full end-of-stream, short write,
   deadline, cancellation, resource and cleanup tests. Retain immediate
   streaming on every uncertain or excluded response.
3. **Private reuse only.** Keep current metadata pooling. Test one
   exchange at a time on a narrowly scoped, authenticated HTTP/1.1
   connection. Recheck app access on every request. Require positive
   confirmation of a static file, retire on ambiguity or termination,
   and prohibit an automatic second attempt. Disallow any increase in
   idle, active or total limits. Do not broaden the earlier managed
   read experiment.
4. **Combined.** Only proceed past safety checks. Confirm each treatment
   actually engages, first with counters and then without instrumentation.
   Keep earlier failures. Stop on a security violation and preserve the
   evidence. Rollback at every stage is the original untagged build,
   followed by conventional Uvicorn for ordinary use.

Use only lab builds with explicit treatment selection and keep the
separate receiver-credit profile, managed traffic, public gateway, MCP,
credentials, ranges, conditional requests, compressed output, trailers
and arbitrary streams outside the optimization. A URL suffix, client
header or byte count cannot prove a route serves a file. Rebinding a
formerly static app must not dispatch a dynamic action on an enrolled
connection. No key exchange, client verification, origin or capability
check may be bypassed. No client retry or app-level replay.

## Measurement sequence

Use the [conventional workload and client](2026-12-30-http3-conventional-reference.md)
and its verified 1 MiB file, 1 MiB JSON and engine identity. The first
profile uses four workers and 32 measured exchanges per cell, with warm
H1 and H2 and a fresh-connection check. Diagnostic counts include four
primes per warm cell. Do not use these short runs for latency claims.

For screening compare incumbent nginx plus Uvicorn, corrected stock Go,
delivery only, lease only and both, on the same Mac, with identical
Python for all Go arms. Use balanced order and its reverse, ten blocks,
four workers and 256 timed requests per cell. Warm H1 and H2 are the
first target. Measure the time to first body data, completion p50/p95,
throughput and serving CPU per success. Keep all unissued offers, errors,
body checks, protocol evidence, lifecycle results and process counters.
P99 and p99.9 are unavailable at this size. Prespecify any subsequent
cold, concurrent or HTTP/3 profile separately before observing it.

Use the median paired ratio with 10,000 block resamples and the frozen
seed 20261222. Report both lower and upper 95% percentile bounds.
Screening for an improvement requires an interval on the favorable
side of 1.0 against the appropriate original path. An interval crossing
a non-regression bound is inconclusive. No changed path may earn a win
by losing work. Compare costs per response for the entire stack.
Keep observations from instrumented and plain binaries separate.

A candidate is only worth release consideration if it is safe under
the [frozen requirements](../../transport/acceptance-gates.md), improves
the intended user workload relative to **both** incumbent and Caddy
controls and preserves conventional service. Gains against the old
Go runtime alone are insufficient. Compare Caddy and Go on identical
HTTP/3 workloads separately from conventional traffic. Preserve the
owner limit of less than 1% packet loss per direction. No diagnostic
substitutes for a missing primary treatment, a corrected release build,
the full required 20-block evaluations, independent security review or
owner authorization for activation.
