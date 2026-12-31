# Reusing a private mTLS connection for managed reads

**Keep the fresh-connection control.** The alternate used less whole-stack
CPU in every pair, a median saving of 14.08%. Short-request p95 was
higher in seven of twelve pairs. The paired median increase of 1.17%
hides wide uncertainty, with the upper bound at +18.30%. This exceeds
the 10% limit on regression.

The [registered experiment](../superpowers/specs/2026-12-31-http3-backhaul-study.md)
tests a specific cost behind the [mixed result](http3-mixed-reference.md).
The production decision remains **BLOCKED**. Go, UDP and advertisement
stay disabled by default. The experiment also requires a separate build
tag. The installed lab and the registered conventional trials use the
ordinary policy.

## What changes

The general Go HTTP pool can retry some operations. The App Engine
control deliberately uses a fresh authenticated connection for each
app request to avoid replaying unknown effects. The control's pooled
exception for engine metadata stays unchanged. This gives a concrete
cost to measure when one client sends many short requests on a single
front connection.

The alternate build can lease one HTTP/1.1 connection to the private
engine for one request at a time. A subsequent request may use that
socket only if it matches the same frontend connection, authority,
exact managed session path, cookie and authorization header. The lease
keeps an ephemeral equality digest. No credential, scope digest or
app payload appears in the report. The engine receives the request's
own identity context and credentials and checks its permissions again.
A socket grants no permission.

Only GETs with a verified empty body are eligible. A normal HTTP/3
GET may have no length. A one-byte read distinguishes end of stream
from a request carrying data. When data, trailers or an error appear,
or the read is still pending after 2 ms, use the fresh path. Preserve
the initial read, without replacing the stream deadline. This work is
bounded by the exchange limit. POSTs, uploads, query strings, the
`/apps/` route, the dedicated MCP gateway and the separate receiver-credit
lab remain outside the change.

