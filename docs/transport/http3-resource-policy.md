# Go HTTP/3 sustained load and resource policy

## Results

The candidate completed the five-minute warm-up and the full 30-minute
measurement on December 25, 2026. The verified public chain was used on both
lanes. H3 and H2 each negotiated TLS 1.3 with X25519MLKEM768. The dedicated
MCP gateway passed its certificate-role and bearer checks before load.

| Measured workload | H3 owner succeeded / offered | H2 player succeeded / offered |
| --- | ---: | ---: |
| Managed SSE | 14,882 / 14,882 | 14,886 / 14,886 |
| Short requests | 17,991 / 18,000 | 17,994 / 18,000 |
| 1 MiB uploads | 355 / 360 | 356 / 360 |

The 24 unexpected responses were HTTP 502, or 0.036% of 66,488 measured
offers. Two more 502s occurred during warm-up. The measured lanes had zero
deadline misses, client queue misses, integrity failures or protocol
mismatches. Both reached eight live SSE streams, with mean observed occupancy
of 7.585 for H3 and 7.590 for H2. The client recorded one reused local
endpoint per lane during the measured window. Dispatch-to-completion P95
for short requests was 53.844 ms over H3 and 53.505 ms over H2. P95 to the
first SSE event was 59.842 ms over H3 and 59.013 ms over H2. These timings
describe this run on clean loopback. A separate 120-second diagnostic reproduced
one 502 on an H3 short request. Its response matched App Engine's managed
application proxy error. That identifies the reporting boundary for the
reproduced error. The main run did not capture the boundary for its 24
responses. [Diagnostic receipt](../../benchmarks/results/2026-12-25-http3-resource-policy/diagnostic-502.json)

| Component | First window median RSS (MiB) | Last window median RSS (MiB) | Change (MiB) | CPU time (s) |
| --- | ---: | ---: | ---: | ---: |
| App Engine | 94.70 | 95.90 | +1.19 | 285.59 |
| Go edge | 24.53 | 23.25 | −1.28 | 178.17 |
| Managed app | 54.26 | 54.29 | +0.03 | 64.32 |
| Nginx master and worker | 17.69 | 17.69 | 0.00 | 0.00 |
| Conservative sum | 191.13 | 191.10 | −0.03 | 528.08 |

The first and last windows each had 60 samples. Every component and the
sum passed the 10 MiB growth bound, including when each window was shifted
by five seconds in either direction. The longest interval between resource
samples was 5.013 seconds, and the longest interval between
independent heartbeat samples was 2.008 seconds.

The 16-request identity boundary **failed on both protocols**. The 17th
same-identity SSE request returned HTTP 200 and completed while all 16
confirmed streams remained live. The other identity's request succeeded
during the holds, and both identities succeeded after drain. The player
received HTTP 404 when trying to reach the owner's lease. Both leases closed
with HTTP 204, subsequent requests returned 404, and the app was reaped in
455 ms. There were zero active launches and zero owned processes left after
shutdown.

The scoped RSS check passed. The measured workload had 24 unexpected
responses. The S08 per-identity admission requirement failed, and full P04
qualification remains open on the configured envelope, live queue
accounting and the matched incumbent arm. The focused Go suite and 37
Python checks passed. An empty configuration selects the conventional
profile, so the Go lab stays default-off.

[Machine-readable receipt](../../benchmarks/results/2026-12-25-http3-resource-policy.json) ·
[Raw observations and interrupted attempt](../../benchmarks/results/2026-12-25-http3-resource-policy)

## Lab protocol

