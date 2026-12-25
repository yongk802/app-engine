# Go HTTP/3 TLS and post-quantum verification

**December 24, 2026 · `atrium-yzhv0r.12` · Initial compatibility audit**

The [hybrid-required follow-up](#hybrid-required-lab-profile) covers the
enforced lab profile. The audit below records the earlier compatibility run.

The Go lab remains opt-in. In the pinned Linux ARM64 lab, HTTP/1.1, HTTP/2,
HTTP/3, and the actual Go-to-Uvicorn connection all negotiated
`X25519MLKEM768` with their default capable peers. All three Go protocols
also negotiated `X25519` with classical-only clients. The lab delegates group
selection to the provider. A route promising mandatory hybrid key establishment
still needs a supported per-hop policy that refuses a classical-only peer.

## Existing guarantees

- The standalone launcher serves loopback HTTP by default. In the documented
  public deployment, nginx and its Certbot configuration control browser TLS
  and certificate lifecycle. The pinned nginx TLS 1.3 control below is a
  local fixture. The dated audit's hybrid observation was for Atrium's
  listener. Effective live App Engine TLS settings were outside this run.
  [Deployment](../deploy-vps.md) · [Historical audit](../security-audit.md)
- Public MCP uses a separate nginx listener that verifies the client
  certificate and role, followed by App Engine's bearer checks. The browser
  listener strips the internal assertion. The Go lab refuses to start with
  public or proxy ingress configured. Its private mTLS authenticates the Go
  child and Uvicorn to one another. Store and status outbound mTLS stays in
  Python, with profiles scoped to exact HTTPS origins.
  [MCP gateway](../assistant.md) · [Outbound TLS](../../app_engine/outbound_tls.py)
- The audited package trust code uses Ed25519. Ed25519 plus ML-DSA-65/87
  publisher/builder support exists on `pq-publisher-signatures` at `ae48281`,
  outside the audited lab and standalone baseline revisions. Package
  signatures, TLS certificate authentication, and hybrid key establishment
  are separate guarantees. [Package trust code](../../app_engine/publisher_trust.py) ·
  [ML-DSA branch](https://github.com/yongk802/app-engine/commit/ae48281415a5911307bed4f268bf4e0b51c60914) ·
  [NIST ML-DSA](https://csrc.nist.gov/pubs/fips/204/final)

## Observed in the isolated lab

| Connection | Verified protocol | Default capable peer | X25519-only client | Certificate authentication |
|---|---|---|---|---|
| nginx TLS control | TLS 1.3, HTTPS H1 fixture | X25519MLKEM768 | Accepted, X25519 | ECDSA P-256 server |
| Go TCP edge | TLS 1.3, H1 and H2 verified separately | X25519MLKEM768 on both | Accepted, X25519 on both | ECDSA P-256 server |
| Go QUIC edge | QUIC v1 with TLS 1.3, H3 | X25519MLKEM768 | Accepted, X25519 | ECDSA P-256 server |
| Go edge to private Uvicorn | TLS 1.3, HTTP/1.1 data path | X25519MLKEM768 | Unmeasured on this hop | ECDSA P-256 client and server, separate per-launch trust anchors |

OpenSSL verified the certificate chain and loopback IP. For QUIC, the
recorder used the selected ServerHello group number from OpenSSL's diagnostic
output. Independent curl requests verified the three application protocols.
TShark observed the actual private ServerHello while a successful H3 request
routed through Uvicorn. The observer was limited to the lab's private
TCP port, and the receipt retained three public TLS fields. Backhaul ALPN
was outside that observation. Front Go handshakes selected
`TLS_AES_128_GCM_SHA256`. The backhaul and nginx control selected
`TLS_AES_256_GCM_SHA384`. [RFC 9001](https://www.rfc-editor.org/rfc/rfc9001.html) ·
[RFC 10024](https://www.rfc-editor.org/rfc/rfc10024.html) ·
[IANA TLS parameters](https://www.iana.org/assignments/tls-parameters)

The Go TCP edge and the nginx TLS 1.3 control refused a TLS 1.2-only client.
The client rejected an unrelated trust anchor on all three Go protocols.
The actual backhaul refused a client without an enrolled certificate.
Focused supervisor tests also rejected a retired client and an incorrect
backend trust anchor. Public MCP gateway tests verified certificate role and
bearer checks with both conventional ASGI settings. The Go configuration
disables session tickets and QUIC early data. This run covered full
handshakes. [Go TLS policy](../../scripts/http3-edge/config.go) ·
[QUIC settings](../../scripts/http3-edge/main.go) ·
[Public MCP fixture](../../tests/test_mtls_gateway.py)

Fresh OpenSSL processes offered one group per handshake, alternating order
over 16 samples per group and protocol. The receipt reports client elapsed
time and CPU, edge CPU ticks, and sampled edge RSS. Client time includes
process startup, verification and teardown. Edge CPU has 10 ms resolution.
These descriptive measurements leave the performance gate open.

## Reproduce

Build the Go edge and independent client image with the
[Go lab instructions](http3-go-lab.md). Use the same standalone checkout
and Docker-shareable scratch directory.

```sh
docker build -t app-engine-http3-tls-observer:local - <<'DOCKERFILE'
FROM app-engine-http3-proxy-lab:local
RUN apk add --no-cache tshark=4.6.5-r0 bash=5.3.3-r1
DOCKERFILE

docker run --rm --network none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m \
  --cap-drop ALL --cap-add NET_RAW --cap-add NET_ADMIN --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --cap-add SETUID --cap-add SETGID --cap-add KILL \
  --mount "type=bind,src=$PWD,dst=/source,readonly" \
  --mount "type=bind,src=$scratch/edge,dst=/edge,readonly" \
  app-engine-http3-tls-observer:local python /source/scripts/verify_http3_tls_parity.py \
    --source /source --edge /edge > "$scratch/tls-parity.json"
```

The [measurement receipt](../../benchmarks/results/2026-12-24-http3-tls-parity.json)
records source, binary, verifier and image identities. Enablement remains gated
on a supported per-hop policy, deployment and client evidence, and the
[frozen qualification criteria](acceptance-gates.md).


## Hybrid-required lab profile

Select `APP_ENGINE_TRANSPORT_PROFILE=go-lab` and
`APP_ENGINE_HTTP3_TLS_PROFILE=hybrid-required` to require `X25519MLKEM768` on
the Go TCP and QUIC listeners and both peers on the private mTLS connection.
Enable UDP separately with `APP_ENGINE_NATIVE_HTTP3=1`. Conventional startup
still uses Uvicorn. The lab compatibility setting retains the providers'
default groups and leaves TLS 1.3, trust roots, certificate roles and early
data controls in place. The hybrid group sets the key establishment policy.
Certificate authentication in these tests remains ECDSA P-256.

The required profile is scoped to the private server's Python TLS context.
It needs CPython 3.15's `SSLContext.set_groups()` and a provider offering
`X25519MLKEM768`. Python 3.15.2 with OpenSSL 3.5.10 passed the Linux ARM64
run. Startup refuses the profile when the API or group is unavailable.
The Go child confirms the policy over the supervisor's readiness pipe after
its verified request to Uvicorn. An older child without support cannot make
the strict profile ready. [Python SSL API](https://docs.python.org/3.15/library/ssl.html#ssl.SSLContext.set_groups) ·
[Go TLS API](https://pkg.go.dev/crypto/tls@go1.27.2#Config)

The live verifier exercised independent certificate-verified HTTP/1.1,
HTTP/2 and HTTP/3, and captured the actual private TLS ServerHello group
while a request reached Uvicorn. The focused tests independently checked two
backhaul refusals. An enrolled X25519-only TLS client could not connect to
the strict Python context, and a classical-only TLS backend could not make
the strict Go edge ready. The compatibility run accepted X25519 and the
conventional public MCP tests exercised their existing certificate and
bearer requirements.

The original curl build used GnuTLS and did not complete the strict H3
request in this fixture. Use the verifier image with curl linked against
OpenSSL and ngtcp2 for the strict run. Both builds are test-only and use
versioned dependencies. [curl HTTP/3 build guide](https://github.com/curl/curl/blob/curl-8_23_0/docs/HTTP3.md)

Build the observer base and stage the edge binary as in the preceding
instructions and the [Go lab runbook](http3-go-lab.md). From the standalone
repository, run the strict verifier using the same scratch directory and
the same loopback-only container settings.

```sh
docker build -t app-engine-http3-hybrid-openssl:local   -f scripts/http3-edge/hybrid-verifier.Dockerfile .

docker run --rm --network none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m   --cap-drop ALL --cap-add NET_RAW --cap-add NET_ADMIN --cap-add CHOWN --cap-add DAC_OVERRIDE   --cap-add SETUID --cap-add SETGID --cap-add KILL   --mount "type=bind,src=$PWD,dst=/source,readonly"   --mount "type=bind,src=$scratch/edge,dst=/edge,readonly"   app-engine-http3-hybrid-openssl:local /opt/hybrid-venv/bin/python     /source/scripts/verify_http3_tls_parity.py --source /source --edge /edge     --tls-profile hybrid-required > "$scratch/tls-hybrid-required.json"
```

The [follow-up receipt](../../benchmarks/results/2026-12-24-http3-hybrid-required.json)
includes the strict and compatibility observations and the focused test
outcomes. The lab remains default-off. Deployed-provider and public-role
parity remain release gates.

## Release-parity follow-up on December 25

This section records the lab before the combined setup below.

The hybrid-required profile passed live H1, H2 and H3 on native macOS ARM64
with CPython 3.15.2 and OpenSSL 4.1.0. Verified requests reached the actual
App Engine through the strict backhaul. Each frontend selected
`X25519MLKEM768`, refused an X25519-only offer in strict mode, and accepted
it in compatibility mode. The Mac backhaul also refused an unenrolled
certificate client. The earlier Linux capture records the backhaul group
directly. [Lab receipt](../../benchmarks/results/2026-12-25-http3-release-parity-lab.json)

The conventional public MCP gateway passed its certificate-role and bearer
checks on macOS ARM64 and in the pinned Linux ARM64 verifier, in both the
direct and conventional ASGI configurations. The strict Go launcher refused
a synthetic configuration with both the public origin and dedicated MCP
gateway set. That refusal keeps the documented trust boundary in place.
[Gateway fixture](../../tests/test_mtls_gateway.py) ·
[Startup guard test](../../tests/test_startup.py)

Two additional checks passed five times on each platform. The strict edge
kept serving an authorized synthetic request on the same H3 connection
after the client validated and switched to a second loopback UDP port.
The bridge admitted 128 held in-process fixture requests, refused the next
with HTTP 503 before it reached the backend, and resumed admission after
release. These observations cover the loopback migration path and the shared
request-admission limit. Production network changes, per-identity budgets,
and sustained resource use still need evidence.
[Focused Go tests](../../scripts/http3-edge/policy_evidence_test.go) ·
[quic-go path validation](https://quic-go.net/docs/quic/connection-migration/)

| Release scope | Status | Evidence or boundary |
|---|---|---|
| Strict provider interoperability on native macOS ARM64 | PASS | Verified frontend handshakes and real application requests in the strict and compatibility lab profiles. |
| Existing conventional public MCP role | PASS | The isolated gateway required both the expected client identity and bearer on macOS ARM64 and Linux ARM64. |
| Native edge in the public-role deployment | BLOCKED | The launcher refuses combined public or proxy ingress. The release needs a supported combined topology that keeps the dedicated MCP gateway authoritative and uses one engine state owner. |
| Intended deployment provider, sustained budgets and production path continuity | NOT TESTED | The lab evidence covers the stated platforms, loopback path change and admission fixture. |

The Go lab remains default-off while the release gates are open.

## Combined browser and MCP lab on December 25

The combined profile resolves the topology blocker in the isolated lab. The
Go browser edge and the dedicated nginx MCP gateway now reach separate
mutually authenticated loopback listeners on one App Engine process. The
existing MCP client certificate role and bearer checks passed together. The
browser path could not use the MCP role even with an owner session and a valid
MCP bearer. The private MCP listener admitted only the pinned nginx identity
and returned 404 for a browser endpoint.

A certificate-verified curl client used H1, H2, and H3 for browser requests.
An MCP request through nginx updated the in-memory connection timestamp seen
through H3. A key rotated through H3 immediately revoked the old bearer and
enabled the new one through nginx. The audit recorded one engine startup.
The browser TCP listener and private MCP listener closed on supervised shutdown.

The strict MCP backhaul negotiated TLS 1.3 with `X25519MLKEM768` and
refused the same enrolled client with an X25519-only offer. The existing
Go-to-Python hybrid policy remains in force. The external MCP gateway's
client authentication retains its independent TLS policy. Lab coverage
includes strict mode on Linux and native macOS ARM64 and compatibility on
Linux ARM64.

The lab stays default-off. Deployed providers and clients, sustained and
per-identity budgets, and production path continuity remain separate open
release checks. [Runbook](http3-go-lab.md#combined-lab-with-a-dedicated-mcp-gateway) ·
[Lab receipt](../../benchmarks/results/2026-12-25-http3-combined-mcp-lab.json)

## Deployment-stack lab verification

The [Debian deployment-stack report](http3-deployment-tls.md) records the
distribution nginx/Certbot control, the stock CPython compatibility lane,
and the opt-in hybrid-required lane. It also records the desktop browser
results and the actual Atrium Streamable HTTP client check.
