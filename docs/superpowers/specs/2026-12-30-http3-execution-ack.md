# Q-R01 public MCP acknowledgement loss

This is a predeclared functional subcase for the
[qualification matrix](../../transport/qualification-matrix.v1.json).
It exercises the [prepared save contract](../../transport/execution-recovery.md)
on one standalone engine event loop. No trial results are recorded here.
The default Go setting stays off and the release verdict stays blocked.

## Fixture and invocation

Use a clean standalone macOS ARM64 or Linux ARM64/x86-64 lab checkout, a
non-root user, CPython 3.15 with group selection and the TLS observation API,
the locked engine requirements, nginx with hybrid TLS support, OpenSSL, Git
and the Go tools. Supply a clean, matching Go 1.27.2 edge binary with
quic-go v0.67.0. Capture stdout outside the checkout.

```sh
nice -n 18 .venv/bin/python -B scripts/verify_execution_ack.py --edge "$EDGE"
```

Only the disposable fixture generates keys and certificates. Two distinct
scoped credentials have the same read and write grants on two synthetic
static apps. No backend approval, managed app launch or persistent credential
is needed. The standard public-role lab starts its supervised Go edge and
dedicated nginx MCP gateway on numeric loopback. Every MCP call uses a new
certificate-verified HTTP/1.1 connection, the machine compatibility profile
(TLS 1.3, X25519), and the stateless 2025-11-25 tool endpoint. The private
gateway listener verifies its pinned mTLS peer and requires X25519MLKEM768.
Both hops reject resumed observations. The Go edge sends one startup probe
to its own backend. The MCP traffic goes through nginx.
Preflight checks the TLS observation APIs, group selection on Python client
and server contexts, the nginx HTTP SSL module and the OpenSSL CLI. Actual
negotiation still requires the live fixture.

Only this temporary nginx configuration disables request buffering, so two
incomplete bodies can reach the private listener together. The existing
private TLS observer records entry and response start. A CPython profile
callback in that fixture's engine thread counts successful returns from
`os.replace` in `AppSaveStore._publish`. It appends one byte per replacement
and saturates at three, which already fails every schedule. This catches
a duplicate replacement even with identical contents. The verifier also
checks the exact saved bytes, absence of any other owner save, and the
engine's correlated preparation, decision and reuse diagnostics. No runtime
source or save operation is replaced.

## Frozen schedule

Run once, in order, with no retry except the single lost-reply recovery.
All times are relative to one monotonic nanosecond clock started at fixture
readiness. Do not discard a failure or repeat until a preferred race wins.

| Step | Action and required observation | Total successful replacements |
| --- | --- | --- |
| Prepare | Read the absent state and reserve a version 1 write for 300 seconds. | 0 |
| Controls | Submit the real write with no machine certificate, wrong machine role and missing bearer. Require HTTP 400, 403 and 401 respectively. The first two never reach the private listener. An equally granted second credential cannot write or cancel the reservation. The original credential cannot transfer it to the second app. Require the precise unknown-outcome tool error on those three attempts. | 0 |
| Drop | Submit the authorized write. Wait for the independent publication marker, exact file bytes and private HTTP 200 response start. Close the actual client connection without reading any HTTP response. | 1 |
| Recover | Open a fresh authenticated connection with a different local endpoint. Repeat the exact request bytes once. Require the original execution handle, version, resulting revision, committed outcome and saved flag. Bracket the unread close with timestamps and count from immediately before closing to verified recovery. Require a positive interval of at most two seconds. | 1 |
| Scope and late cancellation | Deny the second credential access to the receipt. Require the owner's cancellation to return the committed result. | 1 |
| Contend | Prepare a new execution at the current revision with the same proposed bytes. Send the write and cancellation on two connections, withholding one final byte of each. Observe both private entries with neither response started. Release write then cancellation tails before reading either reply. | 1 before release |
| Resolve | Accept two committed replies and one new replacement, or a cancelled, unsaved cancellation paired with an explicit cancelled-before-publication write error and no new replacement. Any other pairing fails. | 2 or 1 respectively |
| Read and retire | Verify state through MCP and on disk. Stop nginx, engine and supervised edge. Recheck counters, 13 gateway exchanges, one readiness probe, distinct correlated ledger decisions and zero active exchanges. Verify both process groups gone, four TCP listeners refused, UDP rebind and disposable directory removal within ten seconds of shutdown request. | unchanged |

Every timestamp must be positive and strictly later than its predecessor.
Use the different transmitted body lengths to bind each race request to
its engine trace. The decision event must belong to the winning operation
and the reuse event to the other, regardless of response order. Require
matching Go resource and diagnostic reports with zero external exchanges,
connections and busy buffers, plus no engine recovery or incomplete launches.

The 15 client calls use four-second socket timeouts. Private observation
barriers each have three seconds. Startup readiness has 15 seconds. The
engine and nginx use separate owned process groups and bounded cleanup on
failure or interruption. The fixture emits a bounded JSON receipt with
fixed labels, counts, timings, source revision, edge digest and tool versions.
Raw messages, credentials, execution or transport handles, app data, hashes
of saves, endpoints, paths and logs stay out. Unresolved attempts report an
unknown outcome and cannot pass. A missing prerequisite blocks the trial.

## Interpretation

An unread close models lost delivery to the caller. The underlying TLS or
kernel buffers may have received the response. The two partial uploads
establish concurrent admission, while the engine serializes publication.
One legal race winner suffices. The counter covers this process's synchronous
owner save path only. This subcase makes no claim about remote network loss,
executor restart, external effects, managed children, Linux enforce policy,
Q-R02 cancellation percentiles, or qualification of an entire deployment.
The coordinator must bind this evidence to the corresponding run manifest.
