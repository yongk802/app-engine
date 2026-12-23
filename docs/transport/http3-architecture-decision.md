# Standalone App Engine HTTP/3 architecture decision

**ADR for `atrium-yzhv0r.8` · Accepted for a default-off lab prototype · December 23, 2026**

Select **Go with quic-go in one App Engine-supervised local process** for the
native prototype in `atrium-yzhv0r.11`. Keep the incumbent Uvicorn and its
configured TCP ingress as the operating and rollback path. Caddy scores
highest overall and remains the conventional HTTP/3 reference. The Go
prototype earns a bounded investigation through its observed same-authority
TCP fallback and cancellation behavior, and through the opportunity for App
Engine to own admission, readiness, identity, and drain at its edge. Shipping
it requires evidence that this ownership provides a measurable benefit after
including the authenticated backend hop.

The selection governs standalone App Engine. The ADR describes proposed
configuration and implementation slices. Atrium integration and any live
enablement require their own decisions.

## Corrected performance evidence

The [0.5% retry][retry] used the same pinned application, 50 ms RTT,
two seeds, 512 successful short requests per arm per seed, and the
upgraded nghttp3 1.15.0 client for every H3 arm. SSE, upload and short
requests still shared one warmed QUIC connection for each session.
The secured nginx H1/Uvicorn control could use up to four TCP connections
per session. Both seeds reproduced the improvement in Caddy as well as
Go and Rust. The trace placed the long delay before the request reached
the Go bridge. Corrected client scheduling reduced that delay across the
three server stacks. [Upstream scheduler change][incremental]

| Frontend | P95 at seed 20261222 | P95 at seed 20261223 | Median paired P95 ratio vs Caddy H3 | Median paired P95 ratio vs nginx H1 |
|---|---:|---:|---:|---:|
| nginx H1 → Uvicorn | 227.44 ms | 340.98 ms | — | 1.000 |
| A. Caddy H3 → Uvicorn | 84.58 ms | 119.25 ms | 1.000 | 0.361 |
| C. Rust H3 → Uvicorn | 93.60 ms | 75.22 ms | 0.869 | 0.316 |
| D. Go H3 → Uvicorn | 94.67 ms | 104.32 ms | 0.997 | 0.361 |

Ratios use unrounded per-seed P95 values before taking the median. Go's
Caddy ratios were 1.119 and 0.875. Rust's were 1.107 and 0.631. Go
was approximately at corrected Caddy parity. Rust is promising on
the descriptive point estimate, with Caddy ahead in the first seed.
nginx H1 is the secured TCP reference for this descriptive table. The
formal run must predeclare the equivalent incumbent after a capability
and ALPN preflight, including verified H2 where the matched nginx build
and topology support it. Python had no matched impaired arm. Its clean
candidate ran on actual loopback after App Engine's listener guard
refused the private-interface experiment.

Observed server CPU per complete block (Uvicorn, managed app and active
edge, excluding the load client) was 4.58 and 4.57 seconds for Caddy,
3.95 and 5.16 for Go, 3.77 and 3.61 for Rust, and 2.79 and 3.67 for nginx
H1. The native candidates' lab backhauls used plaintext private
HTTP/1.1. Both the authenticated hop and the sustained resource profile
need fresh measurements. The [score record][scores] pins the source
revision, per-seed values and the eight receipt hashes.

**P02 remains BLOCKED for qualification.** These are two descriptive
blocks at the requested 0.5% loss. The [frozen release gate][gates] uses
1% loss, the first 20 complete valid paired blocks within the declared
attempt limit, and confidence bounds. It requires a median candidate/H3
proxy ratio at most 0.90, an upper bound below 1.00 versus both that
proxy and the equivalent secured incumbent, and the separate functional
and resource gates. The full comparison must give Caddy and the candidate
the same corrected client. The paired ratios here do not confer a release
pass.

## Weighted alternatives

