# Standalone App Engine transport qualification plan

Use this plan to qualify an opt-in native HTTP/3 candidate against the frozen
[acceptance gates](acceptance-gates.v1.json), with the [gate rationale](acceptance-gates.md)
and [threat model](threat-model.md) as references. The
[qualification matrix](qualification-matrix.v1.json) assigns test IDs,
fixture IDs, evidence and execution lanes to every required gate. All matrix
checks start `NOT TESTED`. The historical HTTP/1.1 receipts establish control
workload and instrumentation behavior. Candidate qualification requires fresh
runs in disposable standalone instances with synthetic apps, credentials and
private networking. Production and Atrium are outside this plan's scope.

For managed P04 use the [fixed reader and mandatory ss control](http3-p04-upload.md).
The historical replay retains the previous verdicts. A short upload comparison
is diagnostic only and cannot meet the sustained duration requirement.

## Assemble the run

1. **Pin the inputs.** Record candidate and incumbent revisions, build and
   fixture digests, effective profile and policy hashes, dependency locks,
   binaries, provider and client versions, OS, architecture, runner image or
   device, topology role aliases, and available instrumentation. Verify the
   frozen receipt digests. Provision private origins, independent browser
   profiles, a lab CA and ephemeral role credentials. Use isolated state,
   predeclared grants and disposable processes for each cohort. Derive client
   trust from the lab CA and verify each intended peer.
2. **Prove the controls.** Reproduce `incumbent_direct` and
   `incumbent_verified_tcp` at the frozen release revision and pin a
   conventional `proxy_h3` over that same release. Verify actual routed hops,
   certificates, ALPN and app outcomes using equivalent grants, workload,
   deadlines and admission. Exercise advertised H2 with a compatible pinned
   client before selecting the secured primary control. Use verified H1 as
   primary only with preflight evidence that matched incumbent H2 is
   unsupported. A missing H2 build, client or setup on an advertised profile
   leaves its required cells `BLOCKED`. Record proxy H3 and its TCP fallback
   as distinct observations. Record any decoupled-engine waypoint separately.
3. **Freeze the run manifest before candidate data.** Expand the matrix lanes
   across their required platforms, clients, policies, deployment profiles and
   workload dimensions. Assign each cell a test ID and cohort ID, with
   independent stable aliases for the expanded dimensions. Predeclare
   expected outcomes and side-effect counts, time and resource budgets,
   workload sizes, scenario schedules, applicable modes, acceptance checks
   and evidence paths. For comparisons also freeze controls, seeds, block
   order, instrumentation resolution, independent invalidation reasons and
   control-to-control repeatability. Record required capabilities missing
   at preflight and the affected cells.
4. **Run through normal entry points.** Dispatch from the frozen manifest by
   test ID, normal client or fixture actor, and profile. The lane runner
   prepares only that cell’s disposable state, then captures structured
   assertion results, diagnostics and cleanup. Use the conventional candidate
   with H3 disabled, the H3-enabled candidate forced onto verified TCP, and
   the independently verified native H3 path where applicable. Keep fixture state
   equivalent across arms. Measure positive work, authorized failure recovery,
   and expected policy refusals with their own declared outcome counts. Record
   a receipt for every planned cell and finalize each fixture on success,
   failure or cancellation. Archive the manifest, observations and verdicts.

### Existing fixtures and CI

The matrix's `fixtures` register names the reusable source paths and describes
what to extend for live candidate trials. Reuse the deterministic
[static benchmark](../../scripts/benchmark_transport.py),
[managed app](../../scripts/transport_benchmark_app.py),
[managed runner](../../scripts/benchmark_managed_transport.py), and
[resource runner](../../scripts/benchmark_transport_capacity.py) as workload
references. Their incumbent usage and limits are documented in the
[HTTP/1.1](http1-baseline.md), [managed and MCP](managed-http1-baseline.md), and
[resource and TLS](resource-tls-baseline.md) baselines. Keep generated payloads
reproducible by fixture revision, seed, byte length or digest. Use route and
operation aliases for correlation and separately count app dispatches and
committed synthetic effects.

