# Standalone App Engine transport threat model

Gate set [AE-TRANSPORT-GATES-v1](acceptance-gates.v1.json) · December 22, 2026

## Scope and assets

This model covers the opt-in native HTTP/3 listener, its HTTP fallback, and
every hop that terminates or translates a request before App Engine executes
it. It applies to each candidate from Python, Rust, or Go. The transport
selection, process topology, optional direct QUIC protocol, and future Atrium
adoption have separate decision records. Qualification uses disposable
standalone instances, synthetic applications and credentials, and private
test networks. Production and Atrium changes require a separate owner decision.

Protect browser and machine identities, grants, app state and code, startup
approval records, deployment keys and certificates, local services, execution
outcomes, files, and availability. Assume a remote client can disconnect,
reconnect, send unsupported input, or exhaust its configured allocation.
Assume an invited player, a stolen scoped credential, an untrusted web origin,
an app or dependency with malicious behavior, and a model producing arbitrary
tool requests. An authorized operator controls release and credentials. Keys
and controls administered by the operating system, such as a root-managed
Linux broker, remain distinct from application-level permissions.

## Trust boundaries

| Boundary | Authority that crosses it | Control to preserve |
|---|---|---|
| Client to listener | Verified TLS identity where configured, HTTP authority, bearer or browser session | The maintained protocol provider authenticates the connection. The server independently authorizes origin, principal, route and action. |
| Listener to adapter and engine | Canonical authority and scheme, verified peer and role assertion, request body and cancellation | The listener owns trusted metadata. A separate adapter uses an authenticated and private backend hop with explicit trust policy. The backend preserves its loopback/listener gate and validates the identity it receives. |
| Engine to registry, gateway and runtime | Host approval, app and target identity, session lease, permission grants | Bind the lease to the active principal, app origin and approved app configuration. Recheck current grants at access and revocation boundaries. |
| Runtime to managed process and storage | Approved executable and manifest, app/tenant scope, permitted files, services and secrets | Preserve broker-backed enforcement where required. A scoped process sees permitted data and egress only. Legacy local mode requires the existing trusted-app posture. |
| Assistant and MCP to execution | Versioned request, scoped identity, tool and app grant, model-generated arguments | The server owns authorization. Origin, role and bearer checks precede dispatch. Discovery and model instructions confer no new authority. |
| Diagnostics and release supply chain | Provenance, correlation IDs, counters, dependency and configuration identities | Emit bounded, redacted evidence. Keep release approval and build provenance independent of runtime capability grants. |

For the current standalone release, Uvicorn binds on loopback and the outer
ASGI gate checks the actual listener. The public browser edge terminates TLS.
The separate public MCP edge verifies the appropriate client TLS identity,
issues the internal assertion, and forwards only its intended route. The
browser edge strips the assertion and the engine still checks the MCP bearer
and scope. Store and status outbound identity profiles have their own
verification. Read [deployment](../deploy-vps.md), [MCP](../assistant.md),
[process isolation](../process-isolation.md), and the
[standalone security audit](../security-audit.md) alongside this model.

[Baseline receipts](resource-tls-baseline.md) observed the pinned release's
HTTP/1.1 and TLS 1.3 HTTP/1.1 paths, certificate validation, managed cancellation,
scoped MCP, and process cleanup. The managed benchmark used a local legacy
fixture on macOS. Broker enforcement, public-role mTLS, H3, and a named hybrid
group need their own evidence. The dated VPS inventory describes historical
deployment checks. Atrium hybrid TLS evidence applies to Atrium's own hop.
Certificate authentication, transport key establishment, artifact signing,
and encryption of stored data remain separate claims.

## Threat register

Each verification uses owned fixtures and normal clients or a maintained
conformance suite. The qualification record includes the policy and the
observed result for each linked gate. Impacts marked high can compromise
authorization, application isolation, transport security, or availability
across tenants. A case that affects a single authorized operation can still
block its implementation gate.

