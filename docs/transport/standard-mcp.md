# Standard MCP on conventional and QUIC listeners

App Engine offers a **stateless tools server**. A local owner can use
the same endpoint with Uvicorn or the experimental Go edge. A public
deployment keeps a distinct machine role, with a trusted client certificate
at nginx and a valid bearer verified by the one engine owner. A request
on the browser's HTTP/3 listener cannot use that role. Go stays off by
default.

## Supported protocol surface

| Client protocol | Behavior |
| --- | --- |
| [2025-03-26](https://modelcontextprotocol.io/specification/2025-03-26/basic) | One JSON request normally returns a finite JSON object. [Batches](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports) containing requests use a finite SSE response. [Initialization](https://modelcontextprotocol.io/specification/2025-03-26/basic/lifecycle) stays outside batches. |
| [2025-06-18](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) | One message per POST. Reject arrays before dispatch. |
| [2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) | Same single-message profile. The official client also exercises this negotiated version. |

Use JSON POST with both JSON and SSE in Accept. An absent version header
selects March parsing. Unsupported headers return 400. On initialization
the server accepts a supported requested version or suggests its highest
supported version. Only tools are advertised. The client must check the
negotiated version and use it on subsequent requests. Clients can issue
ping, tools/list and tools/call. Failure to recognize a method produces
JSON-RPC error −32601. A malformed pagination cursor produces −32602.
Tool permission denials are tool errors, distinct from failed HTTP
authentication. String and integer request IDs are echoed, with no
cross-request uniqueness claim in a stateless server.

[Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
permits finite responses. Authenticated GET and DELETE return 405. No
server session ID is minted. Credential checks bind every call, including
each item in a March batch, to its current grants. Clients should assign
one scoped key per client and revoke it when no longer needed.
The owner-managed bearer profile has no OAuth discovery or registration.
Treat it as a preconfigured credential integration, without a claim of
general [OAuth authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
support.

## Bounded operation

* The parser accepts at most 160 KiB. The general 256 KiB request limit
  still applies. At most four MCP requests execute concurrently. Each
  accepted March batch takes one slot and contains at most eight messages.
  Invalid envelopes and duplicate request IDs fail before any item runs.
  Notifications take no reply slot. An all-notification request returns
  empty 202. A valid batch sends each correlated result in order. It waits
  for the previous send before starting another item. Batching provides
  no transaction or rollback.
* Discovery pages limit both count (100) and encoded bytes (256 KiB,
  including the request ID and space for a cursor). A declaration too
  large to fit even on its own produces an explicit error. The tool
  adapter retains the existing 256 KiB upstream result limit and 512 KiB
  encoded content check. A tool can return both text and structured
  data. Count application-level materialization separately from transport
  queues. March SSE writes at most 16 KiB per send and preserves a single
  logical event across chunks. Dispatch has one 60-second budget, including
  time waiting for earlier sends. Each send has at most 10 seconds. The
  entire batch shares a final 10-second allowance after the dispatch
  deadline. Cancellation cleanup may still need time to join owned work.
* The adapter accepts notification envelopes, including late
  [cancellation](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/cancellation)
  notifications. It has no cross-request cancellation registry or durable
  event history. Repeating an RPC ID cannot safely identify work across
  independent stateless clients. It sends no unsolicited
  [progress](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/progress)
  notifications and offers no resource subscriptions, SSE resumption or
  direct QUIC protocol. A closed network stream cannot undo an effect.
  [Prepared writes](execution-recovery.md) provide a separate bounded
  application-level contract. Check the application before retrying a
  tool after a lost acknowledgement.

## Authorization and recovery

The owner's explicit `tools` list is the invocation grant. Its optional
`discover_tools` list is the discovery grant. Omitting it preserves the
earlier discovery behavior. A discovery-only key uses `tools: []`.
Only the named apps are eligible. Both tools/list and the custom tool
index returned by apps_list use the discovery grant. An app must still
be approved, and a declared tool must pass its argument schema. Model
text changes no permissions. A scoped read cannot prepare a write without
write permission. The owner-wide key intentionally remains privileged.

The server checks after the request body, through the managed launch
locks, before each preparation step, when the isolated peer is verified,
and at the final gateway handoff. Once the HTTP client owns a dispatched
request, revocation cannot recall it. An interrupted POST reports an
unknown outcome to the client. The server does not replay it.

Store at most 64 keys and 64 KiB of serialized grants. The new list never
adds names to the old invocation field. Revoke split-scope keys before
rolling back to a server that would show every invocable tool. Reissue
only fully equivalent older grants after rollback. Re-enabling the direct
Uvicorn path on this revision retains the scoped authorization behavior.

## Observed on macOS arm64

At `2fe2d9229d4054a558973af170b0bb1b881f0ade` the
[wire transcript](../../benchmarks/results/2026-12-30-readiness/mcp-macos-arm64.json)
and [focused test receipt](../../benchmarks/results/2026-12-30-readiness/focused-macos-arm64.json)
use one clean source revision. The local test selection passed 438 checks
with one existing Starlette deprecation warning. The executable uses
Go 1.27.2, quic-go 0.67.0, CPython 3.15.2, OpenSSL 4.1.0 and OpenSSL curl
8.23.0. A synthetic app counted every POST independently.

| Listener and client | HTTP versions observed | Version workflows | Authorized effects | Extra effects |
| --- | --- | ---: | ---: | ---: |
| Conventional Uvicorn, curl | 1.1 | 3 | 3 | 0 |
| Go lab with strict hybrid policy, curl | 1.1, 2, 3 | 9 | 9 | 0 |
| Dedicated public-role nginx mTLS gateway, curl | 1.1 | 3 | 3 | 0 |

The [curl client](../../scripts/http3_mcp_wire.py) requires the observed
version and a successful trust result on each call. The [independent
SDK probe](../../scripts/probe_standard_mcp.py) used Python MCP 1.30.0
in a separate environment. Its unmodified ClientSession chose 2025-11-25
and successfully initialized, notified, discovered, read and received a
permission denial on a write. Direct HTTP/1.1 used HTTPX 0.29.0. The
three TLS lanes used a finite HTTPX transport backed by curl. HTTP/3
therefore describes the measured network connection, with the SDK
handling protocol logic. No native HTTP/3 support in HTTPX is implied.

The separate public-role profile refused a missing client certificate
with 400, a wrong-role certificate with 403 and a missing bearer with
401. The browser H3 listener rejected the machine key without a browser
session (401). The [combined listener fixture](../../tests/test_mtls_gateway.py)
also checks browser sessions. Each lane matched the incumbent's finite
results, protocol errors and March batch contents, including a request
with untrusted model text denied by the server. The probes check event
content and correlation. This study gives no SSE latency or cancellation
timings. Release decisions also require other platforms, live security,
recovery and [performance gates](acceptance-gates.md).

The first direct preflight found a scoped key record ID in the conventional
access log's DELETE path. The bearer was absent. [The standalone access
filter](../../app_engine/transport_logging.py) now emits only fixed route
families, methods, HTTP versions and statuses. The same full fixture
rejected credential canaries in output and verified port release.

### Reproduction

Use a clean standalone checkout of the measured revision, the cached
dependencies, a preinstalled OpenSSL curl with H2 and H3, Go 1.27.2,
nginx, OpenSSL and isolated temporary folders. Use only loopback. The lab
generates fresh identities. All provider inputs are ephemeral. It creates
no trust-store entries or external services.

```sh
set -eu
umask 077
out="$(mktemp -d)"
export GOMAXPROCS=1 CGO_ENABLED=0 GOPROXY=off GOTOOLCHAIN=local GOWORK=off UV_OFFLINE=1
export UV_PROJECT_ENVIRONMENT="$out/server" PYTHONDONTWRITEBYTECODE=1
uv sync --offline --frozen --no-install-project --python python3.15
uv venv --offline --python 3.12 "$out/sdk"
uv pip install --offline --python "$out/sdk/bin/python" mcp==1.30.0 httpx==0.29.0
(cd scripts/http3-edge && go build -mod=readonly -trimpath -p 1 -o "$out/edge" .)
TMPDIR="$out" "$out/server/bin/python" -B scripts/verify_standard_mcp.py \
  --edge "$out/edge" --sdk-python "$out/sdk/bin/python" --curl "$(command -v curl)" > "$out/mcp.json"
```

Use the focused receipt's exact command in a CPython 3.12.15 frozen
development environment. Builds fail closed on source/edge revision
mismatch. Compare verified outcomes and counts between runs. Machine
versions and build hashes are recorded separately. The dedicated public
role only models the target topology on loopback. No real accounts,
installed Atrium clients or production endpoints participate.

## Integrated repeat

The [CPython 3.15.2 rerun](../../benchmarks/results/2026-12-30-readiness/mcp-60731af.json)
at `60731af230feb3bcbc82aa1994a3aac3d877a509` repeated all five lanes
and 15 version-specific effects after the deadline, authority and reporting
changes. Use the commands above and the [integrated test selector](../../benchmarks/results/2026-12-30-readiness/integrated-60731af.json).
The [independent correlation sample](observability.md) also records how
one prepared operation survives a protocol change within a live owner.
It confers no restart or external-effect guarantee.
