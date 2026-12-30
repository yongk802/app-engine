# App Engine before the transport work

This inventory traces standalone App Engine 0.3.6 at
`1d0b1a9e606b6025f9ea930b3b681e81ec1ea445`. It consolidates the source
reviews for `atrium-yzhv0r.1` and `.2`. File names and line numbers
below refer to that revision. The [source map](original-architecture.v1.json)
records 75 locations in 42 files. It describes the checked-in software.
It cannot identify the active settings, credentials, TLS negotiations or
permissions of a running deployment.

## One application and one state owner

```text
packaged CLI or engine.py
    Uvicorn TCP, one FastAPI application and ASGI lifespan
        listener, host or owner, limits, origin and route checks
            launcher, identity, settings, saves and static files
            runtime routes → catalog, approvals, leases → child
            session proxy → HTTPX → authorized loopback child
            /api/mcp → bearer scope → built-in or approved app tool
documented external deployment
    browser HTTPS → nginx → loopback application
    separate client-certificate role → nginx MCP location → same application
```

* `pyproject.toml` and `app_engine/__main__.py` install the engine,
  manifest and player entry points. Python 3.10 or later is required.
  The direct dependency floors were FastAPI 0.110, Starlette 0.49.1,
  Uvicorn 0.27, HTTPX 0.27 and cryptography 46. Use the locked versions
  from the measured environment for comparisons.
* At lines 1743–1762, `engine.py` checks the permitted bind, then runs
  Uvicorn on 127.0.0.1 port 8770 by default. It conditionally trusts
  forwarded information from loopback and sets a three-second graceful
  shutdown timeout. That call does not configure QUIC or terminate TLS.
* The FastAPI lifespan at line 263 handles existing save migration,
  public startup and audit, starts the runtime and optional status
  probe, then closes the probe and runtime at exit. Reproduction uses
  disposable state. Do not run initialization against deployed data.
  `runtime.py` line 259 configures sources and catalog, recovers
  launch state and starts eligible targets that need no approval.
  `lifecycle.py` owns process watchers, output readers, idle timers
  and shutdown. Starting two applications to support two transports
  would risk duplicating those owners.
* Middleware registration at lines 299–322 leads to outer MIME and
  listener checks, then a local host gate or public CORS and owner
  checks, request limits and the app-origin gate. The original body
  timeout default was ten seconds and the proxy limit 8 MiB. Scope
  addresses, authority, origin and duplicate header handling affect
  authorization. A forwarding header alone cannot identify the caller.

## Follow an application request

1. The launcher resolves an installed or local application. Inspect
   `engine.py` line 444, `manifest.py` lines 849–889 and
   `catalog.py` line 157. A directory's `app.json` selects version 1
   by default or explicitly requests version 2. The parser rejects
   unsupported versions. Static entry content, target and runtime
   definitions and review state determine activation. Local applications
   take precedence. Published catalog snapshots are immutable.
2. The launcher opens a target through authenticated runtime routes.
   Preview determines whether the launch fingerprint requires approval.
   A launch is created or reused, a lease retained and a scoped session
   issued. The iframe or app request must satisfy the current origin,
   principal and grant checks. A launch ID grants no authority by itself.
3. Static paths use the authorized root and file or range handling.
   For a managed request, `routes.py` line 421 hands the request to
   `gateway.py` line 259. The gateway selects the authorized target,
   filters credentials and hop headers, preserves applicable repeated
   headers, and streams the body into HTTPX. A response-start deadline
   covers opening the upstream. The ASGI streaming response consumes
   the upstream incrementally. The proxy's finalizer closes it on
   completion or early termination. Session and process lifetimes
   remain separate from this one request.
4. A legacy forwarding path also exists and buffers data. The chat
   and model pull endpoints in `engine.py` lines 884 and 1020 use SSE.
   The gateway exposes a WebSocket endpoint resolver but rejects a
   generic HTTP upgrade without a bidirectional adapter. A successful
   SSE request proves nothing about WebSocket or MCP event support.

The original `app_engine/contracts.py`, catalog, launch policy and state
remain application responsibilities. See [permission handling](application-permissions.md)
for the later opt-in changes and the [ASGI boundary](asgi-boundary.md)
for what can move out of the HTTP provider.

