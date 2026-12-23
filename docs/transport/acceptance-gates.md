# Standalone App Engine transport acceptance gates

**Frozen December 22, 2026, before native candidate trials.** The machine-readable
thresholds, required gate IDs, and test profiles are in
[acceptance-gates.v1.json](acceptance-gates.v1.json). The
[threat model](threat-model.md) maps security and reliability checks to the
trust boundaries. This gate set defines evidence requirements. Candidate and
control results will be recorded against these IDs as they are measured.

## Baseline and comparable paths

The frozen reference is the App Engine release engine at
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. Use the reviewed
[stock HTTP/1.1](http1-baseline.md), [managed/MCP](managed-http1-baseline.md) and
[resource and verified HTTPS/TCP](resource-tls-baseline.md) receipts from
`5b42748087123ceaa588792d51cb4218bc3d1f5d` to reproduce the workloads. Their
digests are pinned in the gate file.

The resource receipt observed 12,960 successful static requests and 3,240 full
TLS 1.3 handshakes on one Mac. The median handshake was 1.33 ms. Across the 36
static cells, only two had throughput relative ranges within 5% and four had
P99 relative ranges within 10%. Relative range is the maximum minus the
minimum, divided by the median of the three trials. The stored receipts
therefore establish workload behavior, peer negotiation and descriptive
latency. Gate decisions use fresh controls interleaved with the candidate.

| Reference or candidate path | Use in qualification |
|---|---|
| Pinned Uvicorn, direct loopback HTTP/1.1 | Compare the candidate's equivalent conventional HTTP/1.1 path, warm and cold. |
| Pinned incumbent behind its verified HTTPS/TCP edge | Compare the equivalent conventional secured path and the secured incumbent's result in the primary mixed workload. Enable and prove the documented H2 configuration with a compatible pinned client when the incumbent supports it. A missing build or setup for advertised H2 blocks the comparison. Use verified HTTP/1.1 only if an applicable control preflight establishes the incumbent lacks H2 in the matched mode. Record that decision before candidate measurement. |
| Conventional HTTP/3 proxy with pinned Uvicorn | Measure the reference H3 control with verified H3 and its supported TCP fallback. Report the edge and engine together. |
| Candidate conventional path | Exercise H3 disabled and H3 enabled with TCP forced. Both states must pass their paired conventional cells. |
| Candidate native H3 path | Verify the App Engine-owned listener, certificate and ALPN independently. Compare the same mixed workload with the secured incumbent and conventional H3 proxy. |

Capture the direct incumbent's mixed-workload result when feasible as plaintext
reference context. Apply each gate to its matching security and protocol profile.
For app behavior use the same fixture revision and granted operations across
paths. During control preflight record client and dependency pins, the selected
TCP protocol, certificate and key-agreement policy, observed ALPN, stream and
buffer budgets, workload integrity, instrumentation limits and control
repeatability. Publish this manifest before exposing candidate results. A run
using the decoupled engine is a separately identified waypoint.

## Performance decisions

### P01 conventional compatibility

For the three fixed workload types at 1, 4 and 16 clients, pair warm
connection-reuse and fresh-connection trials as separate cells. Use the
engine identity response, a 1 MiB JSON response and a 1 MiB file. Cover
verified HTTP/1.1 and advertised HTTP/2 on the equivalent secured path.
HTTPS cold trials use full handshakes. Verify each connection state on the wire.

The lower confidence bound for candidate/control successful request rate
must be at least **0.95**. The upper confidence bound for candidate/control
P99 request latency must be at most **1.10**. Apply both criteria to every
required cell in both candidate flag states. Use the same end-to-end
successful response and latency definitions as the incumbent receipt.

### P02 primary H3 benefit

The primary measurement is **P95 short managed request latency** in a
fixed mixed workload under **50 ms RTT and 1% random loss per direction**,
with zero added jitter and no added bandwidth cap. Use the verified
impairment harness with paired deterministic seeds. Each of eight matched
epochs uses four valid managed sessions on the same app origin. Start one
48-event SSE stream per session, with 8 KiB per event and a 25 ms interval.
After all four emit their first event, start one 1 MiB upload, paced as
64 KiB chunks with a 40 ms interval. Rotate the upload session across epochs.
Schedule 64 short requests round-robin at 12.5 ms intervals, with at most two
short requests active per session. Each epoch requires at least 32
scheduled arrivals and eight issued requests while all four streams and
the upload are active. Capture every scheduled request, queue
time, completion and error. Measure latency from the scheduled enqueue
time to complete response. Requests that finish after an SSE stream or
upload has ended remain in the cohort.

Prime one frontend connection per logical client in both H3 arms and in
the H2 arm where available. On HTTP/1.1 use a pool of up to four connections
per logical client so an active SSE stream, upload, and two short-request
slots have ordinary TCP capacity. Record actual reuse, allocations and
overlap. Wait for the four complete streams, upload and all 64 short
outcomes before starting the next epoch.

