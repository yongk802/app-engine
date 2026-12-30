# External chat and app control

Open **Chat** at the right edge of the standalone launcher. Enter your chat
service's web page URL and select **Connect**. The page must permit embedding.
Sign in inside it as usual, or use **Open chat in new tab** if it blocks frames.
This is separate from per-app local tutors and multiplayer server chat.

Expand **Connection settings**, select **Generate key**, and copy the displayed
MCP endpoint and key into your chat harness's MCP server configuration:

```json
{
  "url": "http://127.0.0.1:8770/api/mcp",
  "headers": {"Authorization": "Bearer <your-generated-key>"}
}
```

The exact configuration format depends on the harness. It needs Streamable HTTP
MCP client support and a model that can call tools. A model endpoint alone is not
a chat page or an MCP client. App-engine does not run a model or agent loop for
this panel. The harness discovers tools and decides which calls to make.

The key controls the owner's installed apps, including writes. It is displayed
once; **Rotate key** replaces it and **Revoke key** disables it. Only its hash is
saved in `APP_ENGINE_STATE_DIR/.assistant/settings.json`. App-engine never sends
the key to the iframe, through its URL or through browser messages. Configure it
in the harness explicitly. Revocation blocks new requests; it cannot undo an
app action already dispatched.

For a narrower client, the owner can issue a scoped key with
`POST /api/assistant/scoped-keys` and JSON such as
`{"name":"notes reader","apps":["notes"],"tools":["apps_list","apps_read_state"]}`.
The response shows the bearer key once. `GET /api/assistant/scoped-keys` lists
names, IDs and grants without keys; `DELETE /api/assistant/scoped-keys/{id}`
revokes one. These are owner-only launcher routes. Scoped keys are stored only
as hashes in `.assistant/scoped-keys.json`; the owner-wide key remains supported.
A scoped client sees only granted tools and app entries. Each tool call checks
both its exact name and target app, including writes. For direct app-to-app
backend calls, the app still needs its own authentication and network grant.

To show a tool without authorizing a call, supply a separate discovery list.
For example, an owner can issue a catalog-only key with this JSON body.

```json
{"name":"notes catalog","apps":["notes"],"tools":[],"discover_tools":["apps_read_state"]}
```

`tools` grants execution. `discover_tools` controls listing and app metadata.
Omitting it retains the original behavior. A client authorized to read
cannot prepare a write without an explicit write grant. See the
[MCP compatibility and rollback guide](transport/standard-mcp.md).

The state tools use the same owner saves as the browser under
`APP_ENGINE_STATE_DIR/saves/owner/<app-id>.json`. They do not read engine control
files at the state-directory root. See the README's per-app state isolation
section for the automatic legacy-save migration and its exclusions.

The harness must be able to reach this engine. On another machine,
`127.0.0.1` means that machine, not yours: use an explicitly configured secure
port forward or run the harness locally. The endpoint validates its loopback
Host and any Origin header; a proxy must preserve the local engine authority.
No tunnel, public listener or firewall rule is created automatically.

In public-origin mode, MCP is available only through a separate mTLS gateway.
The owner can still generate and rotate its independent bearer key from the
launcher; the public browser listener must strip `X-App-Engine-MTLS-Proxy`.
The dedicated nginx gateway requires a trusted client certificate before it
forwards `/api/mcp`, overwrites the internal assertion header, clears cookies,
and forwards to the engine's loopback listener. Other gateway paths return 404.

Generate a private service CA and distinct client/server identities in a new
directory (use a new directory for each rotation):

```bash
bash scripts/setup-mtls.sh /secure/app-engine-mtls-v1 mcp.play.example.com store.example.com status.atrium.example.com
```

The command writes separate `engine/`, `atrium/`, `store/`, and
`mcp-gateway/` role directories (plus `atrium-status-gateway/` when requested).
Copy only the needed role directory to each service host and restrict it to
that service account. Keep the generated absolute directory path on each host,
or edit the paths in the generated nginx and JSON files after copying.
Install `mcp-gateway/nginx-app-engine-mcp.conf` under
nginx's `http` configuration and load `engine/app-engine-mcp.env` into app-engine.
Configure these settings before restarting the loopback engine:

```text
APP_ENGINE_MCP_URL=https://mcp.play.example.com/api/mcp
APP_ENGINE_OUTBOUND_MTLS_CONFIG=/secure/app-engine-mtls-v1/engine/outbound-mtls.json
```

`engine/app-engine-mcp.env` contains `APP_ENGINE_MCP_PROXY_SECRET`; keep it readable
only by the engine and nginx operators. The browser-facing nginx server must
set `proxy_set_header X-App-Engine-MTLS-Proxy "";`. Use the generated
`ca.crt`, `atrium-client.crt`, and `atrium-client.key` in Atrium's MCP HTTP
server configuration, along with the generated app-engine bearer key:

```json
{
  "url": "https://mcp.play.example.com/api/mcp",
  "headers": {"Authorization": "Bearer <generated-app-engine-key>"},
  "tls_ca_file": "/secure/app-engine-mtls-v1/atrium/ca.crt",
  "tls_cert_file": "/secure/app-engine-mtls-v1/atrium/atrium-client.crt",
  "tls_key_file": "/secure/app-engine-mtls-v1/atrium/atrium-client.key"
}
```