Ratings are comparative fit for this decision. A score of 1 means a
substantial blocker or poor observed fit, 2 substantial extra work or
an observed limitation, 3 feasible with material gaps or mixed evidence,
4 strong comparative evidence or credible operational fit with bounded
gaps, and 5 the strongest and lowest-structural-risk option for the
criterion. Weights are the frozen weights. Total is
`sum(weight_percent × rating) / 100` on the 1–5 scale.

| Criterion | Weight | A. Caddy proxy | B. Python in-process | C. Rust local process | D. Go local process |
|---|---:|---:|---:|---:|---:|
| Security and cryptography | 25% | 4 | 3 | 3 | 3 |
| Reliability | 20% | 4 | 2 | 2 | 3 |
| Performance | 15% | 3 | 1 | 4 | 3 |
| Compatibility | 10% | 5 | 2 | 2 | 4 |
| Maintainability | 10% | 5 | 3 | 2 | 4 |
| Future Atrium portability | 10% | 2 | 3 | 3 | 4 |
| Deployment complexity | 5% | 4 | 3 | 2 | 3 |
| Implementation cost | 5% | 5 | 2 | 2 | 3 |
| **Weighted score** | **100%** | **3.90** | **2.35** | **2.65** | **3.30** |

- **A. Caddy 2.11.9.** Its maintained TLS edge and established
  operational tooling support the security, reliability, maintainability,
  and deployment scores. Verified H2 fallback on the same authority
  and the ordinary proxy topology make it the strongest conventional
  fit. Corrected H3 latency establishes the comparison point. Caddy
  can be reused as configuration, while App Engine would still need
  an owned transport interface and lifecycle integration for Atrium
  portability. Existing off-the-shelf routing and certificate
  automation keep implementation cost low. Release trust topology still needs verification. [Caddy versions][caddy-version] ·
  [Caddy TLS operations][caddy-https]
- **B. Hypercorn 0.18.0 and aioquic 1.10.0.** Python offers a direct ASGI
  seam and familiar packaging. It shares host and edge failures in one
  process and the tested private-interface setup hit the actual
  listener guard. One of 2,160 clean static requests timed out, and
  the separate loopback managed run measured about 83 ms median
  cancellation and about 165 ms median upload completion. Separate
  TCP and QUIC TLS implementations and the work to reconcile the
  listener gate lower security, compatibility and cost scores.
  Its portability potential depends on preserving that guard and
  meeting the resource envelope. [Provider configuration][hypercorn]
- **C. Quinn 0.11.12, h3 0.0.9, h3-quinn 0.0.12 and rustls 0.23.49
  with AWS-LC.** Lab handshake and payload checks establish feasibility.
  The corrected latency point and observed CPU justify the higher
  performance score. The tested binary refused same-port TCP;
  fallback requires another lane. The clean median cancellation was
  about 27 ms and relied on a subsequent response write. Write-idle
  cancellation remains unmeasured. The stock-client cleanup 502 is
  retained. A separate TCP edge, bridge and provider build matrix
  add reliability, deployment, and maintenance work. A later
  product-owned adapter could be portable if those gaps are resolved.
  [Versioned Rust bridge library][rust-h3]
- **D. quic-go 0.67.0 with the evaluated Go 1.27.2 toolchain.** Its lab
  TLS and hybrid group negotiation are useful provider evidence.
  Its reuse of the Go HTTP stack, single supervised executable, and
  same-port direct H1/H2 probes plus verified H2 fallback with UDP blocked
  give it the strongest compatibility, maintenance, and ownership fit
  among native candidates. Corrected median clean upstream cancellation
  was 1.76 ms, and the previous cleanup deadline miss remains in the
  record with a successful replay. Corrected P95 is near Caddy parity.
  The authenticated bridge, certificate lifecycle, platform checks
  and integration tests remain required. This work limits the
  security, deployment and implementation-cost scores. The proposed
  ASGI handoff and policy-controlled lifecycle are the portability
  benefit to prove. [Pinned quic-go HTTP/3 server][quic-go]

