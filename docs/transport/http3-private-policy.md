# Private TLS and QUIC policy evidence

On December 30, 2026 the standalone combined lab passed the checks below on
macOS ARM64 at `ec370aa0318530db6ec5993c07a14b3bdb9be121`. Go stays
**off by default**. The conventional Uvicorn path, security policy, application
interfaces and production configuration are unchanged. Release remains blocked.

[Private TLS results](../../benchmarks/results/2026-12-30-http3-private-policy.json)
· [Provider results](../../benchmarks/results/2026-12-30-http3-provider-policy.json)
· [Frozen TLS evidence requirements](acceptance-gates.v1.json)
· [Qualification matrix](qualification-matrix.v1.json)

## TLS and client interoperability

The lab used a clean Go 1.27.2 edge with quic-go v0.67.0, CPython 3.15.2,
Uvicorn 0.54.0 and OpenSSL 4.1.0. nginx 1.31.7 was built against OpenSSL
4.0.3 and ran with 4.1.0. curl 8.23.0 used OpenSSL 4.1.0. All listeners
were on IPv4 loopback. Each generation had synthetic certificates, a
separate test state directory, one engine owner, an edge for browser
traffic and an independent nginx machine gateway for MCP.

| Connection | Verified result over TLS 1.3 |
| --- | --- |
| Browser role to Go | Strict H1.1, H2 and H3 used `X25519MLKEM768`. curl observed RSA-PSS authentication. The Go client independently verified an RSA leaf, selected ALPN `h3` and received HTTP/3 200. X25519 alone worked on compatibility H2 and H3. The strict edge returned a handshake failure on both before private dispatch. |
| Go to Uvicorn | mTLS with ECDSA P-256 signatures on both sides. Both profiles used `X25519MLKEM768` for the measured requests. No ALPN selection. Uvicorn parsed HTTP/1.1. |
| Machine role to nginx | The existing independent public MCP policy accepted TLS 1.3 with X25519, RSA-PSS client and server authentication, and ALPN `http/1.1`. A current machine credential and bearer returned an MCP tools list. The strict browser policy leaves this separate compatibility role in place. |
| nginx to Uvicorn | mTLS with RSA-PSS signatures on both sides. Both profiles used `X25519MLKEM768` for the measured requests. No ALPN selection. Uvicorn parsed HTTP/1.1. |

The hybrid group concerns key establishment. Certificate authentication on
all four paths remains classical. An empty ALPN appears as JSON `null`.
The Go client reports its own H3 negotiation. The curl H3 trace exposed the
HTTP version and key exchange without a separate ALPN field.

The [observer](../../scripts/http3_private_observer.py) exists only in the
temporary verifier child. It pairs a private request entry with its response
status and checks the listener role, peer, authority and actual TLS object.
A missing response invalidates the run. It excludes the edge readiness probe.
No tickets or resumed sessions were seen on either private listener.

Separate socket-pair controls exercised the same two server contexts before
startup using each enrolled client identity. Both selected `http/1.1` when
offered. Both accepted X25519 or hybrid in compatibility mode. Both returned
`NO_SUITABLE_KEY_SHARE` for an X25519-only offer in strict mode while
hybrid still succeeded. These controls are separate from the live private
request measurements in the table.

## Fallback and retirement

The test primed a verified H2 Alt-Svc cache and confirmed H3 on the same
authority. It restarted the isolated lab with new credentials, kept strict
TCP, disabled UDP service and advertisement, and bound a nonresponding UDP
socket to the original address and port. Each curl process used the current
test CA unless explicitly testing the retired root.

| Probe | UDP datagrams seen | Result |
| --- | ---: | --- |
| Unforced client with no cache | 0 | Verified H2 200 |
| Historical `--http2` with cached alternative | 0 | Verified H2 200. Excluded from fallback evidence. |
| `--http3` with no cache | 2 | Verified H2 200 with hybrid front and private hop |
| Cached alternative with protocol choice left to curl | 2 | Verified H2 200 with hybrid front and private hop |
| Fresh or cached X25519-only attempt | 2 each | Inbound TCP handshake failure, no private dispatch. The racing UDP attempt ended with curl exit 28. |
| `--http3-only` | 4 | Timed out without dispatch |

The verifier requires the TLS alert independently of the timeout. It also
requires a direct X25519-only TCP refusal with curl exit 35. Only datagram
counts are saved. The sink exercises unavailable UDP at one authority.
It does not model a carrier network.

With current credentials on the other boundaries, the retired browser root
failed certificate verification (curl 60), the previous machine certificate
received nginx 400, and the retired nginx backhaul identity received 502.
None reached the observed private request handler. The retired bearer and
a separate invalid bearer each reached the authenticated gateway path and
received 401. A current bearer returned 200. These checks cover replacement
between lab generations. Live certificate reload, external revocation services
and production renewal remain unverified.