For app-store, run its `serve` command with `store/app-store.crt`,
`store/app-store.key`, and `store/ca.crt` in its TLS flags. Connect the store
using the exact HTTPS origin listed in `engine/outbound-mtls.json`; the engine sends its client certificate only
to that origin and verifies the server certificate against the private CA.
Set app-store's `--tls-client-cn app-engine-client` so Atrium's separate client
certificate cannot browse packages.
The optional fourth setup argument also generates
`atrium-status-gateway/nginx-atrium-status.conf` and adds Atrium's status origin
to `engine/outbound-mtls.json`. Install that server
block on the Atrium host, changing its loopback `proxy_pass` port if Atrium does
not listen on 8000. The engine polls `APP_ENGINE_ATRIUM_STATUS_URL` from
`app-engine-mcp.env` every 60 seconds over mTLS; the owner can inspect the last
result at `/api/app-engine/atrium-status` with the launcher capability.
The signing key is written to the separate `.ca-offline` directory. Move that
directory off the service host before installing any role directory.
Never install the whole staging directory on a service host. Rotation means generating a
new bundle, updating both services and clients, checking the new handshake,
then removing the old bundle.

## Memory and lifetime

The panel fetches settings only when opened and loads the external page only
when you select Connect. Collapse keeps the conversation alive; **Disconnect**
removes its iframe. App-open event polling stops while collapsed. No hidden
chat page loads when the engine starts.

Tool discovery reads the engine's catalog and small declarative files. It never
imports app code or starts app processes. Calls to a backend tool open only that
app, with a 60-second deadline and a 256 KB result limit, and release the gateway
lease afterward. The app's declared `idle_timeout_seconds` determines when its
managed process stops; set it to a positive value (for example 300) to reclaim
memory after idle use. Explicit autostart apps still follow their manifest.

## Available controls

- `apps_list`: installed apps and their declared tool names, including apps with
  no custom tools. It does not start them.
- `apps_open`: queue an open request to expanded launcher chat panels. At least
  one panel must have polled recently. Delivery is best effort and expires after
  60 seconds; a queued result is not confirmation the app opened. Multiple open
  owner panels can receive it. Process-plan approval still appears in the UI.
- `apps_read_state`: read the app's existing shared JSON save and its revision.
- `apps_write_state`: replace that save using the revision just read, refusing
  stale writes and payloads over 100 KB. Reload the app to see the saved change.
  Backend-specific databases are not this shared state. Prefer custom tools
  where the app provides them.

Apps do not gain arbitrary semantic controls merely by being installed.
Backend apps can declare their own actions; static apps get the shared controls
above. For example, a notes app can expose a typed `add_note` action that writes
its own database. No general shell or arbitrary URL request tool is exposed.

## Declaring app actions

Place `app-tools.json` beside `app.json`:

```json
{
  "schema_version": 1,
  "tools": [{
    "name": "add_note",
    "description": "Add a note to this app's notebook.",
    "inputSchema": {
      "type": "object",
      "properties": {"text": {"type": "string", "maxLength": 10000}},
      "required": ["text"],
      "additionalProperties": false
    },
    "path": "/api/notes"
  }]
}
```

For app ID `notes`, MCP offers `app__notes__add_note`. A call sends its arguments
as a JSON POST to `/api/notes` on the app's default web target, which must have
an `entry_point` or managed process backend. The endpoint returns JSON. Paths
allow slash-separated letters, numbers, underscores and hyphens; absolute URLs,
query strings, fragments, encoded paths and traversal are refused. Normal engine
loopback restrictions apply to the app's backend. A managed process plan must
be approved through the launcher before a tool can start it; the tool cannot
grant that approval. Local approvals are forgotten when the engine restarts.

The declaration supports up to 32 tools and 256 KB per file. Each input is a
closed object schema. Supported schema keys: `type`, `properties`, `required`,
`additionalProperties` (false), `items`, `enum`, `description`, `minimum`,
`maximum`, `minLength`, `maxLength`, `minItems`, `maxItems`. Supported types:
object, array, string, integer, number, boolean and null. No `$ref` or schema
composition. Names and schemas are checked before offering tools; invalid
files are skipped. Discovery rereads declarations when tools are listed or
called. Installing apps through the store refreshes the catalog; externally
added directories require the engine catalog to be refreshed or restarted.

Tool errors report unavailable apps, stale state, required approval, malformed
arguments, backend failure or timeout. After an uncertain write failure, inspect
the app before retrying: disconnect or timeout does not undo an executed action.

The MCP adapter implements initialize, ping, tools/list (up to 100 tools
and 256 KiB per page) and tools/call for 2025-11-25, 2025-06-18 and
2025-03-26. It is stateless. Authenticated GET and DELETE return 405.
Accepted notifications return 202. Ordinary requests receive finite
JSON. Only March accepts batches, with up to eight messages per POST
and a finite event stream for replies.
