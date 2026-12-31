# Standalone App Engine transport operator guide

**Keep conventional Uvicorn for normal use.** The Go edge is a private
loopback experiment. The wheel, the separately compiled edge and a
matching configuration are the unit to rehearse. Nothing in this guide
authorizes a public bind, a production change, or an Atrium deployment.

## Choose the path

| Need | Path | Limits |
| --- | --- | --- |
| Existing apps and ordinary HTTP clients | Use the [normal launcher](../../README.md#run). Leave transport controls unset. | Keep the site's existing approved TLS and access policy. The original app gateway also refused generic WebSocket upgrades. |
| Inspect the ASGI boundary with Uvicorn | Set `APP_ENGINE_ASGI_ADAPTER=1` in a private conventional run. | Unset to return to the direct FastAPI callable. Keep any required identity check enforced. |
| Compare HTTPS over H1, H2 and H3 | Use the [staged rehearsal](http3-packaged-lab.md#reproduce-on-apple-silicon). | Requires a separate Go process. IPv4 loopback only. The edge refuses HTTP upgrades, including WebSockets. |
| Machine MCP in public-origin mode | Keep the separate certificate-authenticated [nginx gateway](http3-go-lab.md#combined-lab-with-a-dedicated-mcp-gateway) and a scoped bearer. | The two private listeners share one FastAPI state owner. Never aim the browser edge at the machine listener. |
| Run code from someone else | Review [application permissions](application-permissions.md) before any activation. | The legacy fixture runs trusted code. v3 managed execution requires Linux enforce mode, broker support and the exact grant. A manifest alone grants nothing. |

The staged checks exercised finite JSON workflows in three
[registered MCP versions](standard-mcp.md). March 2025 batches with
requests use finite SSE. Later versions reject arrays. Scope discovery
and invocation separately. Session recovery, generic streaming MCP
and a direct QUIC protocol are outside that compatibility claim.

## Select and verify artifacts

The [reference package](../../benchmarks/results/2026-12-30-readiness/package-e9502dd.json)
is bound to `e9502dd0d6167bb3336f3373a328b7415c17e69c`. It is an
evidence baseline. It has a [known startup scope disclosure](diagnostic-redaction.md#gateway-failure-and-correction).
Use only synthetic data when reproducing it. The
[corrected package](../../benchmarks/results/2026-12-30-readiness/package-24c4f0b.json)
has a different wheel and different edge digests. Keep test results,
binaries and rollback records with their own source revision.

The [launcher revision](http3-launcher.md) at
`643ceed115afacfc06f439b9bdfb86cd14c851b2` also fixes a
pre-existing sign-out failure. For a matching browser experiment
use its [own package](../../benchmarks/results/2026-12-30-readiness/package-643ceed.json).
The [same-build rehearsal](http3-packaged-lab.md#launcher-and-startup-corrections)
covers the legacy app and two six-mode switch sequences. The installed
console failed one shutdown check. All three diagnostic repeats passed.
Treat that failure as unresolved. Preserve the original result separately.
No evidence transfers to the earlier package at `e9502dd`.
On either earlier build, a null Origin can leave the user signed in.
Treat a retained session as active. Keep the server's origin check
intact, end the disposable test session and verify an unauthorized
catalog request before treating sign-out as complete.

1. Follow the [offline build recipe](http3-packaged-lab.md#reproduce-on-apple-silicon)
   with a clean checkout, empty private scratch space, disposable app and
   state directories, and a non-root account. Keep keys, installer state
   and raw logs out of the checkout. The examples need the cached locked
   dependencies and the private Go 1.27.5 SDK. The QUIC library remains
   quic-go v0.67.0.
2. Compare the package digest with the independent preflight record.
   Confirm the source, wheel and target-specific edge hashes, client
   binaries, Python environment and linked TLS providers. Check the
   [version review scope](http3-packaged-lab.md#version-screening-at-e9502dd).
   A rebuilt or re-signed binary needs its own verification.
3. Use the installed console and module launch checks in that recipe.
   Verify the launcher, application identity and exact 1 MiB fixture
   contents. Exercise the [legacy fixture](../../benchmarks/results/2026-12-30-readiness/legacy-e9502dd.json)
   and the relevant owner, player, approval and MCP paths before testing
   a mode transition.
4. Keep one supervisor and one state directory per trial. Keep the issuer,
   names and trust policy fixed across the comparison. Refuse clients
   that cannot meet a required policy. Do not turn off verification to
   make a test client work.

## Rehearse the switch

Set the [lab inputs](http3-go-lab.md#controls) only for the test process.
Use `APP_ENGINE_HOST=127.0.0.1`, a private unprivileged port, the exact
edge path, a private certificate key and the corresponding certificate
chain. The Go profile owns its authenticated ASGI adapter. Leave
`APP_ENGINE_ASGI_ADAPTER` unset or zero and do not trust proxy headers.
Keep credentials out of command arguments and diagnostic output.

The [six-mode rehearsal](../../benchmarks/results/2026-12-30-readiness/switch-e9502dd.json)
uses independent launches. A flag change requires a controlled transition.
The flags below have the prefix `APP_ENGINE_`.

| Phase | TRANSPORT_PROFILE | NATIVE_HTTP3 | HTTP3_ADVERTISE | Required observation |
| --- | --- | ---: | ---: | --- |
| Default | conventional | 0 | 0 | Existing clients work with no Go child or advertised H3. |
| Occupied UDP | go-lab | 1 | 0 | The test owns the conflict. Launch fails cleanly and releases its own resources. |
| TCP only | go-lab | 0 | 0 | Verified HTTPS works. The H3-only client cannot negotiate H3. |
| Hidden H3 | go-lab | 1 | 0 | Verify H3 independently with no advertisement. |
| Advertised H3 | go-lab | 1 | 1 | Verify the response protocol, edge ALPN, expected group and Alt-Svc. Prime a test client. |
| Rollback | conventional | 0 | 0 | Clear advertisement on the same verified HTTPS authority. Check old and fresh clients. |

Use `APP_ENGINE_HTTP3_TLS_PROFILE=hybrid-required` for the strict lab.
The measured strict path used CPython 3.15.2, OpenSSL 4.1 and Uvicorn
0.54.0. On a capable client require TLS 1.3 and X25519MLKEM768 on the
client-to-Go connection and Go-to-Uvicorn mTLS. Private HTTP/1.1 can
have no negotiated ALPN. An H3 result requires the client's actual
protocol and matching edge observation. A UDP socket alone cannot
establish it. TCP fallback must preserve the required TLS policy.

The [dedicated machine role](http3-private-policy.md#tls-and-client-interoperability)
used classical X25519 at nginx and a hybrid private hop in strict mode.
Certificate signatures remain classical. No full post-quantum authentication
claim follows. Keep early data disabled. Check a permitted request and
a normal refusal through each applicable listener, including a
classical-only client refused by a strict endpoint.

## Stop and restore

Hold the trial on an unexpected authorization, negotiation, accounting,
delivery or cleanup result. Preserve sanitized failures with their input
hashes. Treat incomplete status reports as missing evidence.

1. Start the rollback clock. Prepare the saved conventional HTTPS
   configuration to withdraw H3 and send `Alt-Svc: clear` at the same
   origin when TCP ingress resumes. The lab advertises for at most
   60 seconds. Changing an environment variable in another shell has
   no effect on a running supervisor.
2. Stop new admissions. Request orderly supervisor shutdown with the
   backend still available. Verify [finite stream drain](active-drain.md)
   in order, then engine, edge and child exit. The fixture requires all
   events and process exits in five seconds and reclamation in ten.
3. Confirm the TCP listeners are released, UDP can be rebound, and owned
   queues, process groups, launch records and active exchanges are empty.
   Use [bounded counters and independent probes](observability.md#read-the-records).
   A stopped line cannot establish that every resource was released.
4. Restore the original conventional ingress and launcher against the
   same app and state paths. Clear the Go profile, UDP, advertisement,
   edge, strict lab and private MCP variables. Restore the original MCP
   upstream, role checks and trust policy. Keep the conventional HTTPS
   authority available to cached clients and send `Alt-Svc: clear`.
5. Require a fresh authorized response and verify a primed client's TCP
   fallback, an old save, current permissions, grant revocation and app
   launches. Confirm the primed client stops trying UDP after it receives
   the clearing response. Reapprove process-local launches when required.
   The frozen rollback budget is 120 seconds from trigger to restored
   authorization. Treat a missing effect acknowledgement according to
   the [prepared-write rules](execution-recovery.md). Never replay an
   arbitrary side effect just because a connection ended.

## Troubleshooting before another run

Record the package digest, client version, role, listener profile and
individual outcomes. Keep all attempts separate. The [signal
guide](observability.md#read-the-records) covers process events, queue
counters and ambiguous writes. Use the following checks in the disposable
lab before interpreting performance.

| Symptom | Check | Safe response |
| --- | --- | --- |
| The compiler or embedded version differs | Compare `go env GOVERSION` in the module with `go version -m "$edge"`, the [SDK selection](http3-go-lab.md#controls) and the release proof. | Use the verified SDK in the lab shell. Rebuild all participating binaries together. Keep the previous measurements on their original toolchain. |
| HTTPS works but a browser stays on H2 | Verify certificate name, full chain, client trust, advertisement lifetime and TCP and UDP on the same authority. Check the actual browser response and a separate H3-only request. | Record H2 as the fallback. Check [browser trust](http3-browser-trust.md) and the [public chain](http3-packaged-lab.md#public-chain-browser-checks). Never disable verification or infer H3 from a UDP bind. |
| Strict mode refuses to bind or negotiate | Compare the provider's group API, offered groups, certificate policy and [private-hop evidence](http3-private-policy.md) for each role. | Keep strict mode closed. Restore the authorized conventional profile without weakening its policy. |
| Browser succeeds but machine MCP fails | Check the dedicated gateway, client certificate, scope, protocol version and application and tool grants. Reconcile the two private listeners with one state owner. | Reproduce one authorized and one refused action from [standard MCP](standard-mcp.md). Never route around the gateway. |
| The wheel exits but shutdown verification fails | Retain the failed receipt. Check `shutdown_check`, the reported exit time, ports and process group. Older receipts may lack the check identifier. | Keep activation on hold. Use the [bounded diagnostic procedure](../superpowers/specs/2026-12-31-http3-installed-check.md) on the matching package. A missing record is not proof of a leak or a clean drain. |
| A scheduled request has no HTTP status | Separate a late wake or busy client worker from a dispatched request. Compare the [client timeline](http3-dispatch.md) with the host, engine and admission counters. | Retain missed offers in the workload count. Avoid increasing worker limits or replaying side effects to fill the gap. |
| The warm-up fails before measurement | Check the worker statuses, handshake counts, start signal and CPU bracket. See the [nginx 502s](http3-reference-series.md#coverage-and-the-failed-control). | Keep failed warm-ups and unissued requests in separate counts. Preserve the failed comparison and withhold its interval. |
| Queue samples disagree or uploads slow down | Check clock alignment, socket coverage and stable revision brackets against the [independent probes](http3-periodic-proof.md). Inspect latency and delivery by protocol. | Keep the original reader as a control. An unobserved interval cannot prove a zero queue. Hold the run if any bound is unverified. |

## Where the evidence applies

| Target | What has been exercised | Remaining qualification |
| --- | --- | --- |
| macOS ARM64 | [Installed wheel and switch](http3-packaged-lab.md), [finite MCP and recovery](http3-staged-assurance.md), hybrid policy, five Python environments and [local Chromium](http3-launcher.md#isolate-browser-behavior-from-transport-choice) | Native release qualification is blocked. Repeat the complete matrix on one corrected artifact. |
| Linux ARM64 | [Networkless guest](http3-packaged-lab.md#isolated-linux-arm64-guest), [broker permissions](application-permissions.md#staged-transport-revision) and a [container install](http3-packaged-lab.md#linux-arm64-wheel) | Native host, supported deployment image, client and end-to-end isolation combinations |
| Linux x86-64 | [Emulated provider and wheel server](http3-packaged-lab.md#linux-x86-64-under-emulation) with an ARM64 client | Native execution, performance, client and broker evidence |
| macOS Intel, Windows and WSL | Conventional compatibility remains required. The Windows amd64 edge cross-compiles. | No supported native Go lab claim on these targets. Existing conventional CI and desktop behavior still need verification. |
| Desktop browsers | [Public chain](http3-packaged-lab.md#public-chain-browser-checks) on Debian ARM64 with default Chromium and Firefox ESR. [Corrected Chromium launcher](http3-launcher.md) exercised both H3 catalogs and authenticated TCP fallback. | The public certificate covers only the launcher. App subdomains, cross-platform Firefox interactions and routed UDP outages remain unqualified. |
| Android and iOS | No measured device improvement | Require Android Chrome and iOS Safari on their respective devices before making a mobile claim. |

## Repeat an evaluation

Start with the [frozen matrix](qualification-plan.md). Keep the
[incumbent](managed-http1-baseline.md), [Caddy proxy](http3-proxy-control.md)
and native profile separate. Reproduce the [reference comparison](http3-reference-series.md),
[mixed diagnostic](http3-mixed-reference.md),
[pressure replay](http3-p04-upload.md) and [short admission diagnostic](http3-short-admission.md)
on their own pinned sources. Keep a count of scheduled, attempted and
delivered work. Preserve missed offers and unavailable percentiles. The
authorized 0.5% per-direction loss is a diagnostic treatment. It cannot
satisfy an unchanged 1% requirement.

Keep the [private read study](http3-private-read-study.md) separate from
packaging. Its `appengine_readreuse` build tag did not meet the
short-request latency bound. Omit it from normal builds. For a delay
during upload, check [per-session delivery](http3-delivery-profile.md)
from scheduled offer through first app marker and completion. The
short-admission pilot improved delivery in one arm. Sustained capacity
and full queue accounting remain open. Do not start another load run as
part of an install or rollback rehearsal.

For a component-level trial without the edge, run the
[independent FastAPI consumer](independent-consumer.md#reproduction).
It tests the versioned ASGI context in isolation. A later application
integration, including any work on Atrium, requires separate approval
and its own compatibility, authorization, load and rollback tests.
