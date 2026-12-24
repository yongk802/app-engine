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
| `APP_ENGINE_HTTP3_TLS_PROFILE` | `compatibility` uses provider defaults. `hybrid-required` allows only `X25519MLKEM768` on the HTTPS edge and the private mTLS backhaul. |
| `APP_ENGINE_HTTP3_EDGE_BINARY` | Path to the separately built `app-engine-http3-edge` executable. |
| `APP_ENGINE_HTTP3_CERT_FILE`, `APP_ENGINE_HTTP3_KEY_FILE` | HTTPS certificate and key for the lab origin. Configure the client to trust the issuer. |

The Go build pins Go 1.27.2 and quic-go 0.67.0. The Python profile requires
Uvicorn's `ssl_context_factory`, verified with the repository's 0.54.0 lock,
and uses the existing FastAPI application. Per-launch private trust anchors
authenticate both peers over TLS 1.3 on an ephemeral loopback port. The Go child
receives credentials through its control pipe and reports ready only after a
normal authenticated application request succeeds. The launcher refuses
public/proxy ingress settings and a second ASGI adapter when using this profile.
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
