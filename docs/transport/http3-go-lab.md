# Standalone App Engine Go HTTP/3 lab

The standalone launcher defaults to conventional Uvicorn. The Go edge is a
loopback experiment selected by the [architecture decision](http3-architecture-decision.md).
It adds a supervised process, a UDP listener when requested, and an authenticated
hop whose release performance and security parity remain to be qualified.

## Controls

| Setting | Lab value and behavior |
|---|---|
| `APP_ENGINE_TRANSPORT_PROFILE` | `go-lab` starts the Go edge and the private Uvicorn backend. Unset selects conventional Uvicorn. |
| `APP_ENGINE_HOST` | `127.0.0.1` is the only supported lab bind. |
| `APP_ENGINE_PORT` | TCP/UDP share this port. `0` lets the system allocate it. |
| `APP_ENGINE_NATIVE_HTTP3` | `1` enables UDP HTTP/3. Default is `0`. |
| `APP_ENGINE_HTTP3_ADVERTISE` | `1` emits an H3 Alt-Svc entry for up to 60 seconds. Requires UDP. Default is `0`. |
| `APP_ENGINE_HTTP3_TLS_PROFILE` | `compatibility` uses provider defaults. `hybrid-required` allows only `X25519MLKEM768` on the HTTPS edge and each private mTLS backhaul. |
| `APP_ENGINE_HTTP3_EDGE_BINARY` | Path to the separately built `app-engine-http3-edge` executable. |
| `APP_ENGINE_HTTP3_CERT_FILE`, `APP_ENGINE_HTTP3_KEY_FILE` | HTTPS certificate and key for the lab origin. Configure the client to trust the issuer. |