Preserve the [conventional CI](../../.github/workflows/ci.yml) jobs on Linux,
Windows and Intel macOS across their pinned Python 3.10–3.13 versions, plus
launcher, multiplayer, browser, dependency and locked-input checks. Reuse
[conventional release smoke](../release-testing.md) on supported targets and
[real Linux broker coverage](../../.github/workflows/security-isolation.yml)
on a disposable runner with enforce mode. A passing existing job supplies
regression evidence for its actual configuration. Live candidate negotiation,
public-role mTLS, broker safety, timings and native platform runs each require
matching live evidence.

## Execution lanes

| Lane | Run each declared cell on |
|---|---|
| Reference performance and timing | One pinned reference host, preferably the baseline macOS ARM64 M4 Max. Run all controls again if another host is selected before candidate measurements. Evaluate the full performance matrix and numeric recovery requirements here. |
| Each native platform | Linux x86-64, Linux ARM64, macOS ARM64 and the supported Linux container. Run live functional and security smoke plus recovery and cleanup. Check native Windows and WSL where applicable and record the optional support result. |
| Each listener, provider and backhaul profile | Each distinct shipping combination, with both effective TLS policies as applicable, including the authenticated private hop where present. Run protocol conformance, budget and rollback tests. |
| Linux enforce and public identity | Isolated supported Linux with broker enforcement and the supported lab mTLS edge. Run access, isolation, redaction, retry and failure cases at their proper boundaries. |
| Each conventional platform | Existing Linux and macOS targets, Windows desktop and applicable WSL. Run supported standalone clients and the current conventional CI matrix. |
| Release artifacts and integration | Every applicable platform/provider artifact and the independent versioned-interface consumer. |

### Network impairment prerequisite

Use the [isolated Linux helper](network-lab.md) for live
link conditions and attach its machine-readable observation receipt to the
consuming cells. Run probes and application traffic between the owned private
endpoints through the same shaped path. Verify the actual treatment and
route before the timed run and capture link/cleanup observations afterwards.
Keep a clean path, the declared primary impairment treatment and the intended
interruption/restoration scenario identifiable. For fallback, prove UDP is
unavailable while verified TCP remains usable. For the primary workload,
verify 50 ms RTT, independent 1% random loss per direction, zero added jitter
and no added bandwidth cap. Reuse the paired seeds across arms and retain
actual configuration and observation evidence. Evaluate measured treatment
against a predeclared probe and uncertainty policy.

If the reference host uses a separate Linux network fixture, record the
route through it and keep the topology and measurement setup identical
across arms. Pin the actual performance host before exposing candidate
results. Use a common monotonic clock for recovery timing or retain causal
observations and their uncertainty. Missing required treatment, route proof
or timing resolution leaves the dependent result `BLOCKED`. Keep healthy
transport controls and impairment failures distinguishable in the receipt.

## Application and protocol checks

### Launcher, HTTP and MCP (`Q-F01`–`Q-F04`)

- Open the launcher with owner and granted player sessions. Publish fixture
  apps under their declared origins. Exercise static load and file download,
  manifest handling, managed launch and session reuse, grant approval, saves
  across reopen or restart, and a verified upload. Compare observable behavior
  with the incumbent. Exercise existing WebSocket upgrade behavior through the
  supported conventional path. Exercise H3 upgrade only for a claimed mode.
- Run the pinned Chromium launcher workflow and an independent pinned H3 CLI
  through the actual native listener. Correlate authorized responses with
  verified H3 ALPN and frontend/backhaul path evidence. Verify H1 CLI and
  launcher access and any advertised H2 mode. Repeat with listener disabled,
  advertisement cleared or expired, and UDP unavailable. A normal verified
  client should use working TCP fallback when available. An H3-only client
  should report H3 unavailable under the same UDP condition.
- For each frozen MCP version, use the regular initialization, declared
  session behavior, scoped discovery and tool invocation workflow. Compare
  finite JSON outcomes and protocol errors with the incumbent. Check granted
  and refused actions with dispatch and side-effect counters. Use a local
  bearer fixture here and independently qualify the public role in `Q-S03`.
  Any claim about additional streaming needs its own live evidence.