Caddy is the operational comparison leader. Keep Caddy in the matrix as
the candidate against which Go must earn native integration. Defer Rust
until conventional fallback and write-idle cancellation have a credible
integrated path. Defer Python until the listener constraint and measured
resource and latency gaps are resolved. Reopen this decision if the
qualified Go topology cannot preserve policy, pass the release gates, or
demonstrate value over the corrected control.

## Target architecture for the lab

```text
Client
  -> Go edge (same lab authority and port for TCP H1/H2 and UDP H3)
  -> private, mutually authenticated TLS 1.3 HTTP/1.1 loopback channel
  -> Uvicorn -> verified ASGI context adapter -> existing FastAPI policy/app
          App Engine supervisor owns the edge and backend generation

Separately managed conventional profile
  -> existing TCP ingress -> existing Uvicorn and FastAPI path
```

The standalone installed command and source launcher share one supervisor.
It owns the edge executable, resolved configuration, policy, certificates,
bounded readiness, supervision, metrics registration and shutdown. The
Go executable contains the reusable protocol and streaming bridge. Python
retains a single application lifespan and remains responsible for routing,
authorization, session grants, persistence, broker and managed execution.
The native and normal launch profiles can use the same state directory
across restart. Only one App Engine instance owns that state during a run.

The Go child binds a configured private lab authority for TCP and UDP.
The current conventional configuration remains available as a separate
rollback launch profile, avoiding two processes competing for an
authority. The public MCP mTLS perimeter remains a separate role and route.
The browser edge strips client-supplied MCP assertions and has no
authority to mint public MCP role assertions. Existing engine-side
role, bearer and tool-grant checks remain authoritative.

### Private data and control channels

Use a dedicated **TLS 1.3 mutual-TLS HTTP/1.1 listener on a real ephemeral
`127.0.0.1` socket** on the Python side. A real loopback listener satisfies
the existing [listener guard][listener]. Allocate protected credential
material at startup for an engine-server identity and the enrolled
edge-client identity. Bound both to the same launch generation. Verify
both peers and their roles with dedicated, per-launch trust anchors
or equivalent explicitly pinned certificates. Use separate keys
and role-specific EKUs. General system roots and app grants are
outside this trust relationship. See [pinned Uvicorn TLS configuration][uvicorn]
and the [Go TLS configuration API][go-tls].

The supervisor provides scoped configuration and credentials through a
private inherited control channel, with bounded frame lengths, version,
launch identity and a readiness handshake. Reserve that channel for
control, and keep redacted logs separate. Keep keys out of arguments,
environment variables, durable app state, and logs. Deny access to the
control channel and credential material from managed apps under the
existing broker posture. Explicit legacy same-user operation remains a
trusted-app lab profile. The Python TLS listener enforces client
verification before dispatch. The Go client verifies its exact backend
identity and connects only to its assigned endpoint. On failure or
restart, retire the generation and reject its credentials. Publish
network readiness only after TLS and control enrollment succeed.

This topology avoids platform-specific Unix peer credential assumptions
and keeps the real listener identity visible to ASGI. POSIX Unix sockets
remain a possible follow-on if the verified listener contract and platform
coverage can be preserved. The extra TLS hop is new to the design and its
performance and policy must be measured.

### Request ownership, limits, and TLS profiles

On the authenticated bridge, disable generic Uvicorn proxy-header
interpretation. Strip caller-provided forwarding, transport and
internal role assertions at the Go ingress. Reconstruct only the
authorized authority, scheme and other permitted request context from
the verified edge envelope. Preserve the actual backend listener in
`scope.server`. The backend's verified adapter is the single writer
of the [versioned ASGI transport context][asgi]. Preserve optional fields
as absent when their provenance is unavailable. A certificate authenticating
the Go process does not authenticate the browser. Scope a verified peer
principal to the outer authentication that actually supplied it.
Ordinary browser and app traffic still passes through existing FastAPI host
gates and app authorization. Route bodies, response streaming, repeated
headers, cancellation and relevant TCP upgrade behavior need conformance
checks across the translation.

