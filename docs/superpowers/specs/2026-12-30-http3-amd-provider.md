# Emulated Linux x86-64 provider check

This check reuses the [Debian deployment verifier](../../../scripts/verify_http3_deployment_tls.py)
with `--providers-only`. It covers the conventional, compatibility and
hybrid-required profiles. A pass covers the observed TLS and QUIC handshakes,
HTTP/1.1 and HTTP/2 replies, and the dedicated MCP gateway. It gives no
credit for native x86-64, browsers, public trust, an HTTP/3 application
response, performance or release. Go remains default-off.

## Private invocation

Use a clean Apple Silicon runner checkout, Python 3.12 or newer, local Go
1.27.5 and the independently approved package for
`e9502dd0d6167bb3336f3373a328b7415c17e69c`. Supply the original package
directory, packaging receipt and its previously trusted SHA-256. Keep
output outside the checkout in a new private file. Only the coordinator
runs this command in the authorized lab.

```sh
umask 077
set -C
.venv/bin/python -B scripts/run_linux_amd_provider.py \
    --root "$root" --proof "$proof" --sha256 "$pin" > "$result"
```

The original manifest describes Darwin tooling. The runner verifies it
against the committed source archive and independently checks the
`linux-amd64` edge from that same proof, including ELF architecture, Go
metadata and dependency pin. Only the verified archive, manifest and edge
with checksums enter the container over stdin. The guest checks every
digest before and after the verifier.

The only accepted image is the already local
`sha256:f9ea2310ab4e9833de37ca2b421ef8313764b45a5d3c4dbf5718c6ae7efb6c15`.
The local ARM64 Linux daemon must support x86-64 emulation. The runner
uses a Unix socket, no image pulls, no network beyond loopback, no
published ports or host shares, a read-only root, UID 65534 and zero
capabilities. Private tmpfs provides temporary state, synthetic identities
and the Debian nginx paths. Port 443 must already be usable by this UID.
Do not grant extra privileges if a precondition fails.

## Evidence and cleanup

Require exit zero, `status=PASS`, `stage=complete` and `teardown=absent`.
The reported lanes must match the [pinned emulated observations](../../../benchmarks/results/2026-12-25-http3-deployment-tls.json).
The conventional nginx status set may include the observed 502 during
readiness. Both final curl replies must succeed. The strict private X25519
refusal may surface as a handshake alert or peer closure. Unexpected
diagnostics, missing lanes, altered inputs or uncertain cleanup block
acceptance. Synthetic nginx configuration paths stay in the container.

The timeout is 480 seconds. Docker removes the disposable container.
The host checks the private trial label and can clean up a leftover only
when its full ID also matches the private CID file. Forced removal never
qualifies. Preserve any failure receipt and resolve it before another run.
No service changes need rollback.
