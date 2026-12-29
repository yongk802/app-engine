# Concurrent MCP gateway queue study

Continue atrium-yzhv0r.15 from the [discovery study](../../transport/http3-mcp-p04.md).
Use only disposable four-CPU Apple Silicon Linux guests with loopback as
the sole interface. Reuse the same pinned root, trust chain, dedicated
mTLS gateway, private hybrid policy, single engine, CPU masks, limits and
0.5% injected QUIC loss in each direction. No application, edge,
deployment or [gate](../../transport/acceptance-gates.v1.json) changes.

## What counts as simultaneous

A namespace sweep takes longer than many TLS queue transitions. Repeating
it more often cannot recover the state of one request. Keep both existing
readers and their verdicts. Add an opt-in dynamic module, built against the
matching Debian nginx headers, to observe the installed nginx worker while
it owns request and response filter buffers. Record active memory and file
ranges separately. Record the nginx TLS output buffer, OpenSSL application
plaintext ready for reading, its pending-data indicator, and the two BIO
queries. Report only the quantities actually exposed. Socket BIO queries
can return zero on unsupported operations. Exclude them from the positive
TLS test.

Bracket the local reading with repeated TCP queue and TCP_INFO readings
on that connection. Also observe both gateway legs during upstream response
processing when available. Count positive nginx memory, positive plaintext
pending or nginx TLS staging and positive unread or unsent TCP bytes on the
**same leg and callback**. Require stable, established readings and consistent
TCP not-sent counts. Exclude ACK-only bytes. Keep changing, absent and error
samples distinct. Reconcile input, response and close callbacks to the
sequential successful discovery calls. Exclude preflight, warm-up and
boundary-crossing samples from measured windows. Preserve adverse evidence.

On the private engine, additionally observe pending MCP TLS at transitions
using socket-specific direct, exact kernel and repeated direct checks
bracketed by the managed ledger. Keep simultaneous charged managed payload,
engine TLS and private socket occupancy separate from gateway evidence.
Never infer simultaneity by adding independent peaks or merging different
callbacks. No delays, scheduling barriers, TLS alterations or packet
interception. The worker cannot read the private engine ledger. Limit event
counts and bytes, reject loss or corrupt data, and export only numbers and
fixed labels. No headers, bodies, socket identities, secrets or key logs.

## Matched profiles

Use the existing private optimized fixed periodic and concurrent discovery
flags throughout. Require 22 calls in 2+20 s preflights and 2,100 calls in
300+1,800 s sustained trials. Keep a single authenticated read-only
`tools/list` per second, three protocol versions, 750 ms deadline and no
retries. Compare four profiles in this order in each phase.

| Profile | Gateway and engine event readers | Request shape |
| --- | --- | --- |
| ordinary | off | Original |
| observed | on | Original |
| padded-observed | on | Every fourth request padded to 144 KiB |
| padded | off | Same padded profile |

Padding uses permitted trailing JSON whitespace, below the engine parser's
160 KiB limit. The larger profile deliberately spans multiple TLS records
and exercises nginx request buffering. It is diagnostic. Report each
request class and each profile separately. The within-profile controls
measure instrumentation cost. Keep failed attempts. A scheduling miss
or missing exact sample warrants one consecutive identical repeat in
that arm. Do not pool attempts. Stop on a security divergence or an
unexplained functional or instrumentation failure before a longer trial.
Version a corrected harness and preserve its predecessors if needed.

## Decision

Apply the existing capacity, delivery, timing, provider, cancellation,
memory, release, fixed and original periodic checks to every applicable
guest. Replay all phase offsets of the fixed reader, including the
nominal 487 ms interval and 81.167 ms subset. Compare widened and narrow
brackets at identical instants. This sensitivity analysis cannot change
the original result.

Require bounded complete accounting, one-to-one successful call evidence,
correct body sizes, no inconsistent stable readings and no measured
queue counterexample. Count per-window positive overlaps without assuming
small bodies create them. Require at least one positive same-leg gateway
overlap per measured window of the instrumented larger profile for that
claim. Record missing private overlaps independently. Preserve all
earlier blockers and distinguish live exposure from an allocation proof.
Omitting the options restores the prior lab. The ordinary server remains
unchanged and Go stays off by default.

## Pilot amendment before any sustained run

Keep the first three short guests at `3bf327c` as pilot evidence. Every
large request returned HTTP 500 after the first 8 KiB. The installed
nginx reproduced a permission denial when its unprivileged worker needed
to traverse the private directory. For the two larger profiles only, move
the body spool onto the guest's existing nginx tmpfs in its own mode 0700
worker directory. Verify the root stays private, the worker is unprivileged
and no files remain. Do not change the limits, buffering or chain of trust.

The failed pilot also missed a transition between two 24-byte TLS states.
A local close control reproduced ENOTCONN and a kernel lookup falling back
to the local listener. Preserve a missing middle reading as a race only for
these cases when the closing direct read confirms TCP left ESTABLISHED.
Give it no simultaneous credit. Other observer errors invalidate coverage.
Restart all four short trials on one clean revision. Keep all failed
attempts separate from the corrected comparison.
