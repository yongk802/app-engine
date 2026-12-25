# Browser HTTP/3 with a trusted lab certificate chain

The Debian ARM64 lab reproduced the earlier HTTP/2 behavior with Chromium
156.0.8078.159 and Firefox ESR 153.9.0. Both accepted the App Engine HTTPS
certificate over H2 and received the H3 Alt-Svc advertisement. The Go listener
also completed an independent QUIC handshake. The fallback therefore occurred
in the browser's handling of QUIC with a locally installed trust root.

| Browser | Default profile with the lab root | Disposable profile configured for private-CA QUIC |
|---|---|---|
| Chromium | HTTP 200 over H2. The attempted QUIC handshake ended with the certificate-unknown alert. | HTTP 200 over H3 with `X25519MLKEM768`. The browser selected QUIC for the exact lab origin. |
| Firefox ESR | HTTP 200 over H2. The default policy suppresses HTTP/3 when a third-party root is detected. | HTTP 200 over H2 followed by HTTP 200 over H3. Firefox used the advertised alternative service. |

These results held in both the Go compatibility and hybrid-required profiles.
The conventional control served H2. The test generated a fresh root,
intermediate and server certificate, served the leaf and intermediate, and
installed just the lab root as an extra trust anchor in each disposable browser profile. OpenSSL independently
verified the chain and hostname. Both browsers rejected the same server with
the root absent and rejected a hostname outside the leaf certificate.

Chromium's `--origin-to-force-quic-on=play.deployment.test:443` selects QUIC
for one origin and allows a locally trusted root there. The source applies
the known-root rule after the certificate verifier runs. Firefox's
`network.http.http3.disable_when_third_party_roots_found=false` allows
Alt-Svc discovery with the private root. Both profiles keep certificate-chain
and hostname verification enabled. Firefox's negative controls seed an alternative-service
mapping to request QUIC. Firefox reports the resulting certificate errors
through BiDi.
[Chromium QUIC session pool](https://github.com/chromium/chromium/blob/156.0.8078.159/net/quic/quic_session_pool.cc#L2877-L2894) ·
[Chromium proof verifier](https://github.com/chromium/chromium/blob/156.0.8078.159/net/quic/crypto/proof_verifier_chromium.cc#L422-L432) ·
[Mozilla private-CA HTTP/3 behavior](https://bugzilla.mozilla.org/show_bug.cgi?id=1985341)

The Go lab remains default-off. The [5090 public-chain result](#5090-public-chain-result)
covers the default-browser run.
[Machine-readable receipt](../../benchmarks/results/2026-12-25-http3-browser-trust.json)

## Reproduce

Use the [Debian deployment verifier](http3-deployment-tls.md#reproduce) with its
loopback aliases, read-only source mount, and `--network none`. Add one more
Docker host alias for the hostname-refusal control and append the browser
option to the verifier command.

```text
Docker option     --add-host wrong-name.deployment.test:127.0.0.1
Verifier option   --private-ca-browser-quic
```

The verifier emits actual protocol and HTTP status observations from each
browser. It treats an unexpected H2 response in a private-CA QUIC profile as
a failure. Browser profiles, private keys and full diagnostic logs stay in
the disposable container.

## Public-chain verification with default profiles

Use an authorized lab certificate and matching private key for the intended
browser hostname. The deployment runbook names Let's Encrypt and uses a
placeholder hostname. Mount the lab certificate directory read-only. The
verifier checks the chain against Debian's public CA bundle and verifies the
hostname and matching key before it opens listeners. Each browser uses a new
profile with its default trust store and QUIC settings.

Use the [Debian deployment verifier command](http3-deployment-tls.md#reproduce)
with these additions. Set `lab_host` to the certificate hostname and
`lab_cert_dir` to the host directory containing `fullchain.pem` and
`privkey.pem`. Both files must be regular files or symlinks with targets
inside the mount. A standard Certbot `live` directory alone references files
outside that directory. The hostname resolves to the Go edge's loopback
listener only inside the isolated container.

```text
Docker options
--add-host "$lab_host:127.0.0.1"
--mount "type=bind,src=$lab_cert_dir,dst=/lab-cert,readonly"

Verifier options
--public-browser-host "$lab_host" --public-browser-cert-dir /lab-cert
```

The verifier records the publicly visible leaf fingerprint, issuer and expiry
and reports `PASS` only after both default browser profiles observe HTTP 200
over H3 in each Go lane. An H2-only outcome remains `BLOCKED` in the JSON and
exits with a failure status. The Go lab stays opt-in. The
[preflight receipt](../../benchmarks/results/2026-12-25-http3-public-browser-trust.json)
records the earlier missing input and the controls that ran.

### 5090 public-chain result

The network-isolated Debian ARM64 lab used a dedicated Let's Encrypt
certificate for `yong-pc.tail8899d2.ts.net`. The existing 5090 Tailscale
DNS-01 route validated a locally generated signing request. The verifier
checked the supplied chain, matching key and hostname before startup. It
mounted the two identity files read-only and resolved the hostname to the
lab's loopback listener.

| Lab path | Default Chromium 156.0.8078.159 | Default Firefox ESR 153.9.0 |
|---|---|---|
| Conventional nginx | HTTP 200 over H2 | HTTP 200 over H2 |
| Go compatibility | HTTP 200 over H2, then HTTP 200 over H3 | HTTP 200 over H2, then HTTP 200 over H3 |
| Go hybrid-required | HTTP 200 over H2, then HTTP 200 over H3 | HTTP 200 over H2, then HTTP 200 over H3 |

Both browsers used their default certificate trust and QUIC settings.
This qualifies the selected 5090 identity and desktop clients in the lab.
The Go lab stays default-off.
[Public-chain receipt](../../benchmarks/results/2026-12-25-http3-public-browser-5090.json) ·
[Tailscale HTTPS certificate provisioning](https://tailscale.com/docs/how-to/set-up-https-certificates)