- Open a real finite SSE stream and verify first-event timing, event order,
  pacing and content by sequence, byte counts and digest. Check upload byte
  integrity at both ends. Observe cancellation, an unaffected sibling and
  a subsequent authorized response under the required path treatment. Run
  the associated cancellation cases on the primary impairment as well as
  loopback in the reference lane.

### Identity, isolation and TLS (`Q-S01`–`Q-S06`)

- Observe listening roles and confirm an ordinary client can reach only its
  intended boundary. Check effective scheme, authority and peer identity at
  the receiving side with an authorized request. Verify private backhaul scope
  and ordinary refusal for a client lacking that hop's identity or role.
- Use two principals and two exact app origins. Compare granted owner/player
  actions with ordinary cross-scope, wrong-origin and revoked access refusals.
  Verify authorization again at the existing dispatch boundary for a body
  already in flight during a fixture-controlled revocation. Assert the app
  dispatch and state outcome as well as the external response.
- For the isolated public MCP edge, use separately provisioned valid,
  wrong-role or absent client identities and independent bearer states.
  Verify an authorized scoped call succeeds, including separate checks for
  discovery and invocation. Verify ordinary refusal for missing credentials,
  insufficient grant or pre-dispatch revocation. A tool request carrying
  untrusted model text follows the same server-side policy checks.
- On a disposable Linux enforce runner, exercise authorized app execution,
  per-app state writes, read-only app source, scope-owned writable storage,
  approved process ownership, granted service access and scoped synthetic
  secret delivery. Verify ordinary denial using canaries for other-app state,
  out-of-scope file/link access and ungranted services. Verify the intended
  secret and grant after scoped rotation. Use an unavailable-broker fixture
  profile to check that managed execution is refused without dispatch.
- At every affected TLS endpoint, use maintained providers and pinned clients
  to observe verified certificate result, role, TLS version, ALPN and the
  actual named group. Include TLS 1.3 on QUIC. In `hybrid_required`, observe
  `X25519MLKEM768` for a capable client and policy refusal for a verified
  classical-only client. In `compatibility`, preserve independently verified
  policy and allow classical negotiation only where explicitly permitted.
  Verify certificate rejection and the appropriate role checks independently.
  Check that any fallback preserves the relevant policy.
- Confirm early data is disabled through effective provider policy and
  maintained conformance evidence. Exercise a normal reconnect and supported
  migration, checking that the established or renewed identity retains its
  authorized scope. Where migration is unsupported, capture the documented
  reconnect result. Correlate the authorized operation with `Q-R01` to check
  uniqueness across retry.

### Conformance, budgets and release checks (`Q-S07`–`Q-S10`)

- Test supported headers, request bodies and ordinary canonical metadata
  through the adapter and live client. Use maintained protocol conformance
  cases for standards-defined invalid input and verify equivalent application
  refusal before dispatch where appropriate. Check route-specific header,
  body and time budgets, protocol-appropriate stream termination and a
  subsequent healthy request on the applicable scope.
- Supplement conformance with bounded robustness testing of owned pure
  request normalization and validation boundaries. Use small synthetic
  inputs and maintained corpus cases, with explicit seed, input-size,
  time, memory and iteration bounds in the manifest. Run locally against
  isolated test functions and count each outcome, timeout and unexpected
  exception. Assert deterministic allow/refuse outcomes, bounded work,
  preserved canonical values for valid inputs and no dispatch from a refused
  input. Keep provider wire behavior within maintained upstream conformance.
- Record versioned provider conformance for address validation and
  anti-amplification. Exercise handshake and idle deadlines plus connection,
  stream, identity, app, request/response and payload queue limits with
  bounded normal fixture traffic. Check at the configured boundary and after
  pressure clears, including a successful permitted request. Record live
  work and transport/kernel buffers through cleanup.
- Emit unique redaction canaries through synthetic credentials, scopes and
  payloads. Scan each hop's logs, metrics, failure reports and exported
  receipts for the canaries before retention. Verify bounded structured
  correlation and public TLS metadata with no sensitive values emitted.
- Verify source, lock and artifact digests against build and release
  provenance. Audit changed dependencies including the actual transport and
  provider for each shipped artifact. Bind findings and disposition to the
  precise version, scope, evidence, mitigation and review expiry. Confirmed
  invariant failures remain `FAIL`. Unresolved high or critical findings
  require explicit owner review before readiness.