Against the H3 proxy, the native median paired ratio must be **at most 0.90**,
and the confidence interval's upper bound must be **below 1.00**. Against
the equivalent secured incumbent, the upper bound must be **below 1.00**.
This distinguishes the value of native integration from the gain of using H3
at the network edge. Long streams must finish with all expected events, and
uploads and short responses must verify their expected contents. F04 and
R02 separately require cancellation proof under the same impairment. Connection,
request and application errors stay visible. Across positive fixture cells,
the allowed extra error rate and the allowed unexpected failure count are zero.
Intentional overload and policy refusals are recorded in their own cases.

### P03–P05 resources and measurement quality

Measure CPU across all required engine, app and edge processes. Normalize
static runs by successful requests and the primary profile by the exact
complete eight-epoch batch above, from first SSE launch to completion
of all scheduled work. The upper bound on the
candidate/control CPU ratio is **1.10** for each required conventional cell
and against each secured control in the primary profile. Record process-level
time as well as the normalized total. A reference below the instrument's
measurable resolution leaves that cell blocked until precise data exists.

For the sustained profile, warm up for five minutes and run for **30 minutes**.
Use two authorized logical lanes, each holding eight active SSE streams
with 24 events of 8 KiB at a 40 ms interval. Replace completed streams.
Each lane offers ten short requests per second and one 1 MiB upload every
five seconds. Use one H3 lane and one verified TCP lane on H3-capable
paths. Use two matched TCP lanes on the incumbent. Record offered and
observed concurrency, completed work and refusal by lane.

Set the test envelope to 32 connections, 16 request streams per connection,
16 in-flight requests per identity, and 16 active executions **per app**.
Bound queued request and response payloads together at 256 KiB per stream
and 16 MiB across the adapter. Record configured or effective provider,
transport and kernel socket-buffer bounds and associated evidence.
Track each component's CPU and resident memory, connections, streams,
tasks and leases. Verify bounded refusal or backpressure at capacity and
successful permitted work afterwards. These settings apply to the isolated
comparison. Supported deployments document their own effective constraints.

Use the first and last five-minute post-warm-up windows. For each component and
the conservative summed RSS, the permissible growth in window medians is the
larger of **10 MiB or 5% of the first window's median**. Record any retained
allocator pages alongside live object counts. Every
connection, stream, queue and owned task must also satisfy the documented
limits and reclaim conditions. Record capacity as observed at the offered
load and profile used.

### Sampling and verdicts

Predeclare per-arm workload and sample counts and a fixed ordered list of
24 block IDs with arm orders and seeds. Use the first 20 valid complete
blocks. Counterbalance the order within each block. Use the same pinned
fixtures, offered load, hardware and dependency/profile settings for each
pair. Retain all raw timings and counters. The estimator is the **median of
the within-block ratios**. Use a two-sided 95% percentile bootstrap with
10,000 block resamples and seed `20261222`. A block, with its arms kept
together, is the resampling unit. Stop at 20 complete valid blocks or after
attempt 24. Fewer than 20 valid blocks leaves the comparison blocked.
Exclude an entire block only for a predeclared independent instrument or
environment fault with retained evidence. Timeouts, errors and resource
refusal caused by a path under study remain outcomes and cannot be
replaced.

Require at least 200 successful timings per arm and block for P95, 1,000
for P99, and 10,000 for any P99.9 claim. Otherwise report that quantile as
null with its sample count. The historical P99 values based on 120 samples
describe the baseline's variability and serve as planning evidence.
Warmed per-connection RSS deltas at concurrency 16 were zero at the sampled
resolution. The receipt contains separate connection and active-stream draws.

Apply failure rules first if two conditions overlap. For other cases, use
this exact interpretation of the paired confidence interval.

| Check | Pass | Fail | Otherwise |
|---|---|---|---|
| Conventional throughput | Lower bound ≥0.95 | Upper bound <0.95 | Blocked |
| Conventional P99 and CPU ratio | Upper bound ≤1.10 | Lower bound >1.10 | Blocked |
| Primary against proxy H3 | Point ≤0.90 and upper bound <1.00 | Lower bound >0.90 | Blocked |
| Primary against incumbent verified TCP | Upper bound <1.00 | Lower bound ≥1.00 | Blocked |

The proxy H3 row intentionally requires a 10% point-estimate win and
confidence in a benefit. For example, a point of 0.88 with a 95% interval
of 0.83–0.96 passes that row. Integrity and authorization failures or
unexpected errors fail the applicable checks independently of the interval.
A path cannot earn a performance pass by losing scheduled work.

## Security, compatibility and recovery

- **F01–F04.** Verify the normal launcher, supported apps, approvals, saves,
  HTTP fallback, uploads, streams and existing MCP behavior. A normal verified
  client must fall back successfully when UDP is unavailable. An H3-only
  client must report unavailability in that case. Use a real browser and
  independent H3 CLI, with audit evidence of actual negotiated protocol.
  Keep the existing HTTP/1.1 path and advertised HTTP/2 support. The current
  standalone HTTP upgrade behavior remains part of the incumbent contract.