This run covers the candidate arm of the frozen sustained workload on Debian
ARM64. The measured runtime is App Engine revision
`1c2500cb19590e51b90771f5ab956284c3640679` with the public-chain 5090
identity used in [the browser run](http3-browser-trust.md#5090-public-chain-result).
The Go edge runs in strict hybrid mode. Nginx retains the dedicated MCP
gateway and a separate authenticated upstream listener on the single engine
state owner. The owner and enrolled player use distinct signed identities and
leases on one managed app launch. The fixture uses the same browser origin
and the legacy process driver for this trusted synthetic app. The folder,
credentials and state are disposable. The network namespace contains only
loopback, with no added packet loss. No host port is published.

The fixture runs for five minutes of warm-up followed by 30 minutes of
measurement. One lane uses QUIC with H3 and the other TCP with H2.
Each continuously replaces eight SSE requests that emit 24 numbered 8 KiB
events 40 ms apart. Each lane also offers ten short requests per second and
one 1 MiB upload every five seconds. The driver checks the public certificate
chain, TLS 1.3, the requested HTTP protocol, X25519MLKEM768 and each response's
contents. It records missed deadlines, HTTP errors and client queue misses.
Descriptive latencies start at client dispatch. Offered SSE workers start
replacements as soon as the previous response finishes, so observed
concurrency can dip below eight between responses.
A separate finite check for each identity confirms 16 simultaneously live
streams before offering a 17th, an independently authorized request and a
follow-up after drain.

The collector samples process CPU time, RSS, file descriptors and threads
every five seconds. For RSS, the frozen gate compares the median of the first
and last five post-warm-up minutes with a tolerance of the larger of 10 MiB
and 5% of the initial median. The sum counts shared resident pages separately
for each process. The client clock starts after reading its configuration, while the
resource clock starts at process spawn. The report checks that a five-second
shift either way leaves each RSS verdict intact. Client trace ports and
first-event-to-completion intervals show observed frontend reuse and stream
overlap. A UDP port alone does not identify a QUIC connection. Thread counts are OS threads. Internal
async task and queue occupancy are not exported by this build. Lease
ownership is verified at setup, followed by explicit releases and a check for
idle reaping and zero active launches. The unprivileged nginx worker's socket
descriptor links are unreadable under the container policy. Its CPU, RSS,
thread count and file descriptor count are included.

See [frozen acceptance criteria](acceptance-gates.md) and the
[combined topology](http3-deployment-tls.md).

## Measurement interruption

The first attempt wrote observations directly to a Docker host bind mount.
Resource sampling gaps of 15.46, 30.57 and 108.26 seconds coincided with
schedule misses in both client lanes. The source of the pauses could not be
established. That attempt was interrupted after roughly ten minutes and
retained with its errors and missed offers. The retry recorded observations
inside the container on tmpfs, added an independent heartbeat, and copied the
files to the host at exit.

[Interrupted attempt and raw observations](../../benchmarks/results/2026-12-25-http3-resource-policy/interrupted-observer)

## Configured limits and outstanding evidence

| Policy | Frozen envelope | Observed configuration |
| --- | ---: | --- |
| Accepted connections | 32 | Separate ceilings of 128 accepted TCP sockets and 128 QUIC connections |
| Active request streams per connection | 16 | Go H2 and quic-go bidirectional stream limits of 128 |
| In-flight requests per authenticated identity | 16 | A single shared edge semaphore of 128 exchanges. The edge forwards request IP and correlation metadata. App Engine authenticates owner and player subjects downstream. |
| Active executions per app | 16 | One shared fixture launch measured. No 16-execution admission policy was identified in the managed path. |
| Queued request and response data | 256 KiB per stream, 16 MiB per adapter | No combined byte counters or these limits on this path. |

The Go backend connection pool allows 128 sockets and 32 idle sockets.
In quic-go v0.67.0, the unmodified receive windows start at 512 KiB per
stream and 768 KiB per connection and can grow to 6 MiB per stream and 15 MiB
per connection. Go 1.27.2 H2 defaults to a 1 MiB receive flow-control window
per connection and per stream on the server. These are transport
receive-credit bounds. Application queues, outgoing data, and combined
adapter memory require separate accounting. The receipt records Linux's
socket buffer sysctls. The engine applies an 8 MiB total managed request
body limit and a ten-second body deadline. The Linux enforce profile defines
per-app cgroup CPU, memory and task budgets. This synthetic legacy-driver
run does not exercise cgroups. The public-origin rate limiter keys covered routes
by authenticated subject and meters a subset of routes. The managed proxy
route used here is outside that subset.

The full resource-policy gate also requires saturation at the frozen
connection, per-app and buffer limits, per-component live task/queue
accounting, and a matched incumbent sustained arm. This receipt applies to the isolated
Go candidate and the targeted 16-stream checks.

See [edge listener limits](../../scripts/http3-edge/main.go),
[shared exchange limit](../../scripts/http3-edge/bridge.go),
[public route limits](../../app_engine/public_origin.py),
[request body limits](../../app_engine/request_limits.py),
[Linux app cgroup policy](../../app_engine/resource_limits.py),
[quic-go v0.67.0 defaults](https://github.com/quic-go/quic-go/blob/v0.67.0/internal/protocol/params.go)
and [Go 1.27.2 H2 defaults](https://github.com/golang/go/blob/go1.27.2/src/net/http/internal/http2/config.go).

## Reproduce

Use the [Debian deployment verifier image](http3-deployment-tls.md#reproduce)
on ARM64 with the intended lab certificate and matching key. Mount only
the two lab PEM files read-only. Use a local empty scratch directory in a
Docker-shared filesystem. From the standalone App Engine checkout, set
`scratch`, `lab_host` and `certs` to their absolute local values. The
full run takes about 36 minutes including the capacity checks and cleanup.
Use `--warmup 2 --measure 8 --sample 1` for a short preflight.

```sh
mkdir -p "$scratch/tools" "$scratch/results"
image=app-engine-http3-debian-deployment:local
(
  cd scripts/http3-edge
  GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -o "$scratch/tools/edge" .
  GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -trimpath \
    -o "$scratch/tools/resource-client" ./cmd/resource-client
)
caffeinate -i docker run --rm --init --network none --read-only \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=512m \
  --tmpfs /var/lib/nginx:rw,nosuid,nodev,size=16m \
  --tmpfs /var/log/nginx:rw,nosuid,nodev,size=16m \
  --cap-drop ALL --cap-add NET_BIND_SERVICE --cap-add SETUID --cap-add SETGID \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add KILL \
  --add-host "$lab_host:127.0.0.1" --add-host mcp.deployment.test:127.0.0.1 \
  --mount "type=bind,src=$PWD,dst=/repo,readonly" \
  --mount "type=bind,src=$scratch/tools,dst=/tools,readonly" \
  --mount "type=bind,src=$scratch/results,dst=/results" \
  --mount "type=bind,src=$certs/fullchain.pem,dst=/lab-cert/fullchain.pem,readonly" \
  --mount "type=bind,src=$certs/privkey.pem,dst=/lab-cert/privkey.pem,readonly" \
  --workdir /repo --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1 \
  --env "LAB_REVISION=$(git rev-parse HEAD)" \
  --env "LAB_IMAGE=$(docker image inspect -f '{{.Id}}' "$image")" \
  --env "LAB_GO_VERSION=$(go version)" \
  --env "LAB_HOST_HARDWARE=$(sysctl -n machdep.cpu.brand_string)" \
  "$image" sh -c '
    set -eu
    mkdir /tmp/observations
    trap "cp /tmp/observations/* /results/" EXIT
    "$@" --out /tmp/observations
  ' sh /opt/hybrid-python/bin/python scripts/verify_http3_resource_policy.py \
    --hostname "$lab_host" --certs /lab-cert --edge /tools/edge \
    --client /tools/resource-client
python3 scripts/summarize_http3_resource_policy.py "$scratch/results" \
  > "$scratch/summary.json"
```