## Performance and resource checks (`Q-P01`–`Q-P05`)

- **Conventional parity.** Expand the frozen conventional matrix across
  identity, 1 MiB JSON and 1 MiB file workloads at concurrency 1, 4 and 16.
  Pair warm and fresh cells separately in both candidate flag states. Use
  matched loopback H1 and the equivalent secured TCP modes. Warm connections
  are primed per client and reuse is observed. Fresh TLS cells must show full
  verified handshakes. Count only complete, verified responses for successful
  throughput and use the incumbent's end-to-end latency definition.
- **Primary mixed workload.** Use one verified app origin with four valid
  managed sessions under the verified impairment. Each of eight epochs starts
  one stream per session with 48 events of 8 KiB at 25 ms intervals. After all
  emit their first event, start a 1 MiB upload in the rotating session, paced
  at 64 KiB every 40 ms. Schedule 64 short requests round-robin at 12.5 ms
  intervals with eight active slots and at most two active per session. Verify
  at least 32 scheduled arrivals and eight issued requests while all streams
  and the upload are active.
  Keep all outcomes and measure short latency from scheduled enqueue through
  complete response. Finish every epoch before beginning the next. Verify
  one connection per logical client for H3 and H2, and a pool of up to four
  per client for H1. Pair the same workload with both secured controls.
- **CPU.** Sum precise CPU counters for each required edge, engine and app
  process. Divide by successful work in static cells and by the exact full
  eight-epoch batch in the primary cell, timed from stream launch to final
  completion. A coarsely quantized or zero reference leaves the comparison
  `BLOCKED`. Retain per-process counters and process ownership.
- **Sustained resources.** After five minutes of warm-up, run 30 minutes with
  two separately authorized lanes. Each lane holds eight active streams of
  24 events at 8 KiB and 40 ms, replaces completed streams, offers 10 short
  requests per second and one 1 MiB upload every five seconds. Pair H3 and
  verified TCP lanes on H3-capable profiles with two matched TCP lanes on the
  incumbent. Use the frozen 32-connection, 16-stream-per-connection,
  16-request-per-identity and 16-active-execution-per-app lab envelope. Measure
  pending adapter payload per stream and globally against 256 KiB and 16 MiB
  respectively, with provider, transport and kernel buffering accounted for
  separately. Verify observed budget limits, predictable backpressure or
  refusal, post-overload success and zero retained request work. Document
  effective limits separately for each supported deployment. Compare first
  and last five-minute post-warm-up windows per component and in summed RSS.
  The maximum growth in median RSS is the larger of 10 MiB or 5% of the
  first window's median. Observe both warm idle connection and active stream
  memory draws, live streams/tasks/leases and any retained allocator pages.
- **Completeness.** Report relevant latency, first-event timing, throughput,
  byte counts, payload digests, status/success denominators, uncertainty and
  missing data for static, upload, streaming, mixed-session and scoped MCP
  workloads. Keep intentional refusals separate. Unexpected request and
  fixture-integrity failures fail the applicable comparison independently of
  interval estimates. There is zero permitted increase in error rate.