Current lab builds use Go 1.27.5 and quic-go 0.67.0. All three local QUIC
modules require at least that Go patch. Use the exact patch for qualification.
The [Go release history](https://go.dev/doc/devel/release) records certificate
and HTTP security fixes since the earlier measurements. Keep the historical
compiler and measurements at their original revisions. Rebuild both the edge
and every probe before comparing new results. See the
[artifact, launcher and switch rehearsal](http3-packaged-lab.md) for target
coverage and failed attempts.

Use a side-by-side [Go distribution](https://go.dev/dl/) on the operator
host. Verify its published hash before extraction. Point PATH at that
directory in the lab shell only. For example, on Apple Silicon with the
distribution extracted under the user SDK directory, run

```sh
export PATH="$HOME/sdk/go1.27.5/bin:$PATH"
export GOTOOLCHAIN=local GOWORK=off GOPROXY=off
test "$(go env GOVERSION)" = go1.27.5
(cd scripts/http3-edge && go mod verify && go test -mod=readonly ./...)
```

For a private Linux ARM64 policy check, supply the official Linux ARM64
archive to the host runner. It checks SHA-256 before staging regular files
in temporary storage using the pinned Debian and client images. No Go
image pull is needed. The [prior measurements](http3-private-policy.md)
retain their original three-image setup.

```sh
for mode in provider policy; do
  .venv/bin/python -B scripts/run_linux_provider.py "$mode" \
    --go-archive "$GO_ARCHIVE" || exit 1
done
```

The supported rollback is the conventional Uvicorn path. Do not substitute
the old binary for a failed policy check. These build steps have no effect on
the running service.

The Python profile requires
Uvicorn's `ssl_context_factory`, verified with the repository's 0.54.0 lock,
and uses the existing FastAPI application. Per-launch private trust anchors
authenticate both peers over TLS 1.3 on an ephemeral loopback port. The Go child
receives credentials through its control pipe and reports ready only after a
normal authenticated application request succeeds. The launcher accepts public origin mode only with the explicit MCP backhaul below. Generic
trusted proxy headers and the separate ASGI adapter stay disabled in the Go profile.
The hybrid-required setting needs Python 3.15 with the per-context
`SSLContext.set_groups()` API and an OpenSSL provider supporting
`X25519MLKEM768`. The launcher stops before binding if that capability is
missing. Compatibility mode supports the existing Python versions.
[Hybrid verification](http3-tls-parity.md#hybrid-required-lab-profile)

The lab serves HTTPS over HTTP/1.1, HTTP/2, and optionally HTTP/3. HTTP/1.1
has a 30-second read limit. The lab refuses protocol upgrades, including WebSockets,
and disables TLS early data. The conventional profile remains available for
those existing clients. Provider, migration, overload, installed-platform,
and browser qualification have their own release gates.

## Managed request admission

On the Go lab listener, each authenticated identity can have up to 16 active
managed proxy requests across its leases and across HTTP protocols. A request
at capacity receives HTTP 429 with `identity_concurrency_limit` before App
Engine forwards it to the managed app. Remaining identities can use available
capacity. Each request holds its slot for the life of the private ASGI
exchange, including upload and response streaming. Completion, disconnect or
failure releases the slot. The conventional profile and dedicated MCP listener
use their existing admission policies.

## Combined lab with a dedicated MCP gateway

The Go edge serves the browser origin. The existing dedicated nginx MCP origin
authenticates the external client certificate and checks the `atrium-client`
role before forwarding `/api/mcp`. FastAPI still checks the gateway proof and
MCP bearer independently. Both ingress paths dispatch to the same FastAPI app,
lifespan, and in-memory execution state. Each has its own loopback TLS listener
and client enrollment. Go receives only its per-launch credentials.

Use a disposable state directory and loopback listeners for both origins.
Configure the usual `APP_ENGINE_PUBLIC_ORIGIN`, `APP_ENGINE_MCP_URL`, and
`APP_ENGINE_MCP_PROXY_SECRET`, with `APP_ENGINE_TRUST_PROXY=0`. Select
`go-lab` and set all four additional controls.

| Setting | Purpose |
|---|---|
| `APP_ENGINE_HTTP3_MCP_BACKHAUL_PORT` | Dedicated fixed port on `127.0.0.1`, distinct from the Go port and nginx listener. |
| `APP_ENGINE_HTTP3_MCP_BACKHAUL_CERT_FILE` | PEM server chain with the DNS name nginx verifies. |
| `APP_ENGINE_HTTP3_MCP_BACKHAUL_KEY_FILE` | Permission-restricted, unencrypted private key for that server certificate. |
| `APP_ENGINE_HTTP3_MCP_BACKHAUL_CLIENT_CERT_FILE` | Exactly one dedicated nginx client leaf in PEM format, with client authentication EKU. Keep its key with nginx. |

In the dedicated nginx vhost generated by [setup-mtls.sh](../../scripts/setup-mtls.sh),
bind to IPv4 loopback for the lab and replace the exact MCP location's
`proxy_pass` with the [backhaul include](../../scripts/http3-edge/nginx-mcp-backhaul.conf.example).
The include explicitly selects HTTP/1.1 over the private TLS connection.
Keep that directive unique in the MCP location. The dedicated listener
still requires an enrolled client certificate and a scoped bearer.
Substitute the loopback port, TLS server name, server trust file, and nginx
client identity. Retain the existing external mTLS role check, fixed `Host`,
gateway header, and cookie removal. The backend pins the supplied nginx leaf.
Use a distinct credential for this hop with its own private key. Replace the
pinned leaf and restart the isolated lab when rotating that credential. nginx
verifies the backend's name and trust. For strict mode use a compatible nginx
OpenSSL build and enable the example's `Groups` directive. The external MCP
TLS connection keeps its separate gateway policy.
[nginx upstream TLS directives](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_certificate)

To run the combined fixture, use the hybrid verifier container in the
[TLS parity report](http3-tls-parity.md) with `mcp.localhost` and
`play.localhost` mapped to `127.0.0.1`. Mount the built Go binary at `/edge`,
set `APP_ENGINE_TEST_HTTP3_EDGE_BINARY=/edge`, and run
`/opt/hybrid-venv/bin/python -m pytest -q tests/test_mtls_gateway.py`.
The test requires an H3-capable curl and defaults to the strict profile.
`APP_ENGINE_TEST_HTTP3_TLS_PROFILE=compatibility` exercises the same topology
with the provider's default TLS groups.

For rollback, stop the lab, remove the four MCP backhaul controls and the
Go controls, and restore the gateway's conventional local upstream before
starting the conventional profile against the same state directory.

## Reproduce

Use a Docker host with Linux traffic control, a fresh scratch directory in a
Docker-shareable location, and a standalone App Engine checkout. The runner
requires only loopback and starts the application as UID 65534. It uses
synthetic applications, disposable state and credentials, and no published ports.

```sh
scratch="$(mktemp -d "$PWD/../.http3-go-lab.XXXXXX")"
mkdir -p "$scratch/client/incumbent" "$scratch/client/harness"
cp requirements.txt "$scratch/client/incumbent/"
docker build -t app-engine-http3-proxy-lab:local \
  -f scripts/http3-proxy-lab/Dockerfile "$scratch/client"
docker build -t app-engine-http3-edge:local scripts/http3-edge
edge_holder="$(docker create --network none app-engine-http3-edge:local)"
docker cp "$edge_holder:/app-engine-http3-edge" "$scratch/edge"
docker rm "$edge_holder"

docker run --rm --network none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m \
  --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --cap-add SETUID --cap-add SETGID --cap-add KILL \
  --mount "type=bind,src=$PWD,dst=/source,readonly" \
  --mount "type=bind,src=$scratch/edge,dst=/edge,readonly" \
  app-engine-http3-proxy-lab:local python /source/scripts/verify_http3_lab.py \
    --source /source --edge /edge > "$scratch/result.json"
```

The runner checks an independent TLS-verified curl client, missing-client-cert
rejection, cached and fresh TCP fallback, managed uploads and SSE, stream reset
with a live sibling on one QUIC connection, and authenticated MCP. Scoped
traffic control applies configured 0.5% random UDP loss independently in both
directions and 50 ms added RTT. A separate UDP outage checks TCP fallback and
a fresh H3 request after restoration. A bound UDP socket and an owned-child crash
exercise failure cleanup. These are functional checks on Linux ARM64.

## Rollback

Stop the supervisor and let the Go edge drain TCP and H3 while the backend
is available. Start conventional Uvicorn against the same application and
state directories. Restore the existing HTTPS TCP ingress on the same origin
and send `Alt-Svc: clear` there to retire cached H3 alternatives. The rehearsal
used nginx for that conventional HTTPS ingress and tested saved app state, a
persisted scoped MCP credential, and its subsequent revocation. Standalone
managed launch approvals are process-local and require the existing owner
approval flow after restart.

See the [functional receipt](../../benchmarks/results/2026-12-23-http3-go-lab.json)
for the observed protocols, workload, drain, and rollback times. The
[release gates](acceptance-gates.md) still govern security and performance.
