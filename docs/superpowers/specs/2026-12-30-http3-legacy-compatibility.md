# Q-F01 private launcher compatibility trial

This supporting trial covers the [launcher workflow](../../transport/qualification-plan.md#launcher-http-and-mcp-q-f01q-f04).
The existing browser workflow, other platforms and public MCP qualification
remain separate. Go stays off by default and release stays blocked.

## Inputs

Use a fresh unprivileged macOS or Linux ARM64 lab with locked CPython 3.15.2,
hybrid TLS, a reviewed Go edge from this revision, nginx on PATH and a curl
with H2 and H3. Keep the inputs and stdout capture outside the source tree.
No installation, host mapping changes or external connectivity are needed.

```sh
nice -n 18 "$PYTHON" -B scripts/verify_transport_legacy.py --edge "$EDGE" --curl "$CURL"
```

Use absolute tool paths. For a staged source tree add `--manifest "$MANIFEST"`
using the [switch rehearsal](2026-12-30-http3-switch.md) input format and
the same operator checks of source, installed dependencies and binaries.
A checkout requires a clean matching Git and embedded edge revision. Check
the input identities before and after the run. Record source revision, lock
and executable hashes. A wrapper digest covers the wrapper alone.

## Frozen order and acceptance

Start with one new private directory. Use exactly four fresh standalone
engines on the same synthetic authority and saved state, in this order.

| Front end | Client | Required decision |
| --- | --- | --- |
| Conventional nginx TLS 1.3 | H1 | Sign in the owner, invite and enroll a player for only the managed app. Require an unapproved open to return 409, validate the shared target and exact preview fingerprint, refuse player approval and approve from the owner launcher. |
| Strict Go TLS 1.3 | H1, then H2, then H3-only in separate generations | The same cookies and standing approval work after each restart. The previous managed lease returns 404. Join every user exchange to engine and edge diagnostics with the requested frontend ALPN and X25519MLKEM768 on both hops. |

Go sends one private startup GET to `/api/engine` before accepting frontend
requests. Require 33 engine completions at the edge ingress, one metadata
request and all 32 subsequent user exchanges correlated by request ID.
Conventional readiness adds no HTTP request. Verify HTTP/1.1 at Uvicorn.
Following the [private hop policy](../../transport/http3-private-policy.md),
count each negotiated private `http/1.1` and each explicitly absent ALPN
separately. Never infer ALPN from HTTP. An absent TLS record fails the check.

Bind only `127.0.0.1` and pin all HTTPS names to it. Require verified leaf
names, protocol, peer, status and response bytes. Use the public-mode
subdomain layout solely inside this fixture. Conventional nginx strips MCP
assertions and refuses the MCP path. The combined Go profile has its required
dedicated private mTLS backhaul with a throwaway client pin. No MCP gateway
is started and no MCP credential is used for access.

For every generation verify owner and player launcher roles, declared app
metadata and isolated URL capabilities. Verify exact HTML and binary download,
deny launcher-host static access and deny player access to the ungranted app.
Require distinct leases for a shared observed child, wrong principal 404,
wrong Origin 403, and absent or mismatched save capability 403. Read distinct
prior saves for both roles (initially empty), write new values, close and
reopen each lease with a sibling alive and read both saves back. Upload
1,048,576 deterministic bytes per role and check the complete count and
SHA-256 returned by the managed child. No retry or protocol fallback counts.

The locked CI install uses minimal Uvicorn without `websockets` or `wsproto`.
Forward one ordinary H1 WebSocket upgrade to the authorized conventional
managed HTTP route and require its 400 `websocket_route_required` refusal.
The host-owned target lookup in `app_engine/gateway.py` supplies no
standalone WebSocket service. No extra adapter, successful upgrade, H3
upgrade or separate multiplayer behavior is claimed.

Use bounded requests and the switch fixture's single-child lock, watchdog
and owned process groups. Include every known listener, child and engine
in cleanup even on failure. Require lifecycle completion, an empty ledger,
TCP refusal, re-bindable frontend UDP, cleanup within ten seconds per
generation and removal of the temporary tree. Record each TCP check in
inventory order (frontend, separate MCP listener when present, engine
backend, managed child) and check frontend UDP even after a TCP error.
An uncertain cleanup fails.
Only bounded fixed fields and aggregate digests leave the trial. No receipt
contains cookies, account data, app handles, request IDs, paths or raw logs.