- **S01–S10.** Run the [threat model](threat-model.md) checks through supported
  clients and isolated synthetic fixtures. Preserve the explicit distinction
  between local bearer MCP and public-role mTLS plus bearer. Preserve scope,
  approval, per-route body and time budgets, existing broker enforcement,
  and redaction. Verify allow/deny results and actual outcomes at each TLS hop.
  The first qualified profile disables early data. For a hybrid-required
  route, the proof includes verified full handshakes with a named group and
  policy refusal when the client cannot satisfy it. Record outcomes for a
  supported compatibility route separately. Only maintainers' libraries
  handle protocol and cryptographic internals.
- **R01–R03.** Freeze case schedules and expected side effects before runs.
  Covered idempotent operations produce one authorized outcome across retries,
  and cancellation cannot falsely report reversal of already completed
  external effects. Verify at least 200 upstream cancellation observations per
  profile, with P95 at most **100 ms on loopback** and **250 ms under the primary
  impairment**. Observe upstream cancellation before releasing the session.
  Use a common monotonic measurement domain or a causal observation with
  documented uncertainty. After an interruption, recover supported work
  within **2 seconds** from observed link restoration to the first verified
  authorized response or expected resumed event, with same-child proof for
  a preserved gateway session. Reclaim owned work within **10 seconds**.
  Time graceful drain from requesting shutdown with the finite stream active
  until all events arrive and the engine and required child processes exit.
  That fixture must finish within **5 seconds**.
  Include a concurrent sibling stream, lost acknowledgement and retry,
  completion/cancellation race, managed process failure, transport runtime
  failure, and execution runtime restart. Unsupported execution replay or
  resumption requires an explicit documented outcome and cleanup.
- **L01–L02.** Qualify native transport on Linux x86-64, Linux ARM64, macOS
  ARM64, and the supported Linux container profile. Validate ordinary
  compatibility on existing supported clients, including Windows native
  and applicable WSL configurations. Record distinct evidence for each
  configuration. Preserve the repository's existing supported platform and
  Python CI lanes. Test MCP client compatibility with the existing
  `2025-03-26`, `2025-06-18`, and `2025-11-25` versions. Mobile claims
  require a matching Android Chrome or iOS Safari device run, including
  negotiation, app use and fallback. Demonstrate reusable versioned interfaces
  with an independent consumer fixture and document the incremental reuse
  boundary with FastAPI retained.
- **O01.** Keep independent listener and advertisement controls, with H3 off
  by default. Rehearse disable and rollback in an isolated candidate. Verify
  state, grants and verified conventional requests resume within
  **120 seconds**, with an H3 advertisement lifetime of at most 60 seconds
  in the lab. Exercise a client with cached advertisement as well as a fresh
  client. Verify protocol drain and stable data before declaring rollback.

### Required lane mapping

| Lane | Scope |
|---|---|
| One pinned performance reference host | Full P01–P05 and numeric R02/R03 comparisons. Prefer the baseline macOS ARM64 host. If preflight needs another host, pin it and rerun all controls there before candidate results. |
| Each required native platform | Live F01–F04, S01–S02, S05–S06 and R02–R03 smoke coverage, including correct outcomes and cleanup. Use the reference lane for numeric timing. |
| Each distinct shipping listener/provider/backhaul profile | S01, S05–S08 and O01. Verify TLS profiles, protocol/budget behavior and rollback in the supported topology. |
| Linux enforce and public-role lab profiles | S03–S04, S09, R01 and R03. Use supported Linux enforce and the supported isolated mTLS edge to verify the boundaries, plus execution failure and retry semantics where offered. |
| Each existing conventional platform | F01–F03, S01–S02 and R03 conventional compatibility and shutdown, plus its existing CI coverage. |
| Release evidence and integration | S09–S10 and L01–L02. Cover each platform/provider artifact and the reusable interface. |

## Evidence and changes after freeze

Record `PASS`, `FAIL`, `BLOCKED`, or `NOT TESTED` for each gate and required
matrix cell. A directly observed failure takes precedence over incomplete
coverage within the same category. Required unsupported, inconclusive,
missing or unrun coverage prevents qualification. Identify unsupported
optional features with profile, reason and owner, and omit their claims.
The [required criteria](acceptance-gates.v1.json) govern readiness separately
from the weighted architecture score. Keep the ADR weights at security and
cryptography 25%, reliability 20%, performance 15%, compatibility 10%,
maintainability 10%, future Atrium portability 10%, complexity 5%, and cost 5%.

Retain the exact Git and dependency identities, configuration and policy hash,
run parameters, redacted logs, raw samples including error outcomes, observed
negotiation, and per-gate verification reference. Use synthetic data and
bounded logs. Exclude private keys, bearer values, session material, raw
payloads, personal data and unredacted deployment details. Record any high or
critical finding and explicit owner disposition before readiness. Changing
any frozen threshold, required scope or exclusion after results requires
documented justification, explicit owner review, a versioned gate revision
and fresh evidence alongside the prior verdict.

The next verification tasks create the test plan and impairment fixtures
against these gate IDs. Enabling native H3 in production remains subject to
separate authorization.

[MCP transport reference for the pinned client profile](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