## QUIC limits, identity and cleanup

* The [loopback client](../../scripts/http3-edge/cmd/policy-client/main.go)
  observed one accepted Retry per connection. The strict hybrid sample had
  2,560 Initial packet bytes before a 132-byte Retry. The peer confirmed Retry
  and advertised a 30-second idle timeout, 16 bidirectional streams, a
  384 KiB connection receive window and a 128 KiB request-stream window.
  The counter retains no packet, token, connection identifier or qlog stream.
* The [scope test](../../scripts/http3-edge/tls_policy_test.go) used a
  synthetic authorizer behind the real edge and verified private mTLS and
  per-request authority, scheme, generation and loopback address. It probed
  and switched the client UDP port, revoked a credential on the same
  connection and reconnected with a shared client session cache. Both
  handshakes completed fresh after one Retry each. Eight requests produced
  three denials, one authorized POST effect and zero session tickets. The
  test supplies no durable execution or general exactly-once guarantee.
* The [idle test](../../scripts/http3-edge/tls_policy_idle_test.go) kept QUIC
  alive with five-second pings. The server closed idle HTTP/3 with
  `H3_NO_ERROR` after 30,001 ms. A fresh request returned 200. Both tests
  drained with zero active connections, exchanges and busy response buffers.
* The [offline provider verifier](../../scripts/verify_http3_provider_policy.py)
  checked the pinned module and ran 22 named checks with 23 subtests.
  Coverage includes token and address validation, Retry, amplification
  accounting, stream credit, flow control, idle and handshake timers,
  disabled resumption, readiness, admission and cleanup. The upstream
  amplification test allows the last packet to cross its scheduling
  threshold. These results do not certify a strict wire-byte ceiling under
  arbitrary traffic. See `internal/ackhandler/sent_packet_handler_test.go`
  in the recorded quic-go module.
* Two further upstream simulated-network runs of
  `Test0RTTRejectedWhenDisabled` offered four early packets for QUIC v1
  and four for v2. The simulated receiver processed zero in each run.
  The live [edge settings](../../scripts/http3-edge/main.go) disable early
  data and [TLS policy](../../scripts/http3-edge/config.go) disables
  session tickets. No early application requests were sent to App Engine.

The historical [handshake cost experiment](../../benchmarks/results/2026-12-24-http3-hybrid-required.json)
has 16 samples per tested protocol, profile and group. Its strict hybrid
client elapsed medians were 4.194 ms for H2 and 87.0815 ms for H3. They
include OpenSSL process startup, verification and teardown. The receipt
includes CPU and RSS observations. This policy verification makes no new
latency claim.

## Reproduce offline

Use a clean standalone checkout, cached dependencies, the versions above
and an OpenSSL-based curl with HTTP/2 and HTTP/3. Put nginx and openssl on
`PATH`. Use separate ignored output paths for each run. Run from the
repository root with a local CPython 3.15 interpreter.

```sh
set -eu
export GOMAXPROCS=1 CGO_ENABLED=0 GOPROXY=off GOTOOLCHAIN=local UV_OFFLINE=1
out="$PWD/.venv/tls315"
export UV_PROJECT_ENVIRONMENT="$out"
nice -n 18 uv sync --offline --frozen --no-install-project --python python3.15
export TMPDIR="$out"
(
  cd scripts/http3-edge
  nice -n 18 go build -mod=readonly -trimpath -p 1 -o "$out/edge" .
  nice -n 18 go build -mod=readonly -trimpath -p 1 -o "$out/policy-client" ./cmd/policy-client
)
nice -n 18 "$out/bin/python" -B scripts/verify_http3_private_policy.py \
  --edge "$out/edge" --h3-client "$out/policy-client" --curl "$(command -v curl)" \
  > "$out/private.json"
nice -n 18 "$out/bin/python" -B scripts/verify_http3_provider_policy.py > "$out/provider.json"
nice -n 18 "$out/bin/python" -B -m pytest -q -p no:cacheprovider \
  tests/test_http3_private_policy.py tests/test_http3_provider_policy.py \
  tests/test_http3_tls_policy_receipt.py tests/test_http3_combined_lab.py \
  tests/test_http3_lab_asgi.py tests/test_http3_lab_supervisor.py
```

The [private verifier](../../scripts/verify_http3_private_policy.py) requires
clean, matching Go build revisions. Use the OpenSSL curl binary explicitly
if the platform curl lacks H3. CPython 3.12.15 refused the live check
before emitting a report. Its 29 offline policy and receipt checks passed.
The full CPython 3.15.2 selection passed 68 checks. The provider's own
certificate fixture uses `runtime.Caller` to locate test data, so run its
tests with their default source paths. Only the two lab executables use
`-trimpath`. The provider verifier selects four unmodified upstream test
files for the simulated 0-RTT case to avoid unrelated HTTP test dependencies.