Run the first 20 valid complete blocks from 24 preordered attempts. Counterbalance
arm order and keep the seed, fixtures, clients, policy and environment matched
within blocks. Invalidate a whole block only for a predeclared independent
instrumentation or environment fault with retained evidence. Path errors,
timeouts and refusals remain outcomes. Fewer than 20 valid blocks is `BLOCKED`.
Use the median of within-block ratios and the frozen two-sided 95% paired block
percentile bootstrap with 10,000 resamples and seed `20261222`. P95 requires 200
successful samples per arm per block, P99 requires 1,000, and optional P99.9
requires 10,000. Report a quantile below its minimum as null with its count.
Use the [frozen performance verdicts](acceptance-gates.md#sampling-and-verdicts)
for every required cell. Inconclusive intervals or insufficient required
measurement precision are `BLOCKED`.

## Recovery, interop and rollback

| Test | Schedule and observe |
|---|---|
| `Q-R01` | Test lost acknowledgement and normal retry for supported idempotent operations. Use the predeclared effect log to verify one authorized result. Exercise a concurrent completion/cancellation case and verify an already-committed effect remains accurately reported. Record uncertainty explicitly when a terminal result cannot be established. |
| `Q-R02` | Cancel one active stream while a sibling completes. Verify upstream observation before lease teardown, healthy-child continuity where supported, and cleanup of owned stream, work and process resources. In the reference lane collect at least 200 observations per profile. Cancellation P95 is at most 100 ms on loopback and 250 ms under primary impairment. Verify cleanup within 10 seconds in the timed cases. |
| `Q-R03` | Interrupt the owned link, restore it and use a fresh verified client. Measure from confirmed restoration to the first authorized result or expected resumed event, with same-child proof for a preserved gateway lease. The bound is 2 seconds. Separately exercise managed child failure, transport runtime failure and execution-runtime restart. Verify advertised resume or durability, or a documented terminal/uncertain result and cleanup. Start graceful shutdown while a finite stream is verified active. The reference fixture must deliver all events and exit the engine and required child within 5 seconds from the shutdown request. Verify owned resource cleanup within 10 seconds. Native and conventional smoke verify correct outcomes and cleanup on their assigned lanes. |
| `Q-L01` | Collect distinct receipts from the native, conventional and container targets and required clients. Preserve the current platform/interpreter CI and verify standalone clients on supported targets. Record optional native Windows/WSL support and scope. Gate an Android Chrome or iOS Safari claim on the actual device family, verified negotiation, forced TCP fallback and real launcher use. |
| `Q-L02` | Build and run an independent consumer against the [reviewed, versioned transport contract](asgi-boundary.md). Run a request, response and cancellation through that contract with FastAPI retained. Confirm the declared version and refusal behavior, save reproducible build/output evidence, and document the boundary for incremental reuse. |
| `Q-O01` | Confirm both listener and advertisement are off by default and independently disable them under isolated normal traffic. With lab advertisement lifetime at most 60 seconds, verify rollback with both cached and fresh clients, preserved data and grants, verified conventional access, and drained cleanup. Measure from the predeclared rollback trigger to recovered service and verified state. The bound is 120 seconds. |

## Receipt and verdict contract

The matrix is a versioned plan. Its `checks` give stable IDs, lane memberships,
fixture references, expected evidence and `initial_status`.
`required_lanes` keys exactly match the frozen JSON. A candidate runner can
join checks to lanes by `test_id`, expand the manifest’s scope dimensions and
validate receipt fields using `cell_receipt`. A planned test starts
`NOT TESTED` until it has an execution result or a known blocking prerequisite.
The shared network observation receipt is linked by `prerequisites`.

- The run manifest binds the matrix and gate-set versions and hashes, candidate
  and control identities, fixture revisions, policies, environment, precise
  setup, schedules, seeds and the complete cell inventory.
- Each cell receipt names `run_id`, `test_id`, `gate_id`, `lane_id`,
  `cohort_id`, the relevant profile/platform/client aliases, `status`,
  `reason` and local `evidence` references. For a comparison include block/arm
  ID, raw outcomes and counters, denominators, estimates, confidence intervals
  and exclusions. For a failure or recovery check include the expected and
  observed result, side effects, resource ledger and cleanup. Attach the
  network observation receipt where the manifest declares its use.
- `PASS` means all required assertions for the cell are evidenced. `FAIL` is an
  observed violation, including a frozen fail rule. `BLOCKED` is a missing
  prerequisite or inconclusive evidence, including an unsupported required
  configuration. `NOT TESTED` is a planned cell without an execution result.
  Report optional support exclusions with reason, scope and owner. Roll up
  required cells with precedence `FAIL`, `BLOCKED`, `NOT TESTED`, `PASS`.
  Readiness requires every frozen gate to pass and applicable owner review.
- Retain only the evidence allowed by the frozen gate file. Use redacted role
  aliases and bounded logs. Keep private keys, key logs, credential values,
  session identifiers, raw app payloads, personal data and unredacted
  configuration outside the receipt bundle. Retain the earlier verdict if a
  threshold, required platform, workload or exclusion changes. A fresh gate
  revision needs justification, owner review and fresh evidence.
