# Native HTTP/3 milestone review

**No-go for activation. Keep Uvicorn as the default.** Go, UDP service
and HTTP/3 advertisement remain opt-in lab features only. The reviewed
package is `e9502dd0d6167bb3336f3373a328b7415c17e69c` with
Go 1.27.5 and quic-go 0.67.0. The [packaging report](http3-packaged-lab.md)
identifies each artifact. This decision for `atrium-yzhv0r.28` concerns
standalone App Engine. It grants no permission to deploy or change Atrium.

## Evidence boundary

The [machine-readable review](native-readiness.v1.json) records the reasoning and
receipt digests for all 38 required lane decisions. The [frozen gates](acceptance-gates.md)
and [qualification matrix](qualification-matrix.v1.json) define which
profiles count. Findings from the corrected logging build, historic
baselines, alternate measurement clients and other architectures remain
attached to their own revisions. None can erase a failure or fill a
missing mandatory profile on the package under review.

- Functional — **BLOCKED**
- Security — **FAIL**
- Performance — **FAIL**
- Reliability — **BLOCKED**
- Portability — **BLOCKED**
- Operations — **BLOCKED**

The 25 gates contain 4 PASS, 4 FAIL,
17 BLOCKED and 0 NOT TESTED outcomes.
A pass applies to the named obligation within its specified scope. A
failure takes precedence over incomplete evidence. No weighted score or
overall average can override a required check.