Reuse a bounded HTTP/1.1 pool on the local channel, with incremental
reads/writes and backpressure through ASGI. Seed the lab with the tested
Go caps of 128 admitted exchanges, at most 128 total backend connections
including at most 32 idle connections, at most 64 KiB of frontend request
headers, and a 30 s idle timeout. These are prototype settings. Bound
aggregate and per-stream memory, connection and handshake admission, and
per-identity and app use before testing saturation. Keep existing
request body limits and trusted deadline ownership. Pass a bounded remaining deadline after deducting a transit allowance.
The received budget never extends the sender's deadline. Avoid whole-body buffering
or new blanket response timeouts on supported streams. Reject over-capacity
work predictably and keep control and cancellation live. Provider source
validation and anti-amplification behaviour need verified tests under
the selected policy.

Cancel only the corresponding HTTP exchange on a QUIC stream reset.
Verify H3 reset, H1 bridge cancellation, ASGI disconnect, and upstream
application cleanup as a causal chain while a sibling stream continues.
Keep app leases and execution identifiers under Python's separate
lifecycle. Stream reset does not imply that an external side effect has
been reversed. Preserve explicit backend idempotency semantics. Incoming
keys must not by themselves classify requests as replay-safe for the Go
HTTP transport. Define what can be retried before dispatch and surface
ambiguous outcomes without replay. Verify synthetic side-effect counts
against the actual Go retry and pool behavior. [Go HTTP transport][go-http]

Pin the provider and configure TLS 1.3 and explicit `Allow0RTT: false`
for the QUIC listener. Turn off TLS tickets/resumption in the first
profile, including on the paired TCP and private endpoints. Validate
the classical and required-hybrid policies independently for QUIC,
paired TCP fallback, and the private backend. A client falling back
from UDP still needs to satisfy the configured TLS profile. The lab
established certificate-verified H3 with a client offering only
`X25519MLKEM768` for key establishment and classical ECDSA
authentication. A supported hybrid-required profile needs per-hop
verification, refusal when the required group is unavailable, safe
negotiation observations, and a rotation rehearsal. Hold the existing
path when required parity remains unresolved. [Pinned H3 listener][quic-go] ·
[Go TLS profile API][go-tls] · [Canary handshake evidence][candidates]

### Flags and rollback

These are planned startup controls for the experiment.

| Setting | Default | Behavior |
|---|---|---|
| `APP_ENGINE_TRANSPORT_PROFILE` | `conventional` | `go-lab` selects the fronted lab startup. The supervisor starts the authenticated backend and TCP edge. The conventional profile is the rollback configuration. |
| `APP_ENGINE_NATIVE_HTTP3` | `0` | `1` enables the UDP H3 listener in the `go-lab` profile. TCP and the authenticated backend operate in that profile with either setting. |
| `APP_ENGINE_HTTP3_ADVERTISE` | `0` | `1` permits the owner-controlled edge to advertise H3 once listener and backend readiness pass. Reject an advertisement request with H3 disabled, and suppress advertisement until UDP is ready. |
| `APP_ENGINE_ASGI_ADAPTER` | `0` | Existing setting for the conventional startup path. The fronted profile uses its authenticated context writer as the single producer. |

Check the incumbent conventional profile and both Go-fronted P01
states through the same authenticated backhaul: UDP disabled with TCP
active, and UDP enabled with a TCP-forced client. Reject native flags
on the conventional profile. With UDP blocked, verify same-authority
fallback through the Go TCP listener and the explicit outcome for an
H3-only client. Exercise fresh and cached clients. Treat edge loss and
UDP failure as distinct cases. On edge or private channel loss, stop admission,
retire its identity, and cancel or drain its owned exchanges before
reaping the child. Conventional recovery uses an explicit profile
switch under the configured policy. No ambiguous effects should be
replayed during recovery.

