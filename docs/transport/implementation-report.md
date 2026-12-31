# App Engine native transport implementation report

**Keep conventional App Engine in service.** The supervised Go experiment
now runs QUIC and HTTP/3 with authenticated forwarding into FastAPI.
Production adoption is blocked. The [milestone review](native-readiness.md)
contains the 25 decisions and the [evidence ledger](native-readiness.v1.json)
records all 38 required cases, receipt hashes and source revisions.

**Four gates passed, four failed and 17 remain blocked.** Every secured
comparison with a complete CPU interval exceeded the 10% allowance.
The Go edge accounted for the larger CPU increase in 69 of those 70
comparisons. The mixed trials beat nginx H2 on short-request latency,
but Caddy H3 was faster and used less CPU than Go on both seeds. No
Atrium, remote desktop or mobile performance gain was measured.

The review package is `e9502dd0d6167bb3336f3373a328b7415c17e69c`.
Its engine startup log exposed the configured app scope in the
gateway test. The count-only correction
`24c4f0bd7e05464ef115c05f4d069c0867787ed3` passed the same
check. The separate [launcher correction](http3-launcher.md) at
`643ceed115afacfc06f439b9bdfb86cd14c851b2` addressed a sign-out
failure that predates the Go path. Each build keeps its own evidence.
All three use Go 1.27.5 and
quic-go 0.67.0. The compiler change rebuilt the target executables.
See [packaging, provenance and unsuccessful attempts](http3-packaged-lab.md)
for exact versions, hashes and commands. The results below distinguish
those builds from earlier selection experiments and later instrumented
clients. No service deployment, live default change or Atrium modification
is part of this report.

## Scope of this verdict

| Stage | What the evidence supports |
| --- | --- |
| Proposed | A custom agent protocol and any use in Atrium remain separate design options. Neither has been trialed. |
| Implemented | App Engine owns an optional Go edge, private authenticated forwarding and an ASGI adapter. The existing Uvicorn path remains available without Go. |
| Tested | Disposable fixtures exercised HTTP/3, TCP fallback, scoped execution, recovery and rollback on the recorded builds. Timed client results include failures and incomplete cases. |
| Qualified | Only individual obligations marked PASS below, within their named profiles. No complete release platform has passed the required matrix. |
| Production | **Hold.** Keep Go, UDP and advertisement off. A release would require a corrected artifact, repeatable performance benefit, full qualification and separate owner approval. |

## Architecture and implementation

**1. Original system.** At `1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`,
Uvicorn served a FastAPI application. ASGI lifecycle, listener identity,
authorization, routing, app discovery, managed child leases and cleanup
shared one state owner. The [request traces](original-architecture.md)
show where authentication, app origins and process policy enter. External
TLS termination, machine client certificates, outbound TLS and signed
publisher content had different trust boundaries. The original audit
found no general post-quantum guarantee for standalone App Engine.

**2. Selection.** The [decision record](http3-architecture-decision.md)
scored Caddy 3.90, Go 3.30, Rust 2.65 and Python 2.35 out of five.
Caddy remains the best-scoring conventional option. Go earned a native
trial because the measured prototype supported TCP fallback and
cancellation, with a practical way to control lifecycle, admission and
identity at the edge. A client scheduling fix helped Caddy as well.
The corrected two-seed median Go/Caddy p95 ratio was 0.997. It offered
no basis for claiming a general speed advantage.

**3. Implemented.** A separately supervised loopback edge handles TLS,
H1.1, H2 and opt-in H3. The browser edge and dedicated machine gateway
use distinct authenticated routes to the same Python state owner.
The [versioned ASGI boundary](asgi-boundary.md) keeps request context,
flow control, deadlines and cancellation close to existing middleware.
Additional changes cover explicit app grants, per-tool grants, bounded
admission, prepared writes, drain and restricted diagnostics.
Direct Uvicorn remains available.