## Linux and macOS provider comparison

On December 30 the same policy verifier passed on both ARM64 stacks at
`2a3df21319d62e2f8cb7dafeaf0ae667d2c253d8`. Each ran on loopback with
Go 1.27.2, quic-go 0.67.0, CPython 3.15.2, Uvicorn 0.54.0 and curl 8.23.0.

| Environment and receipt | nginx | Runtime OpenSSL | Strict H3 and private mTLS | X25519-only strict front | MCP private HTTP |
| --- | --- | --- | --- | --- | --- |
| [Debian 13 container](../../benchmarks/results/2026-12-30-readiness/linux-policy-2a3df21-1.json) | 1.26.3 | 3.5.10 | Hybrid on both | Zero dispatches | 1.1 |
| [macOS](../../benchmarks/results/2026-12-30-readiness/macos-policy-2a3df21.json) | 1.31.7 | 4.1.0 | Hybrid on both | Zero dispatches | 1.1 |

The [first Linux attempt](../../benchmarks/results/2026-12-30-readiness/linux-policy-b946952-1.json)
stopped before Docker startup because the CLI was missing from the test path.
On the [next attempt](../../benchmarks/results/2026-12-30-readiness/linux-policy-b946952-2.json)
the child returned zero, but the evidence comparison failed. Seven gateway
observations reported HTTP/1.0 on Debian where macOS reported HTTP/1.1.
The [lab template](../../scripts/http3-edge/nginx-mcp-backhaul.conf.example)
now sets `proxy_http_version 1.1` explicitly. The verifier still requires the
same role, TLS, authentication, HTTP, refusal, and cleanup outcomes.

The independent curl client completed strict H3 with verified TLS 1.3 and
`X25519MLKEM768`. A Go client separately observed ALPN `h3`, Retry and
no early data. Both private listeners refused X25519-only socket-pair
controls. The dedicated machine listener still accepts its existing
classical client credential with a valid bearer. Fresh and cached UDP
fallback each observed two datagrams followed by verified hybrid H2.
The TCP control observed zero datagrams. The retired gateway and machine
identities made zero private dispatches. These observations concern key
establishment and role enforcement. All certificate signatures were classical.

The [separate Linux provider run](../../benchmarks/results/2026-12-30-readiness/linux-provider-b946952-1.json)
at `b946952` exercised quic-go independently of nginx. The live scope
test observed eight requests, three refusals, one effect and zero tickets.
Idle close took 30,008 ms and the next request returned 200. Both runs
within that check ended with zero active connections, exchanges and busy
buffers. Early packet counts come from the provider simulator.

To reproduce, use clean standalone worktrees at the receipt revisions on
macOS ARM64 with a local Linux ARM64 Docker engine, the three pinned images
already in the local cache, pinned Go modules, and the offline environment
above. Put the local Docker CLI on PATH. Leave DOCKER_HOST and DOCKER_CONTEXT
unset. Each Linux command stages tracked sources into a new networkless,
unprivileged container without shared directories or published ports.

```sh
# At b946952 for the independent provider run
nice -n 18 .venv/bin/python -B scripts/run_linux_provider.py provider
# At 2a3df21 for the policy run, repeat the macOS commands above here too
nice -n 18 .venv/bin/python -B scripts/run_linux_provider.py policy
# At the reporting revision for offline receipt checks
nice -n 18 .venv/bin/python -B -m pytest -q tests/test_linux_provider_evidence.py
```

The [runner checks](../../benchmarks/results/2026-12-30-readiness/linux-runner-tests-b946952.json)
passed 15 tests. The [policy checks](../../benchmarks/results/2026-12-30-readiness/policy-tests-2a3df21.json)
passed 85 tests. The two-stack comparison completes the lab policy
implementation evidence for `atrium-yzhv0r.12`. Keep Go off. A stock Debian
Python 3.13 cannot enforce the required group and must fail closed. The
Go edge still requires TLS 1.3, so keep the conventional listener for any
client relying on the incumbent TLS 1.2 support.

## Remaining evidence and rollback

Native Linux x86-64 and an independent native Linux ARM64 installation still
need system-level qualification. The container alone covers neither host.
Leave S05 open across platforms. The earlier
[Debian deployment check](http3-deployment-tls.md),
[public-chain browser result](http3-browser-trust.md#5090-public-chain-result),
[managed identity limit](http3-identity-admission.md) and
[managed P04 result](http3-p04-upload.md) keep their original scopes.
This run leaves mobile, cross-network migration, wider sustained-load
qualification and production release open.

The verifier uses no external service or installed certificate. It stops
its lab processes and removes temporary credentials and state on exit.
Diagnostics retain allowlisted public metadata and status counts. The
verifier scans captured output for the test secrets and key material.
The conventional launcher remains the rollback path. No deployment,
default switch or production certificate change is part of this check.
