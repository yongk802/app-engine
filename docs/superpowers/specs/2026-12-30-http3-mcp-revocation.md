# Q-S03 live owner revocation on the public MCP lab role

This is a separate [Q-S03](../../transport/qualification-plan.md#identity-isolation-and-tls-q-s01q-s06)
case for a **new** tool call after an acknowledged revocation. It preserves
the version-specific [standard MCP transcript](../../transport/standard-mcp.md)
and measures only MCP 2025-11-25 in this case. No restart or offline key edit
occurs during the trial. The case gives no credit for an in-flight request,
recall of a committed effect, durable recovery, or a different platform.

## Fixed sequence

Use one private origin, one App Engine state owner, the ordinary dedicated
nginx mTLS gateway, and the existing loopback tool that counts POSTs before
validating their contents. Keep nginx request buffering unchanged. The
disposable owner signs in over verified HTTP/3, checks the launcher role and
approves the exact synthetic backend fingerprint. Through that same launcher
the owner issues three separate grants for the notes app. Two can discover
and invoke the same tool. One can only discover it. Check the exact inventory.

| Public-role operation in order | Required observation | Cumulative tool POSTs |
| --- | --- | ---: |
| Missing or wrong machine identity, then missing bearer | HTTP 400, 403, 401. Only the last reaches the engine. | 0 |
| Discovery-only key lists the tool, then requests ordinary and model-directed calls | One visible tool, both calls denied in MCP | 0 |
| Writer and sibling each call the tool once | Distinct HTTP 200 responses and matching counts | 2 |
| Owner deletes the writer through HTTP/3 | HTTP 204, sibling and discovery keys still listed | 2 |
| Same machine certificate, same writer bearer and fresh tool request ID | HTTP 401 on the dedicated gateway and private hop | 2 |
| Same machine certificate and existing sibling bearer | HTTP 200 with count three | 3 |

Require ten paired owner HTTP/3 observations, one private readiness GET
and eight authenticated gateway-hop TLS observations in order. The outer
machine connection uses TLS 1.3 with X25519 and client authentication.
The owner and private hops use X25519MLKEM768. Check termination of both
owned process groups, all five TCP listeners, UDP release, zero unfinished
work and the final independent POST count. Require cleanup within ten
seconds including removal of disposable state. Release remains blocked.

## Reproduction

Use an unprivileged clean standalone macOS or Linux checkout, its locked
CPython 3.15 environment, matching clean Go 1.27.5 edge, OpenSSL, nginx
and HTTP/3 curl 8.23.0. Pass absolute paths. Keep the redacted JSON result
outside the checkout. Only the operator runs the live step.

```sh
umask 077
set -C
nice -n 18 "$SERVER_315/bin/python" -B scripts/verify_mcp_revocation.py \
  --edge "$EDGE" --curl "$CURL" > "$OUT/mcp-revocation.json"
```

Require exit zero and a complete PASS receipt. Missing setup is BLOCKED.
Retain a failing stage or an incomplete attempt separately. Never export
the temporary state, raw replies, logs, certificates or cookies.