**4. Compatibility.** [Legacy and managed fixtures](http3-packaged-lab.md#integrated-checks-at-e9502dd)
exercised owners and players, existing saves, launch approvals, reusable
sessions and uploads. The [stateless MCP profile](standard-mcp.md)
supports three protocol versions. March 2025 batches containing requests
use finite SSE. The two later versions reject request arrays. The
[staged JSON checks](http3-staged-assurance.md) produced all 15 expected
tool effects across five paths. The public machine role requires the
separate mTLS gateway and bearer. The browser H3 listener cannot provide
that role. On the corrected launcher, Chromium reached the owner
and player catalogs over H3 and reused each session over H2 after
UDP was disabled. App subdomain coverage remains open. No new
streaming MCP transport is claimed. The Go edge refuses WebSocket
upgrades. The original app gateway also rejected generic upgrades.
Keep the owner's earlier [adapter acceptance](asgi-waypoint.md)
separate from native transport qualification.

## Security

**5. What negotiated.** In the strict profiles with verified providers,
the Go frontend and private mTLS hop used TLS 1.3 with X25519MLKEM768.
Classical-only offers were refused in strict mode. The dedicated machine
ingress retained its own certificate policy, including classical X25519.
The [trusted browser trials](http3-packaged-lab.md#public-chain-browser-checks)
verified H3 with default Chromium and Firefox profiles. Chromium reported
the hybrid group. The Firefox observations establish protocol and status.
Certificate signatures remained classical. No post-quantum authentication,
storage protection or universal provider support has been demonstrated.

**6. Controls exercised.** Discovery and invocation use independent
permissions checked by the server. The [broker test](application-permissions.md)
separated two apps and two principals across three live owners, checked
rotation, denied unauthorized access and verified release. The Linux
v3 enforce profile depends on OS controls. Legacy execution remains for
trusted code. In the [admission experiment](http3-identity-admission.md),
holding 16 requests across H2 and H3 produced a 429 on the next request
while a different identity and a post-drain request succeeded.
The [redaction retest](diagnostic-redaction.md) found zero canary hits on
the corrected fixture. It cannot cover every logging sink or undo the
reference build's failure.

## Performance

**7. Mixed traffic.** Short requests in the two
[0.5% loss runs](http3-mixed-reference.md) completed with p95 of
109.955 and 82.585 ms on the Go H3 path, compared with 391.973 and
406.621 ms on nginx H2. Caddy H3 was faster still at 79.966 and
65.618 ms. Relative to Caddy, Go was 37.50% and 25.86% slower on this
measure and consumed 44.12% and 32.97% more whole-stack CPU. All
3,072 comparison requests completed, as did the accompanying 192
streams and 48 uploads. A disproportionate share of the slow Go
requests used the session carrying the upload. Two seeds and these
different full stacks cannot establish the cause, a general advantage
or the frozen performance result.

**8. Conventional traffic and cost.** The [20 completed blocks](http3-reference-series.md)
record 2,948,096 successful timed requests. Two nginx warm-ups returned
502 before the other 1,024 planned requests. The shared control fails
two comparisons on that basis alone. The control error also fails P05.
It does not measure a Go regression.

The other 70 secured comparisons had complete intervals. All 70
exceeded the CPU margin, 48 failed throughput and 32 failed p99.
Across those cells median Go-to-nginx ratios were 1.743 for stack CPU,
0.729 for throughput and 1.254 for p99. The paired CPU increase was
larger in the edge than the engine in 69 cells. Warm and TCP-only
results still showed overhead. The 18 direct Uvicorn comparisons
had no interval failures, but uncertainty left every combined P01
decision open. The [cell table](http3-reference-cells.md) separates
delivery, process costs and order effects. These measurements justify
investigating the authenticated forwarding path and response writes.
They do not isolate the cost of a single algorithm or predict H3 speed.

In a separate [12-pair comparison](http3-private-read-study.md),
reusing a narrowly scoped private mTLS connection lowered CPU in every
pair, a median saving of 14.08%. It delivered all 12,288 scheduled
short requests across both builds. Short p95 rose by 1.17% at the
paired median. The upper bound allowed a slowdown of 18.30%, exceeding
the experiment's 10% limit. Keep the ordinary fresh-socket policy.
On the [upload session](http3-delivery-profile.md), mean short latency
was higher than on the other sessions in all 24 runs. The median extra
time from issue to the app marker was 13.810 ms. A separate
[component profile](http3-request-cost.md) saved 9.482 µs per
account lookup and 44.760 µs per 1 MiB upload in offline fixtures.
These measurements describe different builds and costs.

The subsequent [static and identity confirmation](http3-delivery-confirmation.md)
found a large warm HTTP/3 metadata gain from reusing a verified
private socket. A bounded file reader improved large-response
throughput by about 9% relative to the same Go binary without it.
The gains did not carry through consistently against both external
controls. The limited paths exclude managed traffic and public MCP.
Keep the release decision and mandatory profiles unchanged.

Four separate results constrain interpretation of the
[missed requests](http3-isolated-client.md). The original 36 offers
never left the generator. Moving the generator to a separate guest CPU
did not eliminate misses. The unfinished comparison retained 47 local
misses in one control among the first 16 guests. The [bounded wait](http3-short-admission.md)
then recovered three of three controlled seventh offers when a worker
became free within 100 ms. In the separate live pilot, H3 short delivery
went from 11,999/12,000 to 12,000/12,000, but the second arm never
encountered a full lane. Its upload p95 was higher by 5.21% on H2 and
6.34% on H3. Keep the issue open. No deadline, application quota or
counting rule changed.

The earlier [sustained queue study](http3-periodic-proof.md) saw all
44 queue gauges drain under managed credits. Those samples cannot bound
every kernel allocation or a producer that ignores the credit protocol.
They also predate the review package. P04 remains blocked.

## Reliability and maturity

**9. Demonstrated recovery.** One supported, authorized prepared MCP
write was committed, its acknowledgement was lost and the retry added
zero effects while the same engine held the receipt in memory.
A cancellation race produced one commit. These outcomes
do not confer exactly-once behavior on external tools. [Recovery
semantics](execution-recovery.md) distinguish stream closure, task
cancellation and application side effects. The [loopback measurements](http3-staged-assurance.md#cancellation-on-loopback)
covered 200 cancellations per path with a sibling active. The H3 p95
upper bound was 3.384 ms, compared with 2.673 ms for direct Uvicorn.
The [restart rehearsal](http3-staged-assurance.md) restored authorized
access after failures of the managed child, edge and execution runtime.
The stored value survived. The interrupted child and runtime operations
had unknown outcomes, and the edge operation was lost. No durable event
replay or recovery from a full partition was demonstrated.

**10. Experimental scope.** The private Go runtime, listener,
advertisement, strict provider combinations, measurement overlays and
bounded wait client remain opt-in experiments. Private managed read
reuse requires a separate build tag and missed its latency bound. The only [independently
reused interface](independent-consumer.md) assessed here is the versioned
ASGI boundary. [Direct agent QUIC](direct-quic-assessment.md) is deferred
and untested. A new ALPN and custom transport have no application
dependency or release credit.

**11. Blockers.** The [gate review](native-readiness.md) separates
observed failures from missing evidence. Native Linux x86-64,
deployment-specific providers, desktop CI, release packaging,
non-cooperating applications and recovery conditions require matching
evidence. An emulated x86-64 server on ARM cannot prove native execution. Neither
Android Chrome nor iOS Safari was qualified. The owner's ceiling of
less than 1% packet loss in each direction excludes the fixed 1% primary
treatment. Keep the impaired P02 and R02 decisions blocked until a
revised profile is agreed and independently measured. No original
threshold was weakened to credit a diagnostic.

**12. Operations.** Follow the [operator guide](operator-guide.md).
Use pinned inputs, private loopback sockets, protected credentials,
one execution owner, a separate machine gateway, independent TCP, UDP
and advertisement settings, and the appropriate OS enforcement profile.
Account for the extra process, authenticated hop and certificate lifecycle.
Confirm real protocol negotiation and authorized responses. Withdraw
advertisement on the same origin, drain and restore the incumbent before
checking saved state, permissions and cached clients. The [643ceed rollback rehearsal](http3-packaged-lab.md#launcher-and-startup-corrections)
took 4.219 s on macOS ARM64 and 3.068 s in the Linux ARM64 container.
Both observations fit the 120 s fixture budget. One separate [installed
console shutdown](../superpowers/specs/2026-12-31-http3-installed-check.md)
failed verification after successful H1.1, H2 and H3 responses. Its
process group and known ports were released. Three diagnostic runs
passed without revealing the cause. Keep the original failure open.

## Transfer and adoption

**13. Candidates for reuse.** The ASGI context, independent consumer,
deadline and cancellation tests, scoped tool decisions, bounded queue
checks and measurement methods are candidates for a separate Atrium
study. App-specific credentials, launch policy, broker state and effect
records remain application responsibilities. Remote desktop encoding,
media delivery, radios and device battery use were outside this lab.

**14. Incremental path.** The [hypothetical integration](atrium-portability.md)
keeps FastAPI and existing clients, baselines actual Atrium paths,
tests a parallel private listener on one low-risk workload, then evaluates
selected streaming and control traffic against the original path. Each
stage needs its own access checks, reliability cases, real devices and
reversible routing. No Atrium improvement has been measured here.

**15. Production decision.** No. The goal is a secure execution platform
with measurable benefit across identity, app contracts, MCP, resources
and recovery. Negotiating a new protocol alone cannot meet that goal.
Passing individual obligations permits only the specific conclusions
listed below. A later canary and any default switch require separate
owner authorization. Atrium would require its own project.

**16. Independent review.** Start with a single corrected release
candidate. Have an independent reviewer check artifact provenance and
advisories, certificate and grant rotation, role separation, request
normalization, bounded overload and cancellation, broker enforcement,
secret handling and every diagnostic sink. Repeat all required
compatibility, timing, memory, failure and rollback cases on that
candidate. Resolve observed failures and document residual risk before
asking for an activation decision.

## Decisions by gate

See [the individual lane findings](native-readiness.md) for the evidence
and limitations behind each outcome. All decisions apply to the reference
package unless a narrower scope is stated there.

| Gate | Requirement | Verdict |
| --- | --- | --- |
| F01 | Launcher and app parity | **BLOCKED** |
| F02 | HTTP negotiation and fallback | **BLOCKED** |
| F03 | Existing MCP client and finite JSON parity | **BLOCKED** |
| F04 | Managed stream and upload behavior | **BLOCKED** |
| S01 | Listener and backhaul boundary | **BLOCKED** |
| S02 | Browser and machine authorization | **BLOCKED** |
| S03 | Public-role MCP authorization | **PASS** |
| S04 | Broker enforcement and separation | **PASS** |
| S05 | Verified TLS policy and interop | **BLOCKED** |
| S06 | Early-data policy and authorized reconnect | **BLOCKED** |
| S07 | Request normalization and conformance | **BLOCKED** |
| S08 | Provider and admission budget conformance | **BLOCKED** |
| S09 | Evidence redaction | **FAIL** |
| S10 | Pinning, provenance and dependency review | **BLOCKED** |
| P01 | Conventional non-regression | **FAIL** |
| P02 | Primary managed mixed workload | **BLOCKED** |
| P03 | Process-stack CPU efficiency | **FAIL** |
| P04 | Sustained mixed-transport capacity and memory | **BLOCKED** |
| P05 | Workload evidence quality and parity | **FAIL** |
| R01 | State-changing outcome under lost acknowledgement and retry | **PASS** |
| R02 | Upstream cancellation and reclamation | **BLOCKED** |
| R03 | Reconnect, failure and active graceful drain | **BLOCKED** |
| L01 | Platform and client evidence | **BLOCKED** |
| L02 | Independent versioned transport consumer | **PASS** |
| O01 | Independent disable and rollback | **BLOCKED** |

## Evidence and reproduction index

The 18 deliverables below map to checked-in files. Follow each report
for its pinned checkout, build inputs, command, conditions, raw or
sanitized observations and limits. The
[readiness verifier](../../scripts/check_transport_readiness.py) checks
receipt digests and decision consistency. It cannot run a missing trial.

| Deliverable | Evidence |
|---|---|
| 1. Original architecture | [Inventory and traces](original-architecture.md) and [source map](original-architecture.v1.json) |
| 2. Security and cryptography | [Original trust boundaries](original-architecture.md), [TLS parity](http3-tls-parity.md), [private policy](http3-private-policy.md) and [providers](http3-deployment-tls.md) |
| 3. Baselines | [HTTP/1.1](http1-baseline.md), [managed](managed-http1-baseline.md), [resources and TLS](resource-tls-baseline.md) and [Caddy](http3-proxy-control.md) |
| 4. Alternatives | [Candidate trials](http3-candidate-trials.md), [corrected comparison](http3-mixed-upload-retry.md) and [decision matrix](http3-architecture-decision.md#weighted-alternatives) |
| 5. Decision | [ADR](http3-architecture-decision.md) and [scores](http3-architecture-decision.v1.json) |
| 6. Target architecture | [Runtime topology](http3-architecture-decision.md#target-architecture-for-the-lab) and [implemented lab](http3-go-lab.md) |
| 7. Transport interface | [ASGI](asgi-boundary.md), [integration](asgi-waypoint.md) and [independent consumer](independent-consumer.md) |
| 8. Threat model | [Assets, trust boundaries and threat register](threat-model.md) |
| 9. Application contract | [Manifest permissions and compatibility](application-permissions.md) and [legacy checks](http3-packaged-lab.md#integrated-checks-at-e9502dd) |
| 10. MCP | [Supported profile](standard-mcp.md) and [failure semantics](execution-recovery.md) |
| 11. Roadmap | [Implementation checkpoints](http3-architecture-decision.md#implementation-and-decision-checkpoints) and [activation prerequisites](native-readiness.md#conditions-for-a-first-opt-in-trial) |
| 12. Qualification | [Frozen gates](acceptance-gates.v1.json), [procedures](qualification-plan.md) and [matrix](qualification-matrix.v1.json) |
| 13. Performance | [Static comparison](http3-reference-series.md), [mixed comparison](http3-mixed-reference.md), [private connections](http3-private-read-study.md), [delivery timing](http3-delivery-profile.md), [queue measurements](http3-periodic-proof.md), [isolated uploads](http3-isolated-client.md) and [bounded admission](http3-short-admission.md) |
| 14. Security qualification | [Staged assurance](http3-staged-assurance.md), [redaction](diagnostic-redaction.md), [grants](application-permissions.md) and [security decisions](native-readiness.md) |
| 15. Deployment and rollback | [Isolated packaging](http3-packaged-lab.md), [drain](active-drain.md) and [restoration](operator-guide.md#stop-and-restore) |
| 16. Troubleshooting | [Operator diagnosis](operator-guide.md#troubleshooting-before-another-run) and [signals](observability.md) |
| 17. Future integration | [Atrium assessment](atrium-portability.md) and [optional protocol decision](direct-quic-assessment.md) |
| 18. Implementation and readiness | This report, [gate decisions](native-readiness.md), [machine-readable evidence](native-readiness.v1.json) and [receipts](../../benchmarks/results/2026-12-30-readiness/) |
