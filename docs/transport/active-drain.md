# Q-R03 active finite-stream drain

This is the pre-run plan for the graceful shutdown subcase in
[Q-R03](qualification-plan.md#recovery-interop-and-rollback). The
[frozen limits](acceptance-gates.md#security-compatibility-and-recovery)
apply to one shutdown request per fresh standalone engine. Go stays off
by default. The verifier selects it explicitly for three profiles.

## Schedule

Run once in this order on private IPv4 loopback. Each profile uses
a new temporary home, state, fixture, process groups and listener ports.

| Profile | Ingress | Measured client |
|---|---|---|
| `direct` | Conventional Uvicorn | HTTP/1.1 |
| `asgi` | Conventional Uvicorn with the ASGI adapter | HTTP/1.1 |
| `edge-h1` | Supervised Go edge | HTTPS HTTP/1.1 |
| `edge-h2` | Supervised Go edge | HTTPS HTTP/2 |
| `edge-h3` | Supervised Go edge | HTTPS HTTP/3 only |

1. Use the trusted managed benchmark fixture in local legacy process
   mode. Before approval redirect the synthetic child's stderr to a
   private file for Uvicorn lifecycle evidence. Keep the original
   server source. Verify denial, preview, approval, one session and a
   healthy managed child. Match the engine and child start times against
   the launch ledger. Confirm direct children and process groups.
2. Start one uncached curl request on the managed session proxy.
   Use the existing resource fixture's 24 SSE events with 8,192 bytes
   of payload each, 40 ms apart. Require the exact initial HTTP version,
   200 status, SSE media type and first complete frame including both
   terminating newlines. Use a separate authorized HTTP/1.1 request to
   confirm that the same fixture probe is streaming with 1–23 emitted
   events. Hold the session open.
3. Start the monotonic clock immediately before sending SIGTERM to
   the engine alone. Require that the signal returns before the earliest
   scheduled completion, 920 ms after starting the client. This second
   guard rejects a buffered or stale observation. Do not retry.
4. Verify all event bytes in sequence, the exact event count, EOF,
   client protocol, certificate verification where applicable and a
   successful curl exit. Match the full byte count to a single successful
   ASGI exchange. For Go require its request ID to match the edge's
   normal shutdown record with the selected protocol and ALPN, verified
   TLS 1.3 hybrid parameters on both hops and successful delivery.
   Record only the validated version, cipher, group, ALPN and resumption
   fields for each TLS hop.
5. Require client completion, engine exit and both process groups gone
   by **5 seconds** from that same trigger. Group disappearance includes
   the supervised Go child. Record the conservative time at which all
   conditions were observed. Poll at most 10 ms apart when scheduled.
   Verify both Uvicorn startup and shutdown sequences and the paired
   managed lifecycle. Conventional Uvicorn can re-raise SIGTERM after
   restoring signal handlers. Accept exit 0 or that signal only with
   completed shutdown evidence. The Go supervisor must exit 0. The
   managed child and edge are reaped by the engine. The verifier checks
   their shutdown records and disappearance without claiming individual
   OS exit codes for grandchildren.
6. By **10 seconds** from the trigger require no active exchanges,
   incomplete launches, process ledger, recovery attempts or outstanding
   edge response buffers. Require explicit connection refusal at the
   frontend, managed child and applicable private backhaul TCP ports.
   The kernel may retain TIME_WAIT after listener exit. Also rebind the
   Go UDP port. Remove the temporary fixture before measuring
   the end of cleanup. Forced termination or recovery cannot earn a pass.

## Running and retaining evidence

Use a clean standalone checkout on the declared macOS or Linux lab host,
its hybrid-capable Python environment with the locked dependencies,
`ps` and `pgrep`, the matching clean pinned Go edge build, and a verified
HTTP/2 and HTTP/3 curl. Provide absolute paths and save stdout in the
private evidence area outside the checkout.

```sh
nice -n 18 "$lab_python" -B scripts/verify_transport_drain.py \
    --edge "$edge" --curl "$curl" > "$receipt"
```

Only the fresh local CA is trusted for the HTTPS fixture. Curl receives
the disposable URL through stdin with proxy use disabled. Raw logs,
session identifiers, PIDs, certificates and payloads stay out of the
receipt. The verifier rejects oversized or sensitive logs. A handled
interruption retains earlier profile results and marks the active attempt
failed. Later profiles remain untested. Keep every failed or blocked
receipt. A changed source or binary invalidates the run.

Failure cleanup defers further interrupts during process reaping. Once
the supervisor exits, the verifier checks its group for a lingering Go
child without sending a termination signal to a potentially recycled
group. It attempts managed recovery only after confirming owner exit.
If ownership or exit remains uncertain, it preserves the validated
ledger privately for recovery. The receipt records cleanup uncertainty
separately from the original failure. These additional checks cannot
extend the measured deadlines or convert a failure to a pass.

The receipt records observed offsets in nanoseconds relative to the signal
request, the workload, build identities and resource checks. Join it to the
declared host and lane in the qualification manifest. Only the designated
reference lane can establish reference timing. This covers one synthetic
managed fixture. Link restoration, child or transport failure, execution
restart, other platforms and full R03 remain separate checks.

## Active drain on macOS ARM64

The [live run](../../benchmarks/results/2026-12-30-readiness/drain-macos-d7abe45.json) at
`d7abe4573decf9252bfbd5136d10b9a64a609834` completed the declared five
profiles in order. Each delivered the same 197,462 bytes, with one complete
event before the signal and 23 afterwards. The managed process and engine
exited. All ledgers and owned process groups were empty. All three Go runs
released both transports and their private backhaul. See also the
[34 offline regression checks](../../benchmarks/results/2026-12-30-readiness/drain-tests-d7abe45.json).

| Profile | Drain, seconds | Cleanup, seconds | Launcher exit |
|---|---:|---:|---:|
| Direct | 1.181 | 1.184 | −15 |
| ASGI | 1.241 | 1.243 | −15 |
| Edge H1 | 1.507 | 1.511 | 0 |
| Edge H2 | 1.552 | 1.560 | 0 |
| Edge H3 | 1.352 | 1.355 | 0 |

Both Uvicorn profiles re-raised SIGTERM after completing lifespan shutdown
as allowed in the frozen procedure. The supervisor returned zero for each
edge trial. Times include overlapping work and share the same start.
The host was shared with an independent lab workload. This is one
functional smoke per profile, with observed times below both limits.
