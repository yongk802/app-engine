# Execution recovery and cancellation

The standalone engine supports **one authorized save attempt per prepared
execution ID**. This covers the built-in MCP tool `apps_write_state` on a
single engine event loop. It gives a caller that lost an acknowledgement a
way to retrieve the original outcome without performing the write again.
There is no exactly-once guarantee across processes or external effects.
The conventional path and the optional ASGI adapter share this behavior.
The Go lab stays off by default.

See the [December 30 recovery evidence](http3-recovery-evidence.md) for
lost acknowledgements, concurrent cancellation, child and edge failures,
engine restart, measured deadlines and the remaining qualification gaps.

## Preparing, committing and cancelling a write

1. Authenticate on each MCP request. Use `tools/call` with
   `name: apps_read_state` and the following arguments.

   ```json
   {"app_id":"notes","prepare_write":true,"execution_version":1}
   ```

   The caller needs both state tool grants for that app. The result includes
   the current state and revision plus `execution_id`, `execution_version`
   and `expires_in_seconds`. Preparing reserves space without changing the save.
2. Send `apps_write_state` with the same credential, app, ID and source revision.
   Substitute the values from the read for the angle-bracketed placeholders.

   ```json
   {"app_id":"notes","revision":"<read revision>","execution_id":"<issued ID>","execution_version":1,"state":{"note":"hello"}}
   ```

   A successful receipt contains the ID, version, `outcome: committed`,
   `saved: true` and the resulting revision. Preserve all arguments,
   including object key order. The fingerprint covers the bytes the engine
   serializes for the save. The JSON-RPC request ID may change.
3. On a lost reply, make at most one client retry with the original arguments
   inside the reservation lifetime. The server does zero automatic redispatches.
   A committed receipt describes the original save even after a later edit.
   If the outcome is unknown, inspect the current state and reconcile before
   deciding on a new operation. **Never remove an ID to get a retry through.**
4. To cancel, send those write arguments with `cancel_execution: true`.
   Cancellation that wins before publication returns `outcome: cancelled` and
   `saved: false`. A later write under that ID is refused. If publication
   already won, cancellation returns the committed receipt. Once the synchronous
   save begins, an external cancellation cannot roll it back.

The [MCP adapter](../../app_engine/assistant.py) rechecks credentials after
reading the body and enforces the app and tool grant before receipt lookup.
The [tool schemas](../../app_engine/app_tools.py) advertise optional fields.
Version 1 is the default for prepared calls. Unknown versions, execution
options without a matching preparation, and conflicting revisions or state
are rejected. Ordinary reads and unprepared revision-checked writes retain
their old payloads. A plain write has no receipt recovery.

### Ownership and lifetime

The [receipt store](../../app_engine/execution_recovery.py) uses random 128-bit
IDs scoped to the credential generation, app and observed revision. Sharing
one credential shares its authority. A transport request ID, connection,
launch ID, JSON-RPC ID or HTTP idempotency header conveys no write authority.
Credentials are never stored in the receipt. The record retains an owner
alias, app ID, revision digests, monotonic deadline and outcome.

The limit is 16 unexpired reservations or receipts per credential and 256
per router. Admission refuses overflow, preserving existing receipts.
The 300-second lifetime starts at preparation. Expired IDs fail immediately
and the next preparation removes expired records. The engine checks the
deadline again before publishing. It cannot preempt a synchronous filesystem
operation. An old revision rejected once stays rejected even if the prior
content later returns. Revisions are content digests, so an intervening edit
that has already been undone before the first comparison is indistinguishable.

The existing [save store](../../app_engine/app_saves.py) persists at most
100 KiB of JSON by replacing a file. Revision comparison, replacement and
receipt recording run without an intervening await. A storage failure after
dispatch leaves the outcome unknown. No retry can trigger another publication
with that ID. There is no atomic transaction spanning arbitrary external
systems, a separate receipt database and the save file. Persisting replayable
requests would add sensitive storage and a second consistency boundary.
Receipts therefore expire in memory. Independent writers in other processes
need their own coordination.

## Gateway ownership, recovery and failure cases

