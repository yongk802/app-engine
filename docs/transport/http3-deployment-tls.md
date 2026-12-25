# TLS verification against the deployment stack

The lab re-created the documented Debian 13 nginx and Certbot configuration.
It ran the conventional profile and each opt-in Go profile in a separate
fixture with loopback-only listeners, a fresh local CA and disposable state.
The installed production packages, external ingress, DNS, and ACME renewal
were outside this run. The conventional listener remains the default.
[Deployment runbook](../deploy-vps.md) · [Debian package families](https://www.debian.org/releases/trixie/release-notes/whats-new.html)

## Provider and client results

| Path | Lab observation |
|---|---|
| Debian nginx 1.26 with Certbot 4 and distro OpenSSL 3.5 | Verified H1 and H2. The browser profile accepted TLS 1.2 and TLS 1.3. On TLS 1.3, the independent client negotiated both hybrid and X25519 when offered separately. |
| Go compatibility with Debian's stock CPython 3.13 | Verified H1 and H2 with TLS 1.3. The Go edge and a direct probe of the enrolled MCP backhaul accepted both hybrid and X25519. OpenSSL verified a QUIC handshake with the hybrid group. The browser edge sent Alt-Svc and refused TLS 1.2. |
| Go hybrid-required on stock CPython 3.13 | Startup stopped with an explicit provider error. No listener remained. Stock Python lacks the API required to enforce the hybrid group. |
| Go hybrid-required with CPython 3.15.2 and Debian OpenSSL 3.5.10 | Verified H1 and H2 with TLS 1.3. The Go TCP listener and the enrolled private MCP listener negotiated `X25519MLKEM768` and refused X25519-only attempts. A certificate-verified OpenSSL QUIC handshake selected the hybrid group on the Go edge. |
| Debian Chromium and Firefox ESR | The default browser configurations made verified H2 requests in all three working lanes. Both stayed on H2 after receiving Alt-Svc in the synthetic lab. Chromium recorded a QUIC protocol error. |
| Independent H3 application client | OpenSSL-based curl on macOS made a certificate-verified H3 request to the strict combined lab. This was an HTTP response check in addition to the Debian QUIC handshake. |
| Dedicated nginx MCP listener | Verified mTLS role and bearer enforcement. The stock Debian Python HTTPS client initialized and listed tools with each of the three supported MCP versions. The actual Atrium `HttpTransport` also passed against the native macOS gateway fixture in both conventional modes and the strict combined mode. |

The OpenSSL client rejected an incorrect hostname in every working lane.
The private MCP group probes opened their own TLS connections using the same
enrolled gateway identity. Successful conventional-profile requests through
nginx verify its upstream interoperability. On the strict path, the Python
listener also enforces the hybrid group on nginx’s upstream connection.
Browser-facing TLS 1.2 compatibility requires the conventional ingress. The
strict Debian lab needed a separately provisioned CPython 3.15 build.
[Python TLS group API](https://docs.python.org/3.15/whatsnew/3.15.html#ssl)

Chromium documents its default-root requirement for QUIC. The lab used a
synthetic trust root with the browsers' ordinary certificate verification. The
browser H3 result remains open for a publicly trusted deployment chain.
Mobile, Windows, sustained resource limits, and production connection
migration also remain open.
[Chromium QUIC documentation](https://www.chromium.org/quic/playing-with-quic/) ·
[Machine-readable receipt](../../benchmarks/results/2026-12-25-http3-deployment-tls.json)

The x86-64 provider run used emulation. Chromium could not start there
because the emulated CPU did not expose SSE3. Desktop browser results are
from the ARM64 lab.

## Reproduce

From this standalone checkout, build the [Go lab edge](http3-go-lab.md#reproduce)
and stage its architecture-matched executable at `$edge`. Build the verifier
for the same architecture. The image uses Debian package repositories during
the build. The runtime has only loopback networking and uses local certificates.
For a provider-only run under emulation, pass `--platform linux/amd64` to
both Docker commands and add `--providers-only` to the verifier arguments.

```sh
docker build -t app-engine-http3-debian-deployment:local \
  -f scripts/http3-edge/debian-deployment-verifier.Dockerfile .

docker run --rm --network none --read-only \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m --shm-size 256m \
  --tmpfs /var/lib/nginx:rw,nosuid,nodev,size=16m \
  --tmpfs /var/log/nginx:rw,nosuid,nodev,size=16m \
  --cap-drop ALL --cap-add NET_BIND_SERVICE --cap-add SETUID --cap-add SETGID \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add KILL \
  --add-host play.deployment.test:127.0.0.1 \
  --add-host mcp.deployment.test:127.0.0.1 \
  --mount "type=bind,src=$PWD,dst=/repo,readonly" \
  --mount "type=bind,src=$edge,dst=/edge,readonly" \
  --workdir /repo --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1 \
  app-engine-http3-debian-deployment:local /opt/deployment-python/bin/python \
    scripts/verify_http3_deployment_tls.py --edge /edge > deployment-tls.json
```

To include the actual Atrium client in the native gateway test, point
`APP_ENGINE_TEST_ATRIUM_CHECKOUT` and `APP_ENGINE_TEST_ATRIUM_PYTHON` at a
matching read-only Atrium source revision and its interpreter. Set
`APP_ENGINE_TEST_HTTP3_EDGE_BINARY` and `APP_ENGINE_TEST_H3_CURL` to the native
Go executable and H3-capable curl, then run
`python -m pytest -q -s tests/test_mtls_gateway.py` using the App Engine
virtual environment. The probe imports Atrium's client in a subprocess with
a fresh home and uses the fixture's certificates and synthetic bearer.

The [browser trust follow-up](http3-browser-trust.md) explains the default
HTTP/2 behavior and records successful browser HTTP/3 with a verified private
chain in the isolated lab.