| Gate | Obligation | Decision | Evidence and limitation |
| --- | --- | --- | --- |
| F01 | Launcher and app parity | **BLOCKED** | [Conventional sign-out](http3-launcher.md) failed on the incumbent and review source. It passed after correction. The required platform and app browser checks are incomplete. |
| F02 | HTTP negotiation and fallback | **BLOCKED** | The [browser checks](http3-launcher.md) recovered over H2 on the corrected build. Complete client and platform coverage is missing. |
| F03 | Existing MCP client and finite JSON parity | **BLOCKED** | [Three MCP versions](http3-staged-assurance.md) produced all 15 expected effects on the Mac. Other required machines lack equivalent evidence. |
| F04 | Managed stream and upload behavior | **BLOCKED** | [Mac streams and uploads](http3-staged-assurance.md) passed. Complete impairment and native target checks remain open. |
| S01 | Listener and backhaul boundary | **BLOCKED** | [Private roles and certificates](http3-packaged-lab.md) were exercised on specific paths. Other deployments need end-to-end identity verification. |
| S02 | Browser and machine authorization | **BLOCKED** | Grant enforcement and refusal worked. [Sign-out](http3-launcher.md) required a client correction. Full role coverage remains open. |
| S03 | Public-role MCP authorization | **PASS** | [Machine authorization](http3-staged-assurance.md#rechecking-the-exact-reference-with-external-fixtures) refused the wrong role, missing bearer, discovery-only calls and a revoked key before dispatch. |
| S04 | Broker enforcement and separation | **PASS** | [Linux ARM64 enforce](application-permissions.md) separated apps, owners and state. Changing a secret invalidated only the affected session. |
| S05 | Verified TLS policy and interop | **BLOCKED** | [Negotiated groups](http3-packaged-lab.md) are known for tested legs. Provider and release coverage remains incomplete. |
| S06 | Early-data policy and authorized reconnect | **BLOCKED** | [Early data and reconnect](http3-packaged-lab.md) passed the maintained fixtures. Other profiles lack matching verification. |
| S07 | Request normalization and conformance | **BLOCKED** | [Adapter cases](http3-staged-assurance.md) alone cannot qualify each provider and protocol boundary. |
| S08 | Provider and admission budget conformance | **BLOCKED** | [Admission and cleanup](http3-identity-admission.md) need an integrated same-build set of every limit and provider test. |
| S09 | Evidence redaction | **FAIL** | The [engine startup log](diagnostic-redaction.md#gateway-failure-and-correction) exposed app scope during the gateway test. Both later packages passed the same limited fixture. |
| S10 | Pinning, provenance and dependency review | **BLOCKED** | [Version screening](http3-packaged-lab.md#version-screening-at-e9502dd) is limited to the listed package sets and dated data. |
| P01 | Conventional non-regression | **FAIL** | [Conventional cells](http3-reference-cells.md) include 48 throughput and 32 p99 interval failures. Two more comparisons lost the same control. |
| P02 | Primary managed mixed workload | **BLOCKED** | The [two 0.5% triplets](http3-mixed-reference.md) favor Caddy. The required impairment exceeds authorization. |
| P03 | Process-stack CPU efficiency | **FAIL** | [Stack CPU](http3-reference-cells.md) exceeded the margin in 70 complete comparisons. Two more share the failed control. Primary mixed CPU remains unqualified. |
| P04 | Sustained mixed-transport capacity and memory | **BLOCKED** | [Historical steady-state results](http3-periodic-proof.md) and [newer pilots](http3-short-admission.md) leave the 30-minute release comparison and full buffer accounting open. |
| P05 | Workload evidence quality and parity | **FAIL** | Two [nginx warm-up failures](http3-reference-series.md#coverage-and-the-failed-control) prevent static outcome parity. Matched stream, upload and MCP evidence is also incomplete. |
| R01 | State-changing outcome under lost acknowledgement and retry | **PASS** | The [prepared MCP save](http3-staged-assurance.md) survived a lost acknowledgement with zero new effects on retry while the same engine retained its receipt. |
| R02 | Upstream cancellation and reclamation | **BLOCKED** | [Loopback timing](http3-staged-assurance.md#cancellation-on-loopback) passed. The required impaired and platform trials are incomplete. |
| R03 | Reconnect, failure and active graceful drain | **BLOCKED** | [Restart and reconnect](http3-staged-assurance.md) restored service. Interrupted requests still had unknown or lost outcomes. Fault and platform coverage remains incomplete. |
| L01 | Platform and client evidence | **BLOCKED** | The [supported target matrix](operator-guide.md#where-the-evidence-applies) still lacks native x86-64 and complete desktop CI. |
| L02 | Independent versioned transport consumer | **PASS** | An [independent FastAPI app](independent-consumer.md) used the versioned ASGI boundary with the same helper bytes. |
| O01 | Independent disable and rollback | **BLOCKED** | [Switch and rollback](operator-guide.md) succeeded on the measured ARM64 profiles including the [launcher correction](http3-packaged-lab.md#launcher-and-startup-corrections). One installed console shutdown failure remains unexplained. |

The [later delivery experiments](http3-delivery-confirmation.md)
found gains on selected Go paths and remaining losses to the controls.
The new evidence applies to a private experimental build. It leaves the
package decisions above and the requirements below unchanged.

## Conditions for a first opt-in trial

1. Select one corrected build. Reproduce startup redaction, review
   the shipped artifact and provider inventory, and complete an
   independent security assessment. Escalate any unresolved high or
   critical finding to the owner.
2. Close observable compatibility, resource and recovery gaps on the
   required native, conventional, identity and deployment profiles.
   Validate lifecycle ownership, real clients and rollback from a
   primed client on the release artifacts.
3. Meet conventional throughput, latency and CPU gates and demonstrate
   the required mixed-workload advantage against both baselines. The
   owner's loss ceiling excludes the original 1% treatment. A different
   primary profile requires an explicitly reviewed revision and new
   controls. Preserve every earlier finding.
4. Review all required passes on that build. A subsequent opt-in
   canary would still need explicit owner approval, an approved target,
   a bounded cohort and a rehearsed [rollback](operator-guide.md#stop-and-restore).
   Enabling the default would be a separate decision after evaluating
   actual client outcomes and operational reliability.

The [direct QUIC assessment](direct-quic-assessment.md) and
[Atrium portability assessment](atrium-portability.md) are independent
of this admission decision.

## Verify the review

From the review checkout, run the command below to check gate and
lane coverage, source bindings, receipt hashes and verdict precedence.
The command verifies consistency. It cannot substitute for reading the
measurements or an independent security assessment.

```sh
.venv/bin/python -B scripts/check_transport_readiness.py docs/transport/native-readiness.v1.json
```

### Export review decisions by test ID

```sh
.venv/bin/python -B scripts/check_transport_readiness.py docs/transport/native-readiness.v1.json --cells
```

This emits one record for each of the 38 gate and lane combinations in
the [matrix](qualification-matrix.v1.json), with the required field
names, original test IDs, reason and references into the evidence map.
Each reference supplies the tested profile, source revision, reproduction
instructions, file names and SHA-256 values. The review ID binds the
canonical JSON content. A cohort identifies one lane on the review
subject. These identifiers describe a retrospective review. They are
separate from the recorded seeds, case names, observations and manifests
of the underlying experiments. No missing platform or provider test can
be reconstructed from the review. A release trial requires a complete
expanded manifest before collection.

### Optional exclusions

| Scope | Status and reason | Decision owner |
| --- | --- | --- |
| Custom agent QUIC and nonstandard MCP transport | NOT TESTED. No established benefit over standard HTTP/3. No wire protocol implemented. | App Engine owner |
| Android Chrome and iOS Safari | NOT TESTED. No device-family evidence for negotiation, fallback and launcher behavior. | App Engine owner |
| Native Windows and WSL HTTP/3 | NOT TESTED. No matching native binary and launcher qualification on a supported target. Conventional client coverage remains a required obligation. | App Engine owner |
| WebSocket upgrades on the experimental edge | Unsupported. The [original app gateway](original-architecture.md) also refused generic upgrades. No WebSocket-over-H3 claim. | App Engine owner |
| Atrium adoption | NOT TESTED. A separate project and separate permission are required. | Atrium owner |