| Case | Supported result and cleanup | Fixture |
| --- | --- | --- |
| Lost acknowledgement or overlapping duplicates | The same authorized ID and input retrieve the original receipt. Count one save effect. | [Dropped send and duplicate calls](../../tests/test_execution_recovery.py) |
| Cancellation races publication | The first terminal state wins. A failure after replacement remains uncertain. | [Overlapping cancellation and storage faults](../../tests/test_execution_recovery.py) |
| Key rotation, revocation or executor restart | Reject old authority or missing receipts. Saved state survives reconstruction. No implicit re-execution. | [Restart and grant tests](../../tests/test_execution_recovery.py), [revocation during upload](../../tests/test_assistant_revocation_race.py) |
| Stream reset, send failure or edge loss | Close that upstream, including before body iteration. Preserve a working sibling and the healthy session. Any prior external effect may remain. | [Disconnect, provider and sibling tests](../../tests/test_execution_cancellation.py) |
| Reconnect from another connection | Reauthenticate and recheck the session owner, origin and app grant. A healthy session can still reach its original child. Another caller cannot reuse it. | [Fresh-client and generation tests](../../tests/test_gateway_service.py), [session boundaries](../../tests/test_session_boundaries.py) |
| Child fails or restarts | The supervisor allows one crash restart by default. A reused launch ID alone cannot authorize a replacement process. A detected stale session releases its lease and returns HTTP 409. Reopen explicitly for new work. | [Child crash and orphan sweep](../../tests/test_lifecycle.py), [delayed upload](../../tests/test_gateway_service.py) |
| Unknown external result | A missing upstream response returns 502. An interrupted managed MCP result fails even when its partial bytes parse as JSON. No automatic retry. An HTTP stream that already sent headers can only end early. | [Failed POST](../../tests/test_gateway_service.py), [interrupted tool result](../../tests/test_execution_cancellation.py) |
| Active drain or forced shutdown | Stop admission, drain dispatched work within the shared grace period, then close outstanding streams and release leases before stopping children. Attempt other cleanup even after one close fails. | [Shutdown, stalled reads, pending headers and cleanup failures](../../tests/test_execution_cancellation.py) |
| Gateway shutdown fails or is cancelled | Runtime cleanup still waits for the supervisor to stop autostarted children that have no gateway lease. The caller receives the failure or cancellation. | [Autostart, concurrent close and deadline tests](../../tests/test_execution_cleanup.py) |
| A child stop fails or is cancelled | Both the gateway and supervisor wait for all sibling stops. Each owner retires successful launches before reporting failure. A shutdown retry targets only unfinished launches. | [Child-stop and delayed autostart fixtures](../../tests/test_shutdown_join.py) |

The [gateway](../../app_engine/gateway.py) rechecks the session and backend
after awaiting the initial upload chunk, immediately before HTTPX dispatch.
For managed children it checks readiness, launch identity, start time,
endpoint and the per-child proxy token. WebSocket endpoint selection uses
the same check. The process can still exit after dispatch. A reset or failed
send cannot establish whether the child acted. The engine never reopens and
resubmits that request automatically. On restart the [lifecycle manager](../../app_engine/lifecycle.py)
can reap recorded POSIX process groups only after checking owner and process
identity. The Windows path skips this sweep. Browser sessions and receipts
do not survive engine replacement.

### Cancellation layers and deadlines