The [single connection](https://pkg.go.dev/net/http@go1.27.5#ClientConn.RoundTrip)
makes one attempt. If a cached socket fails, report the failure. Never
retry it on another socket. Keep only an eligible 200 after the
response copy reaches EOF and closes without error. A final short
write, cancellation, partial body or refused request retires the socket.
This checks completion at the proxy boundary. It cannot show what the
remote user received or prove that a side effect was undone.

[NewClientConn](https://pkg.go.dev/net/http@go1.27.5#Transport.NewClientConn)
bypasses the normal idle pool. The Go 1.27.5 implementation also
consults the ordinary per-host counter on HTTP/1 close. The experimental
dialer is a separate clone without that counter. It retains the common
128-socket admission function, TCP_NODELAY setting, private target and
verified TLS configuration. The other transports retain their existing
limits. The alternate reserves 16 idle sockets for metadata and 16 for
managed reads, with at most one idle lease per frontend. A parked lease
expires after one idle second or ten seconds from birth, whichever
comes first. An active transfer may finish. Closing the backend stops
new leases and closes the tracked sockets.

## Before the comparison

Both [Linux ARM64 binaries](../../benchmarks/results/2026-12-30-readiness/reads-build-summary.json)
were built twice on macOS ARM64 at
`e4d666655b206cdbaf3173bf639e47d66af18381`. Each repeated build
had the same digest. Both use Go 1.27.5, quic-go v0.67.0, the same
Python archive, image, client and unmodified credential rules.
The [focused tests](../../benchmarks/results/2026-12-30-readiness/reads-go-focused.json)
issued eight consecutive reads per frontend. The [wire test](../../scripts/http3-edge/read_wire_test.go)
verified ALPN on the frontend and X25519MLKEM768 on both hops. The
private engine verified the edge's client certificate.

| Frontend | Control completions | Control private sockets | Alternate completions | Alternate private sockets |
| --- | ---: | ---: | ---: | ---: |
| HTTP/1.1 | 8 | 8 | 8 | 1 |
| HTTP/2 | 8 | 8 | 8 | 1 |
| HTTP/3 | 8 | 8 | 8 | 1 |

The same test verified a different request envelope on each read.
The loss fixture executed once, closed before the reply and surfaced
502 even when the request supplied an idempotency header. A subsequent
new read succeeded. A deterministic cap test filled the shared permits
in memory, verified refusal on all three paths and checked zero permits
held after concurrent metadata and managed requests stopped. Separate
checks covered revocation, scope transitions, late trailers, interrupted
responses, active shutdown, expiry and cancellation. For each build
[74 Go tests](../../benchmarks/results/2026-12-30-readiness/reads-go-full.json)
and [48 race tests](../../benchmarks/results/2026-12-30-readiness/reads-go-race.json)
passed. [Go vet](../../benchmarks/results/2026-12-30-readiness/reads-go-vet.json)
and [87 Python checks](../../benchmarks/results/2026-12-30-readiness/reads-python.json)
also passed.

The [two probes](../../benchmarks/results/2026-12-30-readiness/reads-probe-summary.json)
verified H3, TLS 1.3 and the metadata response. No managed lease
was used. The [four original-policy controls](../../benchmarks/results/2026-12-30-readiness/reads-control-summary.json)
delivered all 2,048 short requests. Whole-stack CPU ratios between
repeats were 1.0117 and 0.9859. Short p95 ratios were 1.0561 and
0.9216. These show variability within the same policy. No noise
adjustment applies to the experimental decision.

## How much changes with connection reuse

This [schedule](../../benchmarks/results/2026-12-30-readiness/reads-pairs-plan.json)
uses a fresh private ARM64 Linux guest per arm on one M4 Max host.
Only loopback is available. The workload has a quota of four CPUs and
1,536 MiB of RAM. Each seed is
for client-to-edge loss. Add one for edge-to-client loss. Every arm
requests 0.5% loss and 25 ms delay in each direction. The comparison
uses the compatibility frontend, a verified private mTLS hop and four
sessions on four H3 connections. Each batch covers eight epochs.
Primers, health checks, release and shutdown have their own checks.
CPU sums the edge, engine and managed application during the batch.
It excludes load generation. Short latency starts at scheduled time.
The [retained summary](../../benchmarks/results/2026-12-30-readiness/reads-pairs-summary.json)
binds the two binary hashes and the unrounded measurements in all
24 compressed observations. Each pair uses the same certificate and
the same application archive. Reversing the build order on alternate
pairs limits drift. A seed cannot ensure identical losses for two
different sequences of packets.

| Seed | First | Fresh p95 ms | Reuse p95 ms | Fresh CPU ms | Reuse CPU ms | Reuses |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 20261222 | Fresh | 86.715 | 87.382 | 5049.2 | 3835.2 | 452 |
| 20261224 | Reuse | 86.632 | 82.414 | 4791.3 | 3629.0 | 457 |
| 20261226 | Fresh | 101.829 | 99.151 | 4063.2 | 3589.3 | 449 |
| 20261228 | Reuse | 72.066 | 73.796 | 3848.8 | 3284.0 | 456 |
| 20261230 | Fresh | 166.183 | 123.190 | 4087.6 | 3603.2 | 446 |
| 20261232 | Reuse | 108.928 | 134.810 | 3953.2 | 3616.3 | 432 |
| 20261234 | Fresh | 105.003 | 124.214 | 4188.6 | 3623.4 | 429 |
| 20261236 | Reuse | 84.573 | 83.319 | 4348.7 | 3477.8 | 452 |
| 20261238 | Fresh | 80.429 | 81.692 | 3823.7 | 3460.8 | 457 |
| 20261240 | Reuse | 88.847 | 96.906 | 4299.9 | 3573.4 | 447 |
| 20261242 | Fresh | 124.797 | 85.776 | 4615.9 | 3496.4 | 460 |
| 20261244 | Reuse | 96.166 | 112.649 | 4006.5 | 3629.9 | 433 |

All **12,288 short requests, 768 streams and 192 verified 1 MiB uploads**
completed. Across the 24 runs, observed loss peaked at
0.2869% toward the edge and 0.3109% toward the client. The directional counters include setup, health checks
and teardown. The largest combined CPU sampling time in a run was
0.173 ms. Each arm has 512 short samples, insufficient
for p99 or p99.9 under the frozen rules.

## Paired decision

Each ratio divides the reuse result by the fresh result **within** one
seed. A lower value is better. The median interval uses ordered ratios
two and eleven out of twelve. Its nominal coverage is 99.37% under
independent continuous sampling with a common median. Shared hosts and
repeated traffic patterns can violate those assumptions.

| Metric | Median ratio | Interval | Min–max | Pairs lower |
| --- | ---: | ---: | ---: | ---: |
| Stack CPU per batch | 0.8592 | 0.7575–0.9060 | 0.7574–0.9148 | 12/12 |
| Scheduled short p95 | 1.0117 | 0.7413–1.1830 | 0.6873–1.2376 | 5/12 |

For the two seeds also used in earlier work the CPU ratios were
0.7596 and 0.7574.
Their p95 ratios were 1.0077 and 0.9513.
For the ten additional seeds the median CPU ratio was
0.8733 (range 0.7575–0.9148).
The median p95 ratio was
1.0199 (range 0.6873–1.2376).

**Hold the experiment.**
The predeclared screen requires full delivery and integrity, median
CPU ratio at most 0.90, CPU upper bound below 1.00 and p95 upper
bound at most 1.10. The alternate missed the p95 upper bound requirement.
Keep the ordinary build. This study cannot establish superiority to
Caddy, certify the package, or change the primary loss treatment.

## Where the time went

The fresh and reuse columns show separate medians in milliseconds.
The ratio uses the same seed for both measurements. This distinction
explains why the raw p95 median fell slightly while the paired ratio
exceeded one. CPU components need not sum to the median stack total.

| Measurement | Fresh | Reuse | Ratio |
| --- | ---: | ---: | ---: |
| Edge CPU | 1319.7 | 977.8 | 0.7369 |
| Engine CPU | 2302.1 | 2036.2 | 0.8758 |
| Managed app CPU | 526.1 | 560.1 | 1.0962 |
| Stack CPU | 4138.1 | 3596.3 | 0.8592 |
| Scheduled short p95 | 92.506 | 92.144 | 1.0117 |

One quarter of offers shared a session with the concurrent upload.
Among the 26 slowest per run, those requests accounted for
236/312 (75.64%) with fresh sockets and
250/312 (80.13%) with reuse.
The corresponding medians of the per-run mean client queue delay for
these tail samples were 16.1587 and 2.6344 ms.
These are associations. This study cannot attribute the tail to a
particular scheduler, handshake, or packet loss.

The tagged build recorded **5,370 reuses**
(429–460 per batch)
and 882 new private dials on that path. At most nine
health lookups per batch can contribute, so at least
5,262 reuses served short requests. Other requests can take
the fresh path. The parked managed pool peaked at 5 of 16.
At workload close every alternate reported zero idle and active
leases. After backend close the tagged build retained zero shared
socket permits in every run. The control omits these counters.
Both builds peaked at six of 32 frontend connections and eight of
64 exchanges.
Neither build saw an admission refusal and both finished with zero
frontend connections and exchanges. All guests were removed.

## Which costs deserve further work

These measurements have different versions, clocks and units. Their
values cannot be added to predict the cost of an end-to-end request.

* **Request processing.** Across six [matched component pairs](http3-request-cost.md)
  the account lookup saved 9.482 µs of thread CPU per call. Checking
  upload headers once saved 44.760 µs per 1 MiB upload relative to the
  plain reader. At the measured offer rate these savings amount to about
  1.052 ms per five seconds. Keep the forced account refresh and byte
  limit. An identity cache would require a new revocation analysis.
* **Asynchronous I/O and copies.** A [simultaneous observation](http3-joint-memory.md)
  found 32,910 B in edge copies, 35,514 B held by QUIC and 301,906 B
  of response credit over 16 exchanges. Credit tracks a promise to the
  sender. Adding it to occupied bytes could double count the same data.
  Preserve bounded reads, sends, cancellation and the original queues.
  A zero-copy path would need provider-specific evidence of ownership
  and release under cancellation.
* **Allocation and instrumentation.** The [Go diagnostic fixture](observability.md)
  increased allocations from 39 to 46 and bytes from 3,256 to 3,968
  per proxy operation. A [different tracking fixture](http3-periodic-p04.md)
  cut median Python CPU by 55.2% with consistent final state. Its
  Go update recorded zero heap allocations. Keep full tracing optional.
  These figures exclude opaque provider pools and user application heaps.
* **Serialization.** The [MCP contract](standard-mcp.md) allows both
  text and structured data in a finite result. The [queue study](http3-mcp-queues.md)
  measured 147,632 B across three ingress queues for a 147,456 B JSON
  body. This value includes wire overhead and excludes decoded Python
  objects. Preserve the encoded size limits and standard client interface.
  There is no isolated result here supporting a new binary encoding.
* **Workers and scheduling.** The [isolation study](http3-isolated-client.md)
  found delayed engine-loop pulses near 34 of 36 local misses. The
  [bounded-wait pilot](http3-short-admission.md) rescued three
  deterministic offers when one of six workers became free in time.
  The live alternate never filled its lane. Keep the overload decisions
  and [independent-principal admission check](http3-identity-admission.md).
  There is no measured reason to enlarge queues or weaken the deadline.
* **Application startup.** The [managed baseline](managed-http1-baseline.md)
  measured 222.31 ms median from cold launch to ready in five trials and
  7.93 ms for 15 warm opens on the same child. Session reuse is worth
  retaining where authorized. This historical macOS legacy fixture
  cannot justify a process pool across owners or applications.
* **Private forwarding.** The change under test keeps HTTP/1.1
  serialization between Go and Python. The measured delta includes
  connection setup, private TLS, allocation and scheduling. The
  [provider observations](http3-tls-parity.md) include client startup
  and teardown. Neither study isolates cryptographic instructions,
  interpreter time, or the full cost of the language boundary. Keep
  authentication intact and avoid introducing a new IPC format.

This profile leaves the original sustained reader experiment paused.
The additional observer-only guest comparison has no result and earns
no qualification credit. Aging, overload, revocation during reuse,
high session churn, slow consumers, memory pressure and independent
review on the same deployment build remain prerequisites to adoption.

## Reproduce on the reference host

Start at the exact measurement revision above. Use the preprovisioned
host, locked Python environment and local image from the
[mixed setup](../superpowers/specs/2026-12-30-http3-mixed-replay.md).
The runner verifies the source, offline module pins, image, credentials,
guest ownership and isolated namespace. Nothing uses an external
network. Keep the launcher disabled outside each guest. Set `py`
to the prepared CPython 3.15.2 executable and `scratch` to an empty
private directory outside the checkout. Run without concurrent load.
Keep logs private. Run these steps sequentially in Bash.

```bash
set -euo pipefail
umask 077
unset SSLKEYLOGFILE DOCKER_CONTEXT DOCKER_HOST
export PATH="$HOME/sdk/go1.27.5/bin:$PATH"
export GOWORK=off GOTOOLCHAIN=local GOPROXY=off GOENV=off GOMAXPROCS=2
test "$(go env GOVERSION)" = go1.27.5
(
  cd scripts/http3-edge
  for flags in '' '-tags=appengine_readreuse'; do
    go test -p=1 $flags -count=1 -v -run '^TestPrivateRead' -timeout=80s .
    go test -p=1 $flags -count=1 -race -v -timeout=210s .
    go test -p=1 $flags -count=1 -v -timeout=210s ./...
    go vet -p=1 $flags ./...
  done
)
study() { "$py" -B scripts/run_http3_read_study.py "$@"; }
study build --out "$scratch/build"
```

Inspect both binaries and the build summary. Use the SHA-256 of that
file as `build_pin`. Repeat the check after each stage, including
teardown, offers, directional loss and CPU inputs. Record the verified
SHA-256 of each preceding summary before invoking the next command.

```bash
inputs=(--build "$scratch/build" --pin "$build_pin")
study probe "${inputs[@]}" --out "$scratch/probe"
study control "${inputs[@]}" --previous "$scratch/probe" \
  --previous-pin "$probe_pin" --out "$scratch/control"
study pairs "${inputs[@]}" --previous "$scratch/control" \
  --previous-pin "$control_pin" --out "$scratch/pairs"
```

Replay the retained evidence in the reporting checkout with
`python -B -m pytest -q tests/test_http3_read_study.py tests/test_http3_read_evidence.py`.
The control has no lease counters. Its evidence covers the shared cap
fixture and guest cleanup. The alternate additionally reports the active
and idle counts before pool close and remaining socket permits after
close. Roll back by removing the build tag and restoring the ordinary
lab executable, or disable the entire [lab](operator-guide.md).