| ID | Threat and impact | Defensive invariant and evidence | Gates |
|---|---|---|---|
| T01 | Untrusted origin or peer obtains listener authority or reaches a private backend. High. | Authenticated listener or pinned local boundary, canonical authority and scheme, trusted forwarding from the expected peer only. Verify accepted and refused identities and backend reachability on the isolated network. | S01, S02 |
| T02 | A stolen, stale, or overbroad credential authorizes activity outside its current grant. High. | Preserve per-role browser sessions and machine identities, explicit grants, separate bearer and transport credentials, scoped rotation and revocation. Verify a permitted operation and immediate normal policy refusal after revocation, including a request whose body was already in flight. | S02, S03 |
| T03 | A compromised player or app uses another app's session, files, assets, or state. High. | Correlate scope with principal, app, exact origin and live grant. Verify two fixture applications and two principals, with owner, player, sibling-app and revoked access covered. | F01, S02, S04 |
| T04 | Untrusted app code reads the host or sibling material, follows a filesystem link out of scope, or writes outside its approved state. High. | Require the existing enforced broker profile for untrusted managed code. Use read-only source, scope-owned writable storage, and the approved UID/runtime boundary. Verify safe canary access decisions, including the unavailable-broker refusal. | S04 |
| T05 | A managed app reaches unintended network services, or receives another app's secrets. High. | Explicit service/egress grants, fail-closed broker ownership, per-app injection, scoped storage and rotation. Verify only approved synthetic services and scoped secret delivery. | S04, S09 |
| T06 | Model-generated instructions, tool discovery, or an authenticated MCP client exceeds its tool and app permissions. High. | Evaluate grants on the server after validating the request. Verify scoped discover/invoke separation, disallowed operations, revocation before dispatch, and public-role mTLS with the bearer requirement. | F03, S02, S03 |
| T07 | A peer falls back below its configured TLS promise or a hybrid claim exceeds runtime evidence. High. | Require the per-hop TLS profile, verify actual negotiated group and certificate/role separately, and refuse absent required capabilities. Check the maintained provider's configuration and actual interoperability with pinned clients. | S05 |
| T08 | Retry, resumption, network migration or replay triggers extra work or transfers authority. High. | Disable early data for the first qualified profile. Keep identity bound through supported migration. Use per-execution ownership and bounded idempotency where offered. Verify zero unapproved side effects and preserved identity, or an explicit reconnect. | S05, S06, R01 |
| T09 | Protocol translation interprets authority, framing, lengths, duplicate fields or stream termination inconsistently. High. | Use maintained wire stacks, one canonical request boundary, existing request-body/deadline budgets, structured rejection and stream-local termination. Verify supported headers and responses plus standardized malformed-input handling. | F02, S07 |
| T10 | Slow peers or connection/stream pressure consume unbounded buffers, tasks or CPU. High. | Verify provider address validation and anti-amplification. Enforce connection, handshake, stream, identity, app and queue budgets with bounded backpressure and idle timeouts. Keep cancellation available. Verify capacity, predictable rejection, subsequent permitted work, cleanup and sustained plateau. | S08, P04, P05, R02 |
| T11 | A dependency or installed artifact changes behavior outside the approved release and role. High. | Use pinned dependencies, effective provider versions, reviewed release inputs and existing code approval. Audit dependencies and artifact provenance for the changed surface. | S04, S10 |
| T12 | Logs, receipts, crash reports, or debug facilities expose keys, bearer material, personal data or app payload. High. | Inventory data written per hop. Emit schema-bounded correlation IDs and public protocol metadata. Verify redaction with synthetic values and limit metric labels. | S09 |
| T13 | Lost acknowledgement, client retry or process crash duplicates an externally visible execution or corrupts state. High for state-changing operations. | Define supported transitions and ownership per operation. Prove scoped idempotency where advertised. Surface an uncertain outcome and allow explicit recovery when completion cannot be established. | R01, R03 |
| T14 | Cancellation, graceful shutdown, or disable/rollback leaves leases, workers or cached route advertisements active. High where access or isolation persists. | Observe upstream cancellation, reclaim resources, preserve authorized conventional access and state, and verify independent flag disable and rollback. | F04, R02, R03, O01 |

## Qualification policy

The native candidate ships from maintained protocol and TLS dependencies.
A confirmed violation of an invariant is a failed gate. An unresolved high
or critical finding on the changed surface blocks readiness pending explicit
owner review. Any owner disposition records the affected version, evidence,
mitigation and review expiry. A waiver of another finding cannot turn an
observed security invariant violation into a pass.

For the lab's compatibility profile, a documented classical configuration is
permitted where it maintains the existing per-hop policy. The hybrid-required
profile uses the standardized named group `X25519MLKEM768` and refuses clients
that cannot satisfy that requirement. Policy selection is operator-controlled.
The evidence names each TLS endpoint, client and provider version, certificate
and role outcome, ALPN, group and rejection/negotiation outcome. Classical
certificate authentication may remain in both profiles. A hybrid exchange
supplies evidence about key establishment on its measured hop.

Early data stays off in the first qualified release. Enablement, public
listeners, direct QUIC and Atrium adoption require their own scoped work.
[QUIC transport](https://www.rfc-editor.org/rfc/rfc9000.html),
[QUIC TLS](https://www.rfc-editor.org/rfc/rfc9001.html),
[HTTP/3](https://www.rfc-editor.org/rfc/rfc9114.html),
[QPACK](https://www.rfc-editor.org/rfc/rfc9204.html), and
[hybrid TLS agreement](https://www.rfc-editor.org/rfc/rfc10024.html) define
the standards-facing context for these checks.
