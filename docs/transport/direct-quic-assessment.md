# Decision on direct QUIC for agents

**Defer.** No custom wire format, ALPN, client, listener or new MCP
transport is justified by the current evidence for `atrium-yzhv0r.18`.
Keep the optional experiment separate from the native HTTP/3 decision.
No application depends on it. Direct QUIC performance is **NOT TESTED**.

## What the comparisons can answer

In the [corrected mixed workload](http3-architecture-decision.md),
the two 0.5% per-direction trials put the prototype Go HTTP/3 p95 at
94.67 and 104.32 ms. Caddy HTTP/3 recorded 84.58 and 119.25 ms.
Their relative ordering reversed between seeds. The median Go/Caddy
ratio was 0.997. The earlier improvement over the secured HTTP/1.1
reference was available with standard HTTP/3 on both sides. These
historical observations do not measure a custom protocol or the cost of
the full current gateway.

In [two later triplets](http3-mixed-reference.md) the complete supervised
Go 1.27.5 path had short p95 of 109.955 and 82.585 ms. Caddy H3
recorded 79.966 and 65.618 ms. The session with the upload accounted for
19 and 23 of the 26 slowest Go short requests. Caddy also used less CPU.
Both H3 frontends still beat the corresponding nginx H2 runs for this
latency measure. These results point first to shared upload contention,
client scheduling and the private forwarding path. They give no estimate
of the benefit of discarding HTTP semantics.

A [private mTLS reuse test](http3-private-read-study.md) then cut
whole-stack CPU by 14.08% at the paired median without changing the
public protocol. The p95 upper bound still allowed an 18.30% slowdown.
In [all 24 runs](http3-delivery-profile.md) the 128 short requests
on the upload session took longer on average than the other 384.
The most consistent additional time accumulated between issuing the
request and the app marking its arrival. That span includes several
components. A comparison that removes HTTP remains untested.

The [20-block conventional comparison](http3-reference-series.md)
also found higher stack CPU on all 70 secured comparisons with valid
intervals. This held for both TCP-only and UDP-enabled configurations
while the clients used TCP. Replacing HTTP/3 framing would leave that
compatibility cost unaddressed. Address authenticated forwarding and
the measured edge work before considering another protocol.

The [Go 1.27.5 lab](http3-staged-assurance.md) cancelled 200 streams on
each of five paths. The HTTP/3 p95 upper bound was 3.384 ms on local
loopback, compared with 3.543 ms for HTTP/2. There is no matched evidence
that HTTP semantics prevented timely control under an impaired uplink.
[Unsent offers](http3-isolated-client.md) expired in the generator or
encountered six occupied workers before a request reached the transport.
The [bounded-wait experiment](http3-short-admission.md) recovered three
controlled offers within the existing deadline. The live wait arm had
no occupied-slot events. Neither experiment directly tested QUIC stream
priorities. A new protocol would still need admission, scheduling and cleanup.

## What to test first

| Need | Next baseline using existing interfaces | What a future experiment would have to improve |
| --- | --- | --- |
| Tokens, app events and progress | A bounded ordered stream with producer timestamps and the client-visible sequence | First useful event and p95 gaps during a simultaneous upload or download |
| Control, cancellation and heartbeats | Explicit application scheduling with a bounded control queue and deadlines | Intent to upstream cancellation and control delay under saturation, with no data starvation |
| Invocation, results and capability discovery | The [standard MCP profile](standard-mcp.md) with separately authorized discovery and use | Time to authorized result with the same effects, permission checks, compatibility and cleanup |
| Files and telemetry | Integrity checked streams, backpressure and a bounded telemetry budget | Goodput and CPU at equal memory, service fairness and control latency |
| Resumption | Scoped execution records, sequence cursors and explicit uncertain outcomes | Recovery time and missed events across reconnect, with no duplicated effect |

Treat stream separation as a scheduling option. Measure shared congestion,
connection limits, executor contention and reader lag. Compare a tuned
standard HTTP/3 application with any proposed extension under identical
security, loss below 1% in each direction, resource caps, offered load and
token cadence. Use paired, reversed ordering, independent seeds and a
predeclared user-visible gain with confidence bounds and complete outcome
counts. Include a no-loss control, slow consumers and concurrent file,
tool and cancellation traffic. A comparison against HTTP/1.1 alone cannot
answer this question. No one-percent impairment test is authorized here.

## Conditions for reopening

First demonstrate a repeatable limitation in the standard path after
application scheduling and producer stalls have been addressed. Quantify
how much can be attributed to HTTP semantics. Budget the implementation,
maintenance, threat review and additional client support before deciding
whether the possible gain warrants an isolated prototype.

If approved later, specify a distinct versioned ALPN, downgrade and
compatibility rules, frame boundaries and maximum sizes, stream direction
and ownership, authenticated identities, scoped grants, correlation and
execution IDs, terminal states, deadlines, errors, replay resistance,
cancellation, byte and task limits, backpressure and fairness. Require
separate negotiation and qualification. Any custom MCP mapping would be a
nonstandard extension. Keep standard HTTP clients and MCP interoperable,
with independent disable and drain controls. No extension identifier or
wire contract has been allocated.