- The [ASGI boundary](asgi-boundary.md#asgi-behavior-and-ownership) records
  exchange observations. A send return cannot establish peer delivery.
  A disconnected client may leave work running until disconnect is observed,
  a deadline fires or the owner closes the session.
- The [gateway response owner](../../app_engine/routes.py) closes the upstream
  on a failed send. Cancelling one stream leaves its siblings alone. Explicit
  session closure interrupts all dispatched work on that lease. HTTPX gets
  30 seconds to start a response, including the initial upload wait. Quiet
  streaming reads retain their existing open-ended policy. One joined cleanup
  task protects each provider close, including automatic close at EOF.
- A declared tool has a 60-second invocation timeout and a 256 KiB output
  limit. Its temporary gateway session closes after body cleanup. Cancellation
  can interrupt a local task or close a socket. An external write still needs
  application-specific reconciliation. The server does not retry managed
  POSTs or queued panel actions.
- [Runtime close](../../app_engine/runtime.py) forwards its finite grace
  period to the gateway. Direct gateway shutdown defaults to immediate
  teardown. The [standalone entry point](../../engine.py) retains separate
  three-second Uvicorn grace and five-second runtime grace. Cleanup can add
  time. The runtime joins lifecycle shutdown even if the gateway fails or
  the caller cancels during either stage.

### Shared disposal deadline

When teardown begins, independent provider closes run concurrently under a
single five-second monotonic deadline. A session close covers all its streams.
Gateway shutdown shares the deadline across sessions. A late reader gets
only the remaining time. If the deadline already passed, the gateway still
initiates disposal, cancels any remaining work and reports the timeout.
An overlapping session close and shutdown join the same disposal task.
Closing sessions reject new dispatch. The gateway waits for provider
finalizers before releasing their leases, even under caller cancellation.

A single failure keeps its original type. `GatewayCleanupError.exceptions`
retains concurrent provider or child-stop failures. If the caller cancels during drain or
disposal, a cleanup failure is attached to the cancellation as its cause.
Timeouts are cooperative. A provider that ignores cancellation or spends
too long in its finalizer can still miss the reclamation limit. The deadline
covers upstream disposal. Admission locks, graceful drain, lease release and
child exit also contribute to end-to-end recovery time.

### Event cursors and unsupported resumption

Launch events and bounded log records have per-launch sequence numbers.
Their respective `after` cursors select later retained records. The owner
panel's separate `apps_open` queue keeps at most 64 events for 60 seconds.
Its cursor resets on restart. Delivery is best effort. The
[cursor and notification fixture](../../tests/test_execution_recovery.py)
checks that panel events cannot resume a write. The stateless MCP endpoint
accepts notifications with HTTP 202. A `notifications/cancelled` response
does not confirm cancellation. Authenticated GET with `Last-Event-ID` returns
405. There is no engine-provided durable execution queue, automatic stream
resumption, or replay of arbitrary SSE or application side effects.

## Evidence and rollback

On standalone revision `9d8ed3e5879328054d9fd6c1ff9a01127ee8b7d5`, the
following serial check passed **199 tests** on macOS ARM64 with Python
3.12.15, HTTPX 0.28.1, FastAPI 0.163.2, Starlette 1.10.0, Uvicorn 0.54.0
and pytest 9.2.0. The existing Starlette TestClient deprecation warning
remained. The fixtures count effects, inject delivery failures and order
cleanup with synchronization events. Loopback tests also exercise the
managed child restart and POSIX process sweep. In the two-autostart fixture,
one stop raises while the second waits on a barrier. The runtime waits for
the delayed child to exit before exposing the error. Only the failed launch
remains active for the next close.

```sh
nice -n 18 .venv/bin/python -B -m pytest -q -o asyncio_default_fixture_loop_scope=function --tb=short \
  tests/test_execution_recovery.py tests/test_execution_cancellation.py tests/test_execution_cleanup.py \
  tests/test_shutdown_join.py \
  tests/test_gateway_service.py tests/test_runtime_routes.py tests/test_assistant.py \
  tests/test_assistant_revocation_race.py tests/test_app_tools.py tests/test_app_saves.py \
  tests/test_session_boundaries.py tests/test_bad_requests.py tests/test_transport_asgi.py \
  tests/test_lifecycle.py::test_ready_process_crash_restarts_once_with_same_launch_id \
  tests/test_lifecycle.py::test_shutdown_stops_every_launch_and_the_server_behind_a_shell_wrapper \
  tests/test_lifecycle.py::test_startup_sweep_stops_processes_left_by_a_dead_engine \
  tests/test_lifecycle.py::test_startup_sweep_never_signals_a_process_it_cannot_identify
```

On revision `0905077c75b16705a57493c72409a26a6289de3b`, the
[cleanup fixtures](../../tests/test_execution_cleanup.py) shortened the
window to 120 ms and stalled six providers. All six started closing before
the first timeout. All six finished before the first lease release. Pytest
reported 0.13 s for one session and 0.12 s for three sessions. A delayed
reader shared a 200 ms window with an earlier close in a 0.21 s test.
These are rounded test-call durations including fixture work. Reproduce with
`nice -n 18 .venv/bin/python -B -m pytest -q -o asyncio_default_fixture_loop_scope=function --tb=short tests/test_execution_cleanup.py -k 'independent_stalls or late_reader_close' --durations=3`.

The [qualification matrix](qualification-plan.md#recovery-interop-and-rollback)
still requires the assigned deployment, identity and network lanes, including
actual transport failure. Keep the [frozen limits](acceptance-gates.md#security-compatibility-and-recovery)
for 200 cancellation observations per profile, P95 of 100 ms on loopback and
250 ms under impairment, two-second reconnect, five-second active drain and
ten-second reclamation. Measure the new close path under matched load. These
local tests supply functional evidence only.

To roll back client use, stop preparing new writes. Resolve outstanding
receipts or treat them as unknown. To roll back the implementation, drain
the isolated runtime and restore the previous complete revision. Earlier
strict tool schemas reject the extra arguments. Keep old IDs out of fresh
writes and never strip options to force acceptance. There is no migration
or new persistent file to undo. Reopen sessions after replacement.
