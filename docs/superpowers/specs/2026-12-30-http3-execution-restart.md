# Q-R03 private execution restart trial

Plan fixed before measurement, 2026-12-30. This is one macOS ARM64 loopback
subcase. Go stays default-off. Release stays BLOCKED. No change to R03, the
frozen inputs, application code or the separate finite-stream drain trial.

## Preconditions and containment

Run once as the unprivileged lab owner from a clean matching source build with
the same hybrid Python, Go lab edge and independent H2/H3 curl as the drain
trial. Use the drain preflight before and after measurement. Use only private
temporary state, synthetic data, one locally trusted certificate, loopback TLS
and a disposable v2 legacy fixture. Disable advertising. Require fresh approval
in each engine. Record no credentials, paths, process or execution identifiers,
request contents or logs in the receipt. The test harness alone owns its
subprocesses. A response PID cannot authorize a signal.

## Ordered timeline and acceptance

1. Start a supervised Go edge, an engine and one approved synthetic managed
   child. Check the process ledger and group ownership. Issue one scoped
   read/write grant and check it over verified H3. Send one synthetic POST on
   verified HTTPS/1.1. Only the disposable fixture can record that operation
   and exit itself before responding. Require one 502 unknown-outcome reply,
   one replacement, the original child group gone, stale session refusal
   (409) and fresh authorized health on a distinct child for the same launch.
2. Send a second POST to that replacement. After it records the second effect,
   a private launcher stops and waits for its own still-live Go subprocess.
   Require a lost response, witnessed abrupt Go exit, nonzero supervisor exit,
   execution lifespan shutdown and release of all old resources. Restart at
   the same origin. Require a new authorized H3 read and refusal of the old
   session. Check the two effects in order, one apiece. Never retry either POST.
3. On that new engine prepare and commit one synthetic v1 state write over H3.
   Observe an orderly supervisor shutdown with an active lease. Start a third
   engine at the same origin with the same state. Require a fresh authorized H3
   read of the saved revision and value, old session refusal, and exactly one
   retry using the original prepared identifier. Require an explicit unknown
   outcome with unchanged revision, bytes, file identity and modification time.
   Independently verify the committed revision against SHA-256 of the saved bytes.
   Revoke the grant, confirm H3 denial (401), and stop the final generation.

Use monotonic nanoseconds. For each interruption start at POST dispatch or
shutdown request. Require the retired resources gone within 10 s, including
old group absence, empty managed ledger and released TCP/UDP listeners on
engine exit. Require orderly generation exits within 5 s. Start the reconnect
clock at the first observed replacement readiness or new edge readiness and
require a successful fresh authorized response within 2 s. Report readiness
and recovery offsets separately so startup and downtime remain visible.
Bound startup to 15 s per engine, interaction work to 30 s per generation
and final resource release including private directory removal to 10 s.
Require exactly two recorded POST effects and one unchanged save at the end.
Any missing observation, unexpected response, excess time, changed input or
cleanup uncertainty precludes PASS. Attempt verified owned cleanup on failure.
Never infer completion of unobserved work or extend this result to a durable
cross-restart exactly-once guarantee, a host reboot or a public route.

## Reproduction

```sh
nice -n 18 .venv/bin/python -B -m pytest -q -o asyncio_default_fixture_loop_scope=function --tb=short tests/test_execution_restart_receipt.py
nice -n 18 .venv/bin/python -B scripts/verify_execution_restart.py --edge "$EDGE" --curl "$CURL"
```

The first command is offline. The second is reserved for the separate managed
lab window after review. Retain the bounded receipt alongside the operator's
build provenance. A failed or blocked run remains evidence of that attempt.
On failure, `partial` can contain completed durations and observed emergency
cleanup flags, including whether recovery preserved a private process ledger.
These observations confer no success credit. Missing fields are unobserved.