For rollback, halt new H3 advertisements and clear stale alternatives
on the controlled lab origin where appropriate. Use a lab advertisement
lifetime of at most 60 seconds. Drain with the provider-supported
shutdown signal and a deadline, then restore the configured TCP profile
and confirm healthy requests, state and grants within 120 seconds.
The frozen finite-stream drain check must finish within 5 seconds.
Test readiness failure, UDP unavailable, cached advertisement,
owned-child crash and stable rollback state. [Alt-Svc clearing][altsvc] ·
[quic-go shutdown][quic-docs] · [O01 and R03 gates][gates]

## Implementation and decision checkpoints

| Bead | Acceptance of the selected direction |
|---|---|
| `atrium-yzhv0r.11` | Start with an isolated mTLS backhaul and supervisor-owned child with verified readiness. Add Go H3 and same-authority TCP, explicit independent flags, current ASGI app, stream/cancel behavior and rollback rehearsal. Use pinned library APIs for QUIC, TLS and HTTP/3. |
| `atrium-yzhv0r.12` | Establish identity and policy parity on each hop, including classical and hybrid profile enforcement, source validation, resource limits, credential rotation, public MCP boundary, and safe audit evidence. Keep the route disabled if any required parity remains unresolved. |
| `atrium-yzhv0r.19`, `atrium-yzhv0r.20`, `atrium-yzhv0r.26` | Verify compatibility, recovery, performance and target support using the actual authenticated topology and the corrected client on both H3 arms. Exercise supported current clients and preserve ordinary HTTP/1.1, advertised HTTP/2, and standard MCP. Full P02, CPU, memory and rollback evidence governs release readiness. |
| `atrium-yzhv0r.29` | Demonstrate independent reuse of the versioned seam while retaining FastAPI. Future Atrium integration depends on this evidence and separate authorization. |

The architecture discussion records the proposed native dependencies.
Repository [contribution guidance][contributing] and the [release input
review][release-inputs] apply before adding them to a supported install.
Review the toolchain, quic-go and transitive versions, advisories, licenses,
origins and checksums, per-target binary provenance and signing, and any
changed Python declarations and reviewed lock/hash-bearing exports.
Check existing Python, browser and kernel-boundary lanes, with reproducible
artifact and installation evidence. Keep the standard Python installation
capable of conventional operation.

The next choice is whether the lab prototype can become a release
candidate. An inability to preserve policy, meet the corrected proxy
comparison, or recover within the frozen bounds keeps the existing TCP
profile in service and prompts review of the ADR.

[retry]: http3-mixed-upload-retry.md
[candidates]: http3-candidate-trials.md
[gates]: acceptance-gates.md
[scores]: http3-architecture-decision.v1.json
[asgi]: asgi-boundary.md
[listener]: ../../app_engine/listener_gate.py
[contributing]: ../../CONTRIBUTING.md
[release-inputs]: ../release-inputs.md#release-dependency-inputs
[incremental]: https://github.com/ngtcp2/nghttp3/pull/449
[caddy-version]: https://github.com/caddyserver/caddy/blob/v2.11.9/go.mod
[caddy-https]: https://caddyserver.com/docs/automatic-https
[hypercorn]: https://hypercorn.readthedocs.io/en/latest/how_to_guides/configuring.html
[rust-h3]: https://docs.rs/h3-quinn/0.0.12/h3_quinn/
[quic-go]: https://github.com/quic-go/quic-go/blob/v0.67.0/http3/server.go
[quic-docs]: https://quic-go.net/docs/http3/server/#graceful-shutdown
[uvicorn]: https://github.com/Kludex/uvicorn/blob/0.54.0/uvicorn/config.py
[go-tls]: https://pkg.go.dev/crypto/tls@go1.27.2#Config
[go-http]: https://pkg.go.dev/net/http@go1.27.2#Transport
[altsvc]: https://www.rfc-editor.org/rfc/rfc7838.html#section-3