## Follow an MCP write

In the documented public topology the dedicated nginx role validates
a client certificate before proxying the exact endpoint. The internal
assertion and loopback checks identify that hop. The application also
requires an MCP bearer. The original authentication function accepted
the configured general key or an explicitly scoped key. Only the
scoped branch returned an app and tool grant for filtering. Local-owner
mode has separate launcher-host and origin rules. `public_origin.py`
line 628 and `assistant.py`
lines 113 and 204–237 enforce these conditions. Authentication runs
before and after reading the bounded body, so an old grant does not
automatically survive the read. Dispatch checks the protocol header,
JSON-RPC request, admission slots and app or tool policy. A managed tool
uses approval and scoped session handling in `app_tools.py`, including
release on exit. The baseline serves finite JSON, accepts supported
notifications with 202 and returns 405 for authenticated GET and DELETE.
App SSE is a separate interface. The [standard MCP report](standard-mcp.md)
distinguishes the later version, discovery and execution checks.

## Security and persistence at the original revision

| Boundary | Evidence | Implication for the lab |
| --- | --- | --- |
| External TLS | `docs/deploy-vps.md` and the November security inventory describe nginx, separate client-certificate handling and TLS verification. The hybrid exchange observation in the security audit concerns a different service. | No transport-wide post-quantum guarantee could be inferred for standalone App Engine. Check every active leg, identity and effective negotiated group separately. |
| Outbound calls and signing | `outbound_tls.py` and `store_bridge.py` constrain credentials to configured origins. The provisioning script includes RSA identities. `publisher_trust.py` verifies Ed25519 signatures. | Outbound mTLS, artifact signatures and incoming TLS protect different operations. None establishes post-quantum authentication or encrypted storage. |
| Applications and the host | The Linux broker and isolated runner use authenticated local control, service units, restricted source and state access, and explicit network policy. Legacy application execution has a different trust boundary. | Inspect effective runner mode, process ownership, quotas and egress on the specific OS. Python checks alone cannot isolate arbitrary untrusted code. |
| Durable data and secrets | Owner and player authorization, app saves, launch records, local credentials and public audit records have distinct lifetimes. Browser and tool saves share scoped files with atomic updates. The original public startup code could print bootstrap information and app names. | Keep disposable fixtures independent of operator state. Protect logs and credential injection. The [redaction investigation](diagnostic-redaction.md) records separate fixes and their limits. No backup restore or at-rest guarantee was demonstrated by this review. |

## What had to stay compatible

The listener and host gates depend on ASGI peer and server information.
FastAPI dependencies, middleware, validation, exception mapping and
streaming responses are coupled to HTTP request semantics. TCP connection
close on a body limit cannot simply terminate unrelated multiplexed
streams. HTTPX response closure, cancellation, session ownership and
process cleanup need distinct tests. The catalog, app contracts and
approval decisions have no reason to depend on a QUIC stream ID.

The original CI definition covers Linux, Windows and Intel macOS with
Python 3.10–3.13 and a Linux Chromium launcher fixture. The repository
also supplied gateway streaming tests, request-limit tests and a
conditional local nginx mTLS exercise. The engine's model benchmark
measures a different path. Source coverage alone cannot establish
concurrency, latency or resource use. The [HTTP/1.1](http1-baseline.md),
[managed](managed-http1-baseline.md) and [resource and TLS](resource-tls-baseline.md)
baselines supply those measurements and their missing cases.

## Recheck the inventory

Run from a standalone clone with the original commit. This reads Git
objects without starting a service or changing the checkout.

```sh
python3 -IB - <<'PY'
import hashlib, json, subprocess
from pathlib import Path
index = json.loads(Path("docs/transport/original-architecture.v1.json").read_bytes())
rev = index["revision"]
assert rev == "1d0b1a9e606b6025f9ea930b3b681e81ec1ea445"
for name, source in index["files"].items():
    raw = subprocess.check_output(["git", "show", f"{rev}:{name}"])
    assert hashlib.sha256(raw).hexdigest() == source["sha256"], name
    assert all(1 <= n <= len(raw.splitlines()) for n in source["lines"]), name
print(len(index["files"]), "files matched")
PY
```
