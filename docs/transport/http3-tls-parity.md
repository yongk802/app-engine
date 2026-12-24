# Go HTTP/3 TLS and post-quantum verification

**December 24, 2026 · `atrium-yzhv0r.12` · Required-hybrid parity blocked**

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
